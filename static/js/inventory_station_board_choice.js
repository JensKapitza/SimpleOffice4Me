(() => {
  "use strict";
  function bindDeviceChoice(container) {
    const selector = container.querySelector("[data-board-choice]");
    const instruction = container.querySelector("[data-board-result]");
    const profiles = new Map(Array.from(container.querySelectorAll("[data-board-profile]"),
      profile => [profile.dataset.boardProfile, profile.content.textContent.trim()]));
    const references = container.querySelectorAll("[data-board-reference]");
    function showChoice() {
      instruction.textContent = profiles.get(selector.value) ?? instruction.dataset.chooseBoard;
      references.forEach(reference => {
        reference.hidden = !profiles.has(selector.value) || reference.dataset.boardReference !== selector.value;
      });
    }
    selector.addEventListener("change", showChoice);
    showChoice();
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {bindDeviceChoice};
  if (typeof document !== "undefined") {
    document.querySelectorAll("[data-station-device-choice]").forEach(bindDeviceChoice);
  }
})();
