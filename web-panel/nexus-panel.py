#!/usr/bin/python3
"""Nexus panel: a web page to run commands on the board without a terminal.

After logging in with an admin account (group sudo), users can
  - press buttons for predefined commands (root-owned /etc/nexus/actions.json,
    run as root), and
  - paste a command, e.g. an install line copied from a vendor's website
    (run as the unprivileged user nexus-software, in its home, with bash).

Third-party software such as Autodarts lives under nexus-software, never
under the admin account: it has no sudo and no password, so an installer or
a compromised app cannot reach the admin's sudo.

Endpoints (all /api/* except login need a session; POSTs need the
X-Nexus-Panel header, which other websites cannot send without a CORS
preflight that this server never answers)
  GET  /                  the page (static/index.html)
  GET  /css/…, /img/…     static files
  POST /api/login         {"user", "password"} -> session cookie
  POST /api/logout
  GET  /api/session       {"user"}
  GET  /api/actions       [{id, title, description, confirm}] — no commands
  POST /api/run/<id>      runs a predefined action as root
  POST /api/exec          {"command"} runs it as nexus-software
  GET  /api/apps          the scoring programs in apps.json with their state
  GET  /api/apps/<id>/logs   last lines of the program's service log
  POST /api/apps/<id>/<op>   start|stop|restart|enable|disable|remove-app-service
                          (JSON), update (streamed)
  GET  /api/board         {"ring", "cameras"} from nexus-board
  GET  /api/events        the same as server-sent events ("board"), sent
                          again the moment nexus-board reports a change
  POST /api/board/ring    {"on": bool} switches the LED ring
The streamed endpoints send the output as text/plain, then
"\\x1e" + {"exit": <code>} as the last record.

Only one command runs at a time. Python standard library only.
"""

import argparse
import ctypes
import ctypes.util
import grp
import hmac
import json
import mimetypes
import os
import pwd
import re
import secrets
import select
import shlex
import signal
import socket
import subprocess
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RECORD_SEP = b"\x1e"
DEFAULT_TIMEOUT = 30 * 60          # seconds; installs can take a while
LOGIN_GROUP = "sudo"               # only admins: the buttons run as root
SOFTWARE_USER = "nexus-software"   # pasted commands and Autodarts run as this
SESSION_IDLE = 30 * 60             # log out after 30 min without requests
SESSION_MAX = 12 * 3600
MAX_FAILURES, FAILURE_WINDOW = 5, 5 * 60   # per client IP
COOKIE = "nexus_session"
MAX_BODY = 64 * 1024

run_lock = threading.Lock()
login_lock = threading.Lock()      # crypt() is not thread-safe
sessions = {}                      # token -> {"user", "created", "seen"}
sessions_lock = threading.Lock()
failures = {}                      # ip -> [timestamps]

_libcrypt = ctypes.CDLL(ctypes.util.find_library("crypt") or "libcrypt.so.1")
_libcrypt.crypt.restype = ctypes.c_char_p
_libcrypt.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]


# -- authentication --------------------------------------------------------

def check_password(user, password):
    """True if `password` matches the user's /etc/shadow hash (any scheme
    libxcrypt knows, e.g. yescrypt). Locked accounts never match."""
    try:
        with open("/etc/shadow", encoding="utf-8") as f:
            entry = next((l.split(":") for l in f if l.split(":", 1)[0] == user), None)
    except OSError:
        return False
    if not entry or len(entry) < 2 or not entry[1] or entry[1][0] in "!*":
        return False
    stored = entry[1].encode()
    out = _libcrypt.crypt(password.encode(), stored)
    return out is not None and hmac.compare_digest(out, stored)


def may_log_in(user):
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return False
    if pw.pw_uid == 0:
        return False  # pasted commands would run as root
    try:
        g = grp.getgrnam(LOGIN_GROUP)
    except KeyError:
        return False
    return user in g.gr_mem or pw.pw_gid == g.gr_gid


def too_many_failures(ip):
    now = time.monotonic()
    recent = [t for t in failures.get(ip, []) if now - t < FAILURE_WINDOW]
    failures[ip] = recent
    return len(recent) >= MAX_FAILURES


def new_session(user):
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with sessions_lock:
        sessions[token] = {"user": user, "created": now, "seen": now}
    return token


def session_user(token):
    if not token:
        return None
    now = time.monotonic()
    with sessions_lock:
        s = sessions.get(token)
        if not s:
            return None
        if now - s["seen"] > SESSION_IDLE or now - s["created"] > SESSION_MAX:
            del sessions[token]
            return None
        s["seen"] = now
        return s["user"]


# -- actions ---------------------------------------------------------------

def load_actions(path):
    """Read and validate the action list. Errors go to the page, not a crash."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    actions = {}
    for a in data:
        if not all(isinstance(a.get(k), str) and a[k] for k in ("id", "title", "command")):
            raise ValueError(f"action needs id, title and command: {a!r}")
        actions[a["id"]] = a
    return actions


BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def root_popen_args():
    return {
        "cwd": "/",
        "env": {"PATH": BASE_PATH, "LANG": "C.UTF-8", "HOME": "/root",
                "USER": "root", "LOGNAME": "root",
                "DEBIAN_FRONTEND": "noninteractive", "TERM": "dumb"},
    }


def software_popen_args():
    user = SOFTWARE_USER
    pw = pwd.getpwnam(user)
    home = pw.pw_dir if os.path.isdir(pw.pw_dir) else "/"
    return {
        "cwd": home,
        "user": pw.pw_uid,
        "group": pw.pw_gid,
        "extra_groups": os.getgrouplist(user, pw.pw_gid),
        # SHELL: its login shell is nologin, but installers want a real one.
        "env": {"PATH": f"{pw.pw_dir}/.local/bin:{BASE_PATH}", "LANG": "C.UTF-8",
                "HOME": pw.pw_dir, "USER": user, "LOGNAME": user,
                "SHELL": "/bin/bash", "TERM": "dumb"},
    }


# -- Scoring software (Autodarts, …) -------------------------------------------
#
# Every program the panel controls is one entry in apps.json, and all of them
# are handled alike: installed by the user, who pastes the vendor's install
# command into the command box (the panel never installs one by itself) (into the home of nexus-software, no service), run by a system unit
# shipped next to this panel (User=nexus-software), started, stopped and
# enabled here. Adding another scoring program is a new entry plus its unit.
#
#   id, name      key in the URLs, name on the page
#   unit          the system unit that runs it
#   binary        exists = installed (also the unit's ConditionPathExists)
#   version       arguments that make the binary print its version (optional)
#   port          its own web page, linked while it runs (optional)
#   update        shell command run as nexus-software (optional)
#   update_hide   output lines containing this text are dropped (optional)
#   user_unit     a user unit the program itself can set up; while it exists
#                 the panel does not start a second copy (optional)
#   install_note, install_url, install_text   shown while it is not installed:
#                 why the user installs it, and where the command is (optional)
#   recommended   true: marked "Empfohlen" in the panel (optional)
#
# More programs come from drop-in files, APPS_DIRS/*.json (one entry or a list
# of entries each; a later file replaces an entry with the same id). They are
# the interface for programs that Nexus installs by itself: a package (an
# update of this one, or another) drops a file and its unit, and
# nexus-apps-sync.service (this program with --sync-apps) does the rest.
# Only for drop-in entries:
#
#   auto_install  shell command, run as nexus-software while the binary does
#                 not exist: at every start of the board and after every
#                 package installation, until it worked
#   replaces      ids of other entries (or unit names): once this program is
#                 installed they are stopped and disabled, once, and this one
#                 takes over their autostart and, if one was running, starts
#
# Autodarts has neither: it must be installed by the user.

APP_REQUIRED = ("id", "name", "unit", "binary")
APP_PUBLIC = ("id", "name", "port", "install_note", "install_url", "install_text",
              "recommended")
APPS_DIRS = ("/usr/share/nexus-panel/apps.d", "/etc/nexus/apps.d")
APPS_STATE = "/var/lib/nexus-apps"        # what --sync-apps has done already

_version_cache = {}


def load_apps(path, dirs=APPS_DIRS):
    with open(path, encoding="utf-8") as f:
        entries = json.load(f)
    for a in entries:                    # only drop-ins may install by themselves
        if isinstance(a, dict) and ("auto_install" in a or "replaces" in a):
            raise ValueError(f"{path}: auto_install and replaces belong in a drop-in file")
    for directory in dirs:
        for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(directory, name), encoding="utf-8") as f:
                    more = json.load(f)
                more = more if isinstance(more, list) else [more]
                load_apps_check(more)
                entries = entries + more
            except (OSError, ValueError) as e:   # one bad drop-in must not take the rest along
                print(f"nexus-panel: {directory}/{name}: {e}", flush=True)
    load_apps_check(entries)
    return {a["id"]: a for a in entries}


def load_apps_check(entries):
    apps = {}
    for a in entries:
        if not isinstance(a, dict):
            raise ValueError("app entry is not an object")
        for key in APP_REQUIRED:
            if not isinstance(a.get(key), str) or not a[key]:
                raise ValueError(f"app entry without {key!r}")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a["id"]):
            raise ValueError(f"bad app id {a['id']!r}")
        if not re.fullmatch(r"[A-Za-z0-9@_.:-]+\.service", a["unit"]):
            raise ValueError(f"bad unit {a['unit']!r}")
        if not isinstance(a.get("auto_install", ""), str):
            raise ValueError("auto_install is not a string")
        replaces = a.get("replaces", [])
        if not isinstance(replaces, list) or not all(isinstance(r, str) and r for r in replaces):
            raise ValueError("replaces is not a list of names")
        apps[a["id"]] = a
    return apps


def apps_signature(path, dirs=APPS_DIRS):
    """Changes whenever the app files do: the panel then reads them again."""
    sig = []
    for p in (path, *dirs):
        try:
            sig.append((p, os.stat(p).st_mtime_ns))
            if os.path.isdir(p):
                sig += [(n, os.stat(os.path.join(p, n)).st_mtime_ns) for n in sorted(os.listdir(p))]
        except OSError:
            sig.append((p, None))
    return sig


def sync_apps(apps):
    """nexus-apps-sync.service: install what installs by itself, and let it
    take over from the programs it replaces. Returns the exit status."""
    failed = False
    for app in apps.values():
        if app.get("auto_install") and not os.path.exists(app["binary"]):
            print(f"{app['id']}: installing ({app['auto_install']})", flush=True)
            try:
                r = subprocess.run(["/bin/bash", "-c", app["auto_install"]], stdin=subprocess.DEVNULL,
                                   timeout=3000, **software_popen_args())
                code = r.returncode
            except (OSError, subprocess.SubprocessError, KeyError) as e:
                print(f"{app['id']}: {e}", flush=True)
                code = 1
            if code != 0 or not os.path.exists(app["binary"]):
                print(f"{app['id']}: installation failed (exit {code}), trying again later", flush=True)
                failed = True
                continue
            print(f"{app['id']}: installed", flush=True)
        if not app.get("replaces") or not os.path.exists(app["binary"]):
            continue
        enable = start = False
        for old in app["replaces"]:
            marker = os.path.join(APPS_STATE, f"{app['id']}.replaced.{old}")
            if os.path.exists(marker):
                continue                 # once: the user may switch back in the panel
            unit = old if old.endswith(".service") else apps.get(old, {}).get("unit")
            if unit and unit != app["unit"]:
                enable |= systemctl("is-enabled", unit)[1] == "enabled"
                start |= systemctl("is-active", unit)[1] in ("active", "activating")
                systemctl("disable", "--now", unit)
                print(f"{app['id']}: takes over from {old} ({unit})", flush=True)
            os.makedirs(APPS_STATE, exist_ok=True)
            with open(marker, "w", encoding="ascii"):
                pass
        if enable:
            systemctl("enable", app["unit"])
        if start:
            systemctl("start", "--no-block", app["unit"])
    return 1 if failed else 0


def systemctl(*args):
    r = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=90)
    return r.returncode, (r.stdout + r.stderr).strip()


def app_service_file(app):
    """The user unit the program's own setup writes, if any."""
    if not app.get("user_unit"):
        return None
    home = pwd.getpwnam(SOFTWARE_USER).pw_dir
    path = f"{home}/.config/systemd/user/{app['user_unit']}"
    return path if os.path.exists(path) else None


def app_version(app):
    path = app["binary"]
    if not app.get("version"):
        return None
    try:
        key = (path, os.stat(path).st_mtime)
    except OSError:
        return None
    if key not in _version_cache:
        try:
            r = subprocess.run([path, *app["version"]], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=15, **software_popen_args())
            lines = (r.stdout or r.stderr).strip().splitlines()
            _version_cache[key] = lines[0][:80] if lines else "?"
        except (OSError, subprocess.SubprocessError):
            _version_cache[key] = "?"
    return _version_cache[key]


def app_status(app):
    installed = os.path.exists(app["binary"])
    st = {k: app.get(k) for k in APP_PUBLIC}
    st.update({
        "auto_install": bool(app.get("auto_install")),
        "installed": installed,
        "version": app_version(app) if installed else None,
        "enabled": systemctl("is-enabled", app["unit"])[1] == "enabled",
        "active": systemctl("is-active", app["unit"])[1],   # active, activating, failed, inactive …
        "app_service": bool(app_service_file(app)),
        "can_update": bool(app.get("update")),
        "busy": run_lock.locked(),
    })
    return st


def app_remove_user_service(app):
    """Remove the user unit the program set up itself, so it does not run
    twice. Stops it first if the user's manager is up."""
    path = app_service_file(app)
    if not path:
        return 0, ""
    subprocess.run(["systemctl", f"--machine={SOFTWARE_USER}@.host", "--user", "disable", "--now",
                    app["user_unit"]], capture_output=True, timeout=60)
    base = os.path.dirname(path)
    for entry in [path] + [os.path.join(base, d, app["user_unit"])
                           for d in os.listdir(base) if d.endswith(".wants")]:
        if os.path.lexists(entry):
            os.remove(entry)
    return 0, f"Eigenen Dienst von {app['name']} entfernt."


# -- Board: LED ring, cameras ------------------------------------------------
#
# nexus-board.service (package nexus-board) owns the GPIO lines and remembers
# the ring's state; this only talks to its socket (root only).

BOARD_SOCKET = "/run/nexus-board.sock"
BOARD_ERRORS = {"no-gpio": "Kein LED-Ring gefunden."}


def board(request):
    """Status dict {"ring", "cameras"} from nexus-board, or an error message (str)."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(BOARD_SOCKET)
            s.sendall(request.encode() + b"\n")
            reply = json.loads(s.makefile("rb").readline(4096))
    except FileNotFoundError:
        return "nexus-board ist nicht installiert."
    except (OSError, ValueError) as e:
        return f"nexus-board nicht erreichbar: {e}"
    if "error" in reply:
        return BOARD_ERRORS.get(reply["error"], f"nexus-board: {reply['error']}")
    return reply


# -- HTTP ------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "nexus-panel"
    apps_file: str
    _apps = ({}, None)                   # the entries, and the files' signature then

    @property
    def apps(self):
        """The programs; read again when a file changed (a new drop-in)."""
        sig = apps_signature(self.apps_file)
        if sig != Handler._apps[1]:
            try:
                Handler._apps = (load_apps(self.apps_file), sig)
            except (OSError, ValueError) as e:   # the rest of the panel still works
                print(f"nexus-panel: {self.apps_file}: {e}", flush=True)
                Handler._apps = ({}, sig)
        return Handler._apps[0]
    static_dir: Path
    actions_file: str

    def send_body(self, code, body, ctype="text/plain; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, code, obj, headers=()):
        self.send_body(code, json.dumps(obj, ensure_ascii=False),
                       "application/json; charset=utf-8", headers)

    def log_message(self, fmt, *args):  # journald adds the timestamp
        print(f"{self.client_address[0]} {fmt % args}", flush=True)

    def token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return c[COOKIE].value if COOKIE in c else None

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_BODY:
            return None
        try:
            obj = json.loads(self.rfile.read(n))
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None

    # -- GET --------------------------------------------------------------

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            user = session_user(self.token())
            if not user:
                return self.send_json(401, {"error": "Bitte anmelden."})
            if path == "/api/session":
                return self.send_json(200, {"user": user})
            if path == "/api/apps":
                return self.send_json(200, [app_status(a) for a in self.apps.values()])
            if path == "/api/events":
                return self.events()
            if path == "/api/board":
                st = board("status")
                if isinstance(st, str):
                    return self.send_json(503, {"error": st})
                return self.send_json(200, st)
            m = re.fullmatch(r"/api/(?:apps/)?([a-z0-9-]+)/logs", path)
            if m and m.group(1) in self.apps:
                r = subprocess.run(["journalctl", "-u", self.apps[m.group(1)]["unit"], "-n", "60",
                                    "--no-pager", "-o", "short-iso"],
                                   capture_output=True, text=True, timeout=30)
                return self.send_body(200, r.stdout.strip() or "(noch keine Einträge)")
            if path == "/api/actions":
                try:
                    actions = load_actions(self.actions_file)
                except (OSError, ValueError) as e:
                    return self.send_json(500, {"error": f"{self.actions_file}: {e}"})
                return self.send_json(200, [
                    {k: a.get(k, "") for k in ("id", "title", "description", "confirm")}
                    for a in actions.values()
                ])
            return self.send_json(404, {"error": "Nicht gefunden"})

        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (self.static_dir / rel).resolve()
        if self.static_dir not in target.parents or not target.is_file():
            return self.send_body(404, "Nicht gefunden")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        self.send_body(200, target.read_bytes(), ctype)

    # -- POST -------------------------------------------------------------

    def do_POST(self):
        if self.headers.get("X-Nexus-Panel") != "1":
            return self.send_body(403, "Verboten")
        path = self.path.split("?", 1)[0]

        if path == "/api/login":
            return self.login()
        if path == "/api/logout":
            with sessions_lock:
                sessions.pop(self.token(), None)
            return self.send_json(200, {}, [("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0")])

        user = session_user(self.token())
        if not user:
            return self.send_body(401, "Bitte melde dich erneut an.")

        if path == "/api/exec":
            body = self.read_json()
            command = body.get("command") if body else None
            command = command.strip() if isinstance(command, str) else ""
            if not command:
                return self.send_body(400, "Kein Befehl angegeben.")
            label = f"exec by {user} as {SOFTWARE_USER}: {command!r}"
            return self.run(["/bin/bash", "-c", command], software_popen_args(), label, DEFAULT_TIMEOUT)

        m = re.fullmatch(r"/api/apps/([a-z0-9-]+)/([a-z-]+)", path)
        if m and m.group(1) in self.apps:
            return self.app_op(user, self.apps[m.group(1)], m.group(2))

        if path == "/api/board/ring":
            body = self.read_json()
            on = body.get("on") if body else None
            if not isinstance(on, bool):
                return self.send_json(400, {"error": "on: true oder false angeben."})
            self.log_message("LED ring %s by %s", "on" if on else "off", user)
            st = board("ring on" if on else "ring off")
            if isinstance(st, str):
                return self.send_json(503, {"error": st})
            return self.send_json(200, st)

        if path.startswith("/api/run/"):
            try:
                action = load_actions(self.actions_file).get(path[len("/api/run/"):])
            except (OSError, ValueError) as e:
                return self.send_body(500, f"{self.actions_file}: {e}")
            if action is None:
                return self.send_body(404, "Unbekannte Aktion")
            label = f"action {action['id']} by {user}"
            return self.run(["/bin/sh", "-c", action["command"]], root_popen_args(), label,
                            float(action.get("timeout", DEFAULT_TIMEOUT)))

        return self.send_body(404, "Nicht gefunden")

    def app_op(self, user, app, op):
        unit, name, binary = app["unit"], app["name"], app["binary"]

        if op == "update":
            if not app.get("update"):
                return self.send_body(404, "Unbekannte Aktion")
            if not os.path.exists(binary):
                return self.send_body(409, f"{name} ist nicht installiert.")

            def restart_if_running():
                if systemctl("is-active", unit)[1] != "active":
                    return ""
                code, out = systemctl("restart", unit)
                return f"\n{name} neu gestartet.\n" if code == 0 else f"\nNeustart fehlgeschlagen: {out}\n"
            command = app["update"]
            if app.get("update_hide"):
                # e.g. systemctl's complaint about the missing user session,
                # which reads like a failed update
                pattern = app["update_hide"].replace("\\", "\\\\").replace("/", "\\/")
                command = f"{{ {command} ; }} 2>&1 | sed -u {shlex.quote('/' + pattern + '/d')}"
            return self.run(["/bin/bash", "-o", "pipefail", "-c", command],
                            software_popen_args(), f"{app['id']} update by {user}", DEFAULT_TIMEOUT,
                            after=restart_if_running)

        actions = {
            "start": ("start", unit), "stop": ("stop", unit), "restart": ("restart", unit),
            "enable": ("enable", "--now", unit), "disable": ("disable", unit),
        }
        if op not in actions and op != "remove-app-service":
            return self.send_json(404, {"error": "Unbekannte Aktion"})
        if run_lock.locked():
            return self.send_json(409, {"error": "Es läuft gerade ein Befehl. Bitte warte, bis er fertig ist."})
        if op in ("start", "restart", "enable"):
            if not os.path.exists(binary):
                return self.send_json(409, {"error": f"{name} ist nicht installiert."})
            if app_service_file(app):
                return self.send_json(409, {"error": f"{name} hat schon einen eigenen Dienst eingerichtet. "
                                                     "Entferne ihn zuerst, sonst läuft es doppelt."})
        self.log_message("%s %s by %s", app["id"], op, user)
        code, out = app_remove_user_service(app) if op == "remove-app-service" else systemctl(*actions[op])
        if code != 0:
            return self.send_json(500, {"error": out or f"systemctl {op} fehlgeschlagen"})
        return self.send_json(200, {"ok": True, "message": out})

    def events(self):
        """Server-sent events: nexus-board's status now and on every change
        (a camera plugged in or pulled, the ring switched), so the page shows
        it at once instead of at its next poll. One nexus-board "watch"
        connection per open page; ends when either side closes."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        board_sock = None
        try:
            try:
                board_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                board_sock.settimeout(10)
                board_sock.connect(BOARD_SOCKET)
                board_sock.sendall(b"watch\n")
            except OSError:
                board_sock = None             # no nexus-board: only keep the stream open
            buf = b""
            while True:
                ready = select.select([board_sock], [], [], 15)[0] if board_sock else (time.sleep(15), [])[1]
                if ready:
                    data = board_sock.recv(4096)
                    if not data:
                        break                 # nexus-board restarted: the page reconnects
                    buf += data
                    *lines, buf = buf.split(b"\n")
                    for line in lines:
                        if line.strip():
                            self.wfile.write(b"event: board\ndata: " + line.strip() + b"\n\n")
                else:
                    self.wfile.write(b": keep-alive\n\n")   # also notices a page that is gone
                self.wfile.flush()
        except OSError:
            pass
        finally:
            if board_sock:
                board_sock.close()

    def login(self):
        ip = self.client_address[0]
        body = self.read_json() or {}
        user, password = body.get("user"), body.get("password")
        if not isinstance(user, str) or not isinstance(password, str):
            return self.send_json(400, {"error": "Benutzername und Passwort angeben."})
        user = user.strip()
        with login_lock:
            if too_many_failures(ip):
                return self.send_json(429, {"error": "Zu viele Fehlversuche. Bitte warte ein paar Minuten."})
            ok = may_log_in(user) and check_password(user, password)
            if not ok:
                failures.setdefault(ip, []).append(time.monotonic())
                time.sleep(1)  # under the lock: slows guessing for everyone
        if not ok:
            self.log_message("login failed for %r", user)
            return self.send_json(403, {"error": "Benutzername oder Passwort falsch."})
        self.log_message("login %s", user)
        failures.pop(ip, None)
        token = new_session(user)
        cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_MAX}"
        return self.send_json(200, {"user": user}, [("Set-Cookie", cookie)])

    def run(self, argv, popen_args, label, timeout, after=None):
        if not run_lock.acquire(blocking=False):
            return self.send_body(409, "Es läuft gerade schon ein Befehl. Bitte warte, bis er fertig ist.")
        try:
            self.stream(argv, popen_args, label, timeout, after)
        finally:
            run_lock.release()

    def stream(self, argv, popen_args, label, timeout, after=None):
        """Run argv, stream its output, then the exit record. `after` runs
        once the command succeeded; its return text is appended."""
        self.log_message("run %s", label)
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, start_new_session=True, **popen_args)
        except OSError as e:
            return self.send_body(500, f"Konnte nicht gestartet werden: {e}")

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()  # HTTP/1.0: the body ends when the connection closes

        timed_out = threading.Event()

        def kill():
            timed_out.set()
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        timer = threading.Timer(timeout, kill)
        timer.start()
        client_gone = False
        try:
            while chunk := os.read(proc.stdout.fileno(), 4096):
                if client_gone:
                    continue  # keep draining so the command is not blocked
                try:
                    self.wfile.write(chunk)
                except OSError:
                    client_gone = True  # tab closed: let the command finish anyway
            code = proc.wait()
        finally:
            timer.cancel()
            proc.stdout.close()
        msg = ""
        if timed_out.is_set():
            msg, code = "\n[Abgebrochen: Zeitlimit überschritten]\n", 124
        elif code == 0 and after:
            msg = after()
        self.log_message("done %s exit=%s", label, code)
        if not client_gone:
            try:
                self.wfile.write(msg.encode() + RECORD_SEP + json.dumps({"exit": code}).encode())
            except OSError:
                pass


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--actions", default="/etc/nexus/actions.json")
    p.add_argument("--static", default=str(Path(__file__).resolve().parent / "static"))
    p.add_argument("--apps", default="/usr/share/nexus-panel/apps.json")
    p.add_argument("--sync-apps", action="store_true",
                   help="install and switch the programs of the drop-in files, then exit")
    args = p.parse_args()
    if args.sync_apps:
        raise SystemExit(sync_apps(load_apps(args.apps)))

    Handler.static_dir = Path(args.static).resolve()
    Handler.actions_file = args.actions
    Handler.apps_file = args.apps
    server = ThreadingHTTPServer(("", args.port), Handler)
    server.daemon_threads = True
    print(f"nexus-panel on port {args.port}, actions from {args.actions}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
