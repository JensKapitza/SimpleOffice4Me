(() => {
  "use strict";
  function bindDeviceChoice(container) {
    const selector = container.querySelector("[data-board-choice]");
    const instruction = container.querySelector("[data-board-result]");
    const profiles = new Map(Array.from(container.querySelectorAll("[data-board-profile]"),
      profile => [profile.dataset.boardProfile, profile.content.textContent.trim()]));
    function showChoice() {
      instruction.textContent = profiles.get(selector.value) ?? instruction.dataset.chooseBoard;
    }
    selector.addEventListener("change", showChoice);
    showChoice();
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {bindDeviceChoice};
  if (typeof document !== "undefined") {
    document.querySelectorAll("[data-station-device-choice]").forEach(bindDeviceChoice);
  }
})();
