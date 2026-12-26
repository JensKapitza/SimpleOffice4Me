(function () {
  "use strict";

  const button = document.getElementById("private-clock-install-native");
  if (!button) return;
  let installPrompt = null;
  let prompting = false;

  function hideButton() {
    const focused = document.activeElement === button;
    button.hidden = true;
    if (focused) button.closest("details")?.querySelector("summary")?.focus();
  }

  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    installPrompt = event;
    if (!prompting) button.hidden = false;
  });

  window.addEventListener("appinstalled", function () {
    installPrompt = null;
    hideButton();
  });

  button.addEventListener("click", async function () {
    if (!installPrompt || prompting) return;
    const event = installPrompt;
    installPrompt = null;
    prompting = true;
    try {
      await event.prompt();
    } catch (error) {
      // The visible browser-menu instructions remain available.
      console.warn("Private project timer installation prompt unavailable", error);
    } finally {
      prompting = false;
      if (installPrompt) button.hidden = false;
      else hideButton();
    }
  });
}());
