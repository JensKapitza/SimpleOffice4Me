(() => {
  "use strict";
  const targets = new Map([
    ["trixie-arm64", ["Raspberry Pi Zero 2 W", "Raspberry Pi 3 Model B", "Raspberry Pi 3 Model B Plus"]],
    ["forky-arm64-preview", ["Raspberry Pi 5 Model B"]],
  ]);
  const boards = ["Raspberry Pi Zero", "Raspberry Pi Zero W", "Raspberry Pi Model B",
    "Raspberry Pi Model B Plus", ...Array.from(targets.values()).flat(), "unverified"];
  const baseKeys = ["arch", "hardware", "image_model_match", "image_profile", "local_store",
    "network_join", "setup_plan", "state"];

  const project = (raw) => {
    if (typeof raw !== "string" || !raw.length || raw.length > 4096) throw new Error("invalid report");
    const report = JSON.parse(raw);
    if (!report || typeof report !== "object" || Array.isArray(report)) throw new Error("invalid report");
    const keys = report.setup_plan === "valid" ? [...baseKeys, "station_id", "scanner_requested"] : baseKeys;
    if (Object.keys(report).length !== keys.length || keys.some(key => !Object.hasOwn(report, key))
        || !boards.includes(report.hardware) || (report.image_profile !== "unknown" && !targets.has(report.image_profile))
        || report.state !== "unpaired" || report.network_join !== "not_requested"
        || report.local_store !== "not_initialized"
        || typeof report.arch !== "string" || !/^[a-zA-Z0-9_-]{1,24}$/.test(report.arch)
        || !["not_provided", "valid", "invalid"].includes(report.setup_plan)) throw new Error("invalid report");
    if (report.setup_plan === "valid" && (typeof report.station_id !== "string"
        || !/^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/.test(report.station_id)
        || !["usb-hid", "none"].includes(report.scanner_requested))) throw new Error("invalid report");
    const list = targets.get(report.image_profile);
    const match = !list || report.hardware === "unverified" ? "unknown"
      : list.includes(report.hardware) ? "target" : "different";
    if (report.image_model_match !== match) throw new Error("invalid report");
    return {board: report.hardware, image: report.image_profile, match, plan: report.setup_plan};
  };

  if (typeof module !== "undefined" && module.exports) module.exports = {project};
  if (typeof document === "undefined") return;
  const panel = document.querySelector("[data-station-status]");
  if (!panel) return;
  const input = panel.querySelector("[data-status-file]");
  const message = panel.querySelector("[data-status-message]");
  const details = panel.querySelector("[data-status-details]");
  const board = details.querySelector("[data-status-board]");
  const image = details.querySelector("[data-status-image]");
  const plan = details.querySelector("[data-status-plan]");
  let revision = 0;
  input.addEventListener("change", async () => {
    const current = ++revision;
    const file = input.files?.[0];
    details.hidden = true;
    board.textContent = image.textContent = plan.textContent = message.textContent = "";
    if (!file) return;
    try {
      if (!file.size || file.size > 4096) throw new Error("invalid report");
      const summary = project(await file.text());
      if (current !== revision) return;
      board.textContent = summary.board === "unverified" ? panel.dataset.unknown : summary.board;
      image.textContent = summary.image === "unknown" ? panel.dataset.unknown : summary.image;
      plan.textContent = {valid: panel.dataset.planValid, invalid: panel.dataset.planInvalid,
        not_provided: panel.dataset.planMissing}[summary.plan];
      details.hidden = false;
      message.textContent = {target: panel.dataset.target, different: panel.dataset.different,
        unknown: panel.dataset.matchUnknown}[summary.match];
    } catch {
      if (current === revision) message.textContent = panel.dataset.invalid;
    } finally {
      if (current === revision) input.value = "";
    }
  });
})();
