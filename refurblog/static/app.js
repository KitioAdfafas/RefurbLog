"use strict";

// Says when something was not saved. The page does not reload, so nothing else would show it.
(() => {
  const NO_ANSWER = "This was not saved, because RefurbLog did not answer. Check your connection and try again.";
  const NOT_SAVED = "This was not saved. Reload the page and try again.";
  const trouble = document.getElementById("trouble");
  // The default value of a note is always the last text that the server has confirmed.
  const isUnsaved = ({ note }) => note && note.value !== note.defaultValue;

  function say(text) {
    trouble.textContent = text;
    trouble.hidden = !text;
  }

  // The next tap that works hides the message, but a note still has to say that it is not saved.
  function fail(form, text) {
    if (form.note && !isUnsaved(form)) return; // It was sent twice, and one of them arrived.
    say(text);
    if (form.note) form.querySelector(".saved").innerHTML = '<p class="error">Not saved. Press Enter to try again.</p>';
    else form.reset(); // So that the same photos can be chosen again.
  }

  // The server has this text of a note now, but the field can have a newer one.
  function confirm(form, text) {
    say("");
    form.note.defaultValue = text;
    form.querySelector(".saved").innerHTML = isUnsaved(form) || !text.trim() ? "" : '<p class="hint">Saved</p>';
  }

  // Leaving the page ends its normal requests, but the browser finishes these without it.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) return;
    for (const form of [...document.forms].filter(isUnsaved)) {
      const body = new URLSearchParams(new FormData(form));
      // With this header, a logout is not answered with the login page, which would look like a success.
      fetch(form.action, { method: "POST", body, headers: { "HX-Request": "true" }, keepalive: true })
        .then(({ status }) => status === 200 && confirm(form, body.get("note")), () => fail(form, NO_ANSWER));
    }
  });

  // Leaving stops photos that are still being sent, so the browser asks first. It cannot always be ready to ask,
  // because some browsers then do not keep the page for Back.
  const askToStay = (yes) => ({ target }) => target.closest("#photos") && (onbeforeunload = yes ? () => true : null);
  document.addEventListener("htmx:beforeSend", askToStay(true));
  for (const name of ["htmx:beforeOnLoad", "htmx:sendError"]) document.addEventListener(name, askToStay(false));

  // Back can show this page as it was. The server knows better, unless a text is here that was not saved.
  addEventListener("pageshow", async ({ persisted }) => {
    await new Promise((done) => setTimeout(done, 100)); // Only now the page hears how leaving it went.
    if (!persisted || document.querySelector(".saved .error")) return;
    for (const form of document.forms) form.reset();
    location.reload();
  });

  for (const name of ["htmx:sendError", "htmx:timeout"]) document.addEventListener(name, ({ target }) => fail(target, NO_ANSWER));
  document.addEventListener("htmx:responseError", ({ target }) => fail(target, NOT_SAVED));
  document.addEventListener("htmx:afterOnLoad", ({ target, detail }) => {
    if (detail.xhr.status < 400) say("");
    if (detail.xhr.status === 200 && target.note) confirm(target, detail.requestConfig.parameters.note);
  });

  // These answers are the page with a message in the part that HTMX replaces. It would throw them away.
  document.addEventListener("htmx:beforeSwap", ({ detail }) => {
    if ([413, 422].includes(detail.xhr.status)) Object.assign(detail, { shouldSwap: true, isError: false });
  });

  // What is being typed is not saved yet, so the word Saved goes away.
  document.addEventListener("input", ({ target }) => target.closest(".check-note")?.querySelector(".saved .hint")?.remove());
})();
