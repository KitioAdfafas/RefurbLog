"use strict";

// Says when something was not saved. The page does not reload, so nothing else would show it.
(() => {
  const NO_ANSWER = "This was not saved, because RefurbLog did not answer. Check your connection and try again.";
  const NOT_SAVED = "This was not saved. Reload the page and try again.";
  const trouble = document.getElementById("trouble");

  function say(text) {
    trouble.textContent = text;
    trouble.hidden = !text;
  }

  // The next tap that works hides the message, but a note still has to say that it is not saved.
  function fail(form, text) {
    say(text);
    const word = form.querySelector(".saved");
    if (word) word.innerHTML = '<p class="error">Not saved. Press Enter to try again.</p>';
  }

  document.addEventListener("htmx:sendError", ({ target }) => fail(target, NO_ANSWER));
  document.addEventListener("htmx:timeout", ({ target }) => fail(target, NO_ANSWER));
  document.addEventListener("htmx:responseError", ({ target }) => fail(target, NOT_SAVED));
  document.addEventListener("htmx:afterOnLoad", ({ detail }) => {
    if (detail.xhr.status < 400) say("");
  });

  // These answers are the page with a message in the part that HTMX replaces. It would throw them away.
  document.addEventListener("htmx:beforeSwap", ({ detail }) => {
    if ([413, 422].includes(detail.xhr.status)) {
      detail.shouldSwap = true;
      detail.isError = false;
    }
  });

  // What is being typed is not saved yet, so the word Saved goes away.
  document.addEventListener("input", ({ target }) => target.closest(".check-note")?.querySelector(".saved .hint")?.remove());
})();
