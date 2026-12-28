(() => {
  "use strict";
  const hint = document.getElementById("feature-keyboard-alt-hint");
  const help = document.querySelector("#feature-keyboard-help-panel dl");
  if (!hint || !help) return;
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
