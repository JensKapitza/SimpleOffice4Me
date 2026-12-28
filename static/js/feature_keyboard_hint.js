(() => {
  "use strict";
  const hint = document.getElementById("feature-keyboard-alt-hint");
  const help = document.querySelector("#feature-keyboard-help-panel dl");
  if (!hint || !help) return;
  // Initial cross-page fragment focus is not consistent across browsers.
  // Only an explicitly requested open keyboard-help page may focus its summary.
  const panel = help.parentElement;
  const summary = document.getElementById("feature-keyboard-help");
  const active = document.activeElement;
  const helpValues = new URLSearchParams(window.location.search).getAll("help");
  const navigationType = window.performance?.getEntriesByType?.("navigation")[0]?.type;
  if (window.location.hash === "#feature-keyboard-help"
      && helpValues.length === 1 && helpValues[0] === "keyboard"
      && navigationType !== "back_forward" && navigationType !== "reload"
      && panel.open && summary && panel.firstElementChild === summary
      && (!active || active === document.body || active === document.documentElement)
      && !document.querySelector(".modal.show, dialog[open]")) {
    summary.focus({preventScroll: true});
  }
  hint.append(help.cloneNode(true));
  const desktop = window.matchMedia("(min-width: 992px)");
  let timer = null;
  let holding = false;
  const clear = () => {
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    holding = false;
    hint.hidden = true;
  };
  const editable = element => element instanceof HTMLElement
    && (element.isContentEditable || !!element.closest("input,textarea,select,[role='textbox']"));
  const available = target => desktop.matches && !document.hidden && document.hasFocus()
    && !editable(target) && !editable(document.activeElement)
    && !document.querySelector(".modal.show, dialog[open]");
  document.addEventListener("keydown", event => {
    if (event.key !== "Alt" || event.ctrlKey || event.shiftKey || event.metaKey
        || event.isComposing || event.getModifierState?.("AltGraph")) {
      clear();
      return;
    }
    if (holding || event.repeat || event.defaultPrevented || !available(event.target)) return;
    holding = true;
    timer = window.setTimeout(() => {
      timer = null;
      if (holding && available(event.target)) hint.hidden = false;
    }, 450);
  });
  document.addEventListener("keyup", clear);
  document.addEventListener("focusin", clear);
  document.addEventListener("pointerdown", clear);
  document.addEventListener("visibilitychange", clear);
  window.addEventListener("blur", clear);
  desktop.addEventListener?.("change", clear);
})();
