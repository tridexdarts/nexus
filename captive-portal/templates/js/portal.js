"use strict";
// Shared by the setup pages: the loading screen and "Passwort anzeigen".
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

  // "Passwort anzeigen": switches the password fields of its form to plain text.
  for (const box of document.querySelectorAll("[data-show-password]")) {
    box.addEventListener("change", () => {
      for (const field of box.form.querySelectorAll("[data-password]")) {
        field.type = box.checked ? "text" : "password";
      }
    });
  }
})();
