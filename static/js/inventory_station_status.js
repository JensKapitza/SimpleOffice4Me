(() => {
  "use strict";
  const targets = new Map([
    ["trixie-armel-zero", ["Raspberry Pi Zero", "Raspberry Pi Zero W"]],
    ["trixie-arm64", ["Raspberry Pi Zero 2 W", "Raspberry Pi 3 Model B", "Raspberry Pi 3 Model B Plus"]],
    ["forky-arm64-preview", ["Raspberry Pi 5 Model B"]],
    ["trixie-amd64-test", ["x64 PC/VM"]],
  ]);
  const boards = ["Raspberry Pi Model B",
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
        || (report.hardware === "x64 PC/VM" && report.arch !== "x86_64")
        || !["not_provided", "valid", "invalid"].includes(report.setup_plan)) throw new Error("invalid report");
    if (report.setup_plan === "valid" && (typeof report.station_id !== "string"
        || !/^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/.test(report.station_id)
        || !["usb-hid", "none"].includes(report.scanner_requested))) throw new Error("invalid report");
    const list = targets.get(report.image_profile);
    const match = !list || report.hardware === "unverified" ? "unknown"
      : list.includes(report.hardware) ? "target" : "different";
    if (report.image_model_match !== match
        || (match === "target" && report.image_profile === "trixie-armel-zero" && report.arch !== "armv6l"))
      throw new Error("invalid report");
    return {board: report.hardware, image: report.image_profile, match, plan: report.setup_plan};
  };

  const exactKeys = (value, names) => value && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).length === names.length && names.every(key => Object.hasOwn(value, key));
  const projectNetwork = (raw) => {
    if (typeof raw !== "string" || !raw.length || raw.length > 4096) throw new Error("invalid report");
    const report = JSON.parse(raw);
    const baseKeys = ["network_probe", "pairing", "wifi", "ethernet"];
    const hasInterfaceReport = exactKeys(report, [...baseKeys, "observed_at", "wifi_interfaces"]);
    if (!(exactKeys(report, baseKeys) || hasInterfaceReport)
        || !["observed", "unavailable"].includes(report.network_probe)
        || report.pairing !== "not_implemented") throw new Error("invalid report");
    const observed = report.network_probe === "observed";
    const perFamily = ["link", "ip", "ipv4", "ipv6"];
    const detailed = exactKeys(report.wifi, perFamily);
    for (const transport of [report.wifi, report.ethernet]) {
      if (!exactKeys(transport, detailed ? perFamily : ["link", "ip"])) throw new Error("invalid report");
      const addresses = detailed ? [transport.ip, transport.ipv4, transport.ipv6] : [transport.ip];
      if (observed ? (!["not_detected", "down", "waiting", "unknown", "up"].includes(transport.link)
          || addresses.some(value => !["present", "none_observed"].includes(value))
          || (transport.link === "not_detected" && transport.ip !== "none_observed")
          || (detailed && (transport.ip === "present") !== addresses.slice(1).includes("present")))
        : (transport.link !== "unknown" || addresses.some(value => value !== "unknown"))) {
        throw new Error("invalid report");
      }
    }
    const radios = hasInterfaceReport ? report.wifi_interfaces : [];
    if (hasInterfaceReport && (!observed || !detailed || !Array.isArray(radios) || radios.length > 8
        || typeof report.observed_at !== "string"
        || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(report.observed_at)
        || !Number.isFinite(Date.parse(report.observed_at))
        || new Date(report.observed_at).toISOString() !== report.observed_at.replace(/Z$/, ".000Z")))
      throw new Error("invalid report");
    for (const interfaceReport of radios) {
      if (!exactKeys(interfaceReport, ["bus", "stage", "dhcp4", "link", "ipv4", "ipv6"])
          || !["internal", "usb", "unknown"].includes(interfaceReport.bus)
          || !["unknown", "unmanaged", "unavailable", "disconnected", "connecting",
            "authentication", "authentication_failed", "ip_config", "ip_failed", "connected", "failed"]
            .includes(interfaceReport.stage)
          || !["observed", "unknown"].includes(interfaceReport.dhcp4)
          || !["down", "waiting", "unknown", "up"].includes(interfaceReport.link)
          || [interfaceReport.ipv4, interfaceReport.ipv6].some(value => !["present", "none_observed"].includes(value)))
        throw new Error("invalid interface report");
    }
    const summary = {observed, wifi: report.wifi, ethernet: report.ethernet};
    return hasInterfaceReport ? {...summary, radios, observedAt: report.observed_at} : summary;
  };

  const wifiReasons = ["iw_missing", "probe_timeout", "probe_failed", "output_too_large", "no_radio_reported"];
  const projectWifiCapabilities = (raw) => {
    if (typeof raw !== "string" || !raw.length || raw.length > 4096) throw new Error("invalid report");
    const report = JSON.parse(raw);
    if (exactKeys(report, ["wifi_capabilities", "reason", "radios"])
        && report.wifi_capabilities === "unavailable" && wifiReasons.includes(report.reason)
        && Array.isArray(report.radios) && report.radios.length === 0) {
      return {reason: report.reason, radios: []};
    }
    if (!exactKeys(report, ["wifi_capabilities", "radios"]) || report.wifi_capabilities !== "observed"
        || !Array.isArray(report.radios) || !report.radios.length || report.radios.length > 16) {
      throw new Error("invalid report");
    }
    for (const radio of report.radios) {
      if (!exactKeys(radio, ["mesh_point_declared", "ap_client_channels"])
          || typeof radio.mesh_point_declared !== "boolean"
          || (radio.ap_client_channels !== null && (!Number.isInteger(radio.ap_client_channels)
            || radio.ap_client_channels < 1 || radio.ap_client_channels > 64))) throw new Error("invalid radio");
    }
    return {reason: null, radios: report.radios};
  };

  function bindFile(input, clear, read, reject) {
    let revision = 0;
    input.addEventListener("change", async () => {
      const current = ++revision;
      const file = input.files?.[0];
      clear();
      if (!file) return;
      try {
        if (!file.size || file.size > 4096) throw new Error("invalid report");
        const raw = await file.text();
        if (current === revision) read(raw);
      } catch {
        if (current === revision) reject();
      } finally {
        if (current === revision) input.value = "";
      }
    });
  }

  if (typeof module !== "undefined" && module.exports) module.exports = {project, projectNetwork, projectWifiCapabilities};
  if (typeof document === "undefined") return;
  const panel = document.querySelector("[data-station-status]");
  if (panel) {
    const message = panel.querySelector("[data-status-message]");
    const details = panel.querySelector("[data-status-details]");
    const board = details.querySelector("[data-status-board]");
    const image = details.querySelector("[data-status-image]");
    const plan = details.querySelector("[data-status-plan]");
    bindFile(panel.querySelector("[data-status-file]"), () => {
      details.hidden = true;
      board.textContent = image.textContent = plan.textContent = message.textContent = "";
    }, raw => {
      const summary = project(raw);
      board.textContent = summary.board === "unverified" ? panel.dataset.unknown : summary.board;
      image.textContent = summary.image === "unknown" ? panel.dataset.unknown : summary.image;
      plan.textContent = {valid: panel.dataset.planValid, invalid: panel.dataset.planInvalid,
        not_provided: panel.dataset.planMissing}[summary.plan];
      details.hidden = false;
      message.textContent = {target: panel.dataset.target, different: panel.dataset.different,
        unknown: panel.dataset.matchUnknown}[summary.match];
    }, () => { message.textContent = panel.dataset.invalid; });
  }

  const network = document.querySelector("[data-station-network]");
  if (network) {
    const message = network.querySelector("[data-network-message]");
    const table = network.querySelector("[data-network-details]");
    const cells = Array.from(table.querySelectorAll("[data-transport][data-stage]"));
    const {up, down, waiting, absent, unknown, present, missing} = network.dataset;
    const link = {up, down, waiting, not_detected: absent, unknown};
    const address = {present, none_observed: missing, unknown};
    const deviceTable = network.querySelector("[data-network-interfaces]");
    const rows = deviceTable.querySelector("tbody");
    const timestamp = network.querySelector("[data-network-observation-time]");
    const timestampValue = timestamp.querySelector("[data-network-observation-value]");
    const labels = new Map(Array.from(network.querySelectorAll("[data-network-label]"),
      item => [item.dataset.networkLabel, item.content.textContent.trim()]));
    bindFile(network.querySelector("[data-network-file]"), () => {
      table.hidden = true;
      message.textContent = "";
      for (const cell of cells) cell.textContent = "";
      deviceTable.hidden = true;
      timestamp.hidden = true;
      timestampValue.replaceChildren();
      rows.replaceChildren();
    }, raw => {
      const report = projectNetwork(raw);
      message.textContent = report.observed ? network.dataset.observed : network.dataset.unavailable;
      if (!report.observed) return;
      for (const cell of cells) {
        const status = report[cell.dataset.transport];
        const stage = cell.dataset.stage;
        cell.textContent = stage === "link" ? link[status.link] : address[status[stage] ?? "unknown"];
      }
      table.hidden = false;
      if (report.observedAt) {
        const timeLabel = document.createElement("time");
        timeLabel.dateTime = report.observedAt;
        timeLabel.textContent = report.observedAt.replace("T", " ").replace("Z", " UTC");
        timestampValue.replaceChildren(timeLabel);
        timestamp.hidden = false;
      }
      const radios = report.radios ?? [];
      radios.forEach((radio, index) => {
        const row = rows.insertRow();
        const header = document.createElement("th");
        header.scope = "row";
        header.textContent = `${index + 1} · ${labels.get(radio.bus)}`;
        row.append(header);
        row.insertCell().textContent = link[radio.link];
        row.insertCell().textContent = labels.get(radio.stage);
        row.insertCell().textContent = address[radio.ipv4];
        row.insertCell().textContent = address[radio.ipv6];
        row.insertCell().textContent = labels.get(radio.dhcp4 === "observed" ? "dhcp-observed" : "unknown");
      });
      deviceTable.hidden = radios.length === 0;
    }, () => { message.textContent = network.dataset.invalid; });
  }
  const capabilities = document.querySelector("[data-station-wifi-capabilities]");
  if (capabilities) {
    const message = capabilities.querySelector("[data-capabilities-message]");
    const table = capabilities.querySelector("[data-capabilities-details]");
    const rows = table.querySelector("tbody");
    const reasonMessages = new Map(Array.from(capabilities.querySelectorAll("[data-capabilities-reason]"),
      reason => [reason.dataset.capabilitiesReason, reason.content.textContent.trim()]));
    bindFile(capabilities.querySelector("[data-capabilities-file]"), () => {
      table.hidden = true;
      rows.replaceChildren();
      message.textContent = "";
    }, raw => {
      const report = projectWifiCapabilities(raw);
      if (report.reason) {
        message.textContent = reasonMessages.get(report.reason);
        return;
      }
      message.textContent = capabilities.dataset.observed;
      report.radios.forEach((radio, index) => {
        const row = rows.insertRow();
        const radioNumber = document.createElement("th");
        radioNumber.scope = "row";
        radioNumber.textContent = String(index + 1);
        row.append(radioNumber);
        row.insertCell().textContent = radio.mesh_point_declared ? capabilities.dataset.declared
          : capabilities.dataset.notDeclared;
        const channels = radio.ap_client_channels;
        row.insertCell().textContent = channels === null ? capabilities.dataset.notDeclared
          : channels === 1 ? capabilities.dataset.oneChannel : `${capabilities.dataset.upTo} ${channels}`;
      });
      table.hidden = false;
    }, () => { message.textContent = capabilities.dataset.invalid; });
  }
})();
