"use strict";
// Shared by the setup pages: the loading screen, the field in the middle
// above the keyboard, and "Passwort anzeigen".
(() => {
  const busy = document.getElementById("busy");
  let timer = null;

  // The one loading screen of the setup: large spinner in the middle of the
  // screen, one line saying what is happening. `delay` keeps it away from
  // steps that are over at once.
  function showBusy(title, delay = 0) {
    if (!busy) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      document.getElementById("busy-title").textContent = title || "Einen Moment …";
      busy.hidden = false;
      document.body.classList.add("is-busy");
      document.activeElement?.blur();   // closes the on-screen keyboard
    }, delay);
  }
  function hideBusy() {
    clearTimeout(timer);
    if (busy) busy.hidden = true;
    document.body.classList.remove("is-busy");
  }

  // From submitting a form, or tapping a link, until the next page arrives.
  for (const form of document.querySelectorAll("form[data-busy]")) {
    form.addEventListener("submit", () => showBusy(form.dataset.busy));
  }
  for (const link of document.querySelectorAll("a[data-busy]")) {
    link.addEventListener("click", () => showBusy(link.dataset.busy, 200));
  }
  // Back from the next page (page cache): the screen must not still cover the page.
  window.addEventListener("pageshow", hideBusy);

  // A text field that gets the focus is scrolled to the middle of what the
  // on-screen keyboard leaves of the screen. Phones lay the keyboard over the
  // page without making the page shorter, so a short page could not scroll
  // that far: for as long as the keyboard is up, there is room below it.
  // (In the app layout <main> scrolls, not the window.)
  const view = window.visualViewport;
  const main = document.querySelector("main");
  const scroller = main && getComputedStyle(main).overflowY === "auto" ? main : window;
  const room = document.createElement("div");
  room.setAttribute("aria-hidden", "true");
  room.style.flex = "none";
  (main || document.body).append(room);
  let field = null;
  function centreField(smooth) {
    if (!field || document.activeElement !== field) return;
    const height = view ? view.height : window.innerHeight;
    const keyboard = view ? Math.max(0, window.innerHeight - view.height) : 0;
    room.style.height = keyboard > 80 ? `${Math.round(keyboard + height / 2)}px` : "0";
    const box = field.getBoundingClientRect();
    const middle = (view ? view.offsetTop : 0) + height / 2;
    const by = box.top + box.height / 2 - middle;
    if (Math.abs(by) > 2) scroller.scrollBy({ top: by, behavior: smooth ? "smooth" : "auto" });
  }
  const typed = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea";
  document.addEventListener("focusin", (e) => {
    if (!e.target.matches?.(typed)) return;
    field = e.target;
    centreField(true);
    // The keyboard comes up a moment later, and not every browser reports it.
    for (const ms of [150, 400, 800]) setTimeout(() => centreField(true), ms);
  });
  document.addEventListener("focusout", (e) => {
    if (e.target !== field) return;
    field = null;
    setTimeout(() => { if (!field) room.style.height = "0"; }, 100);
  });
  view?.addEventListener("resize", () => centreField(false));
  if (document.activeElement?.matches?.(typed)) {       // autofocus
    field = document.activeElement;
    centreField(false);
  }

  // "Passwort anzeigen": switches the password fields of its form to plain text.
  for (const box of document.querySelectorAll("[data-show-password]")) {
    box.addEventListener("change", () => {
      for (const field of box.form.querySelectorAll("[data-password]")) {
        field.type = box.checked ? "text" : "password";
      }
    });
  }
})();
