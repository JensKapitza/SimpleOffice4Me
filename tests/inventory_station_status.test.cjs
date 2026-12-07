const {test} = require("node:test");
const assert = require("node:assert/strict");
const {project, projectNetwork, projectWifiCapabilities} = require("../static/js/inventory_station_status");

const base = {
  state: "unpaired", hardware: "Raspberry Pi Zero 2 W", arch: "aarch64",
  image_profile: "trixie-arm64", image_model_match: "target", network_join: "not_requested",
  local_store: "not_initialized", setup_plan: "not_provided",
};
const view = data => project(JSON.stringify(data));

test("projects the native x64 test profile without classifying it as a Pi", () => {
  const x64 = {...base, arch: "x86_64", hardware: "x64 PC/VM", image_profile: "trixie-amd64-test"};
  assert.deepEqual(view(x64), {board: "x64 PC/VM", image: "trixie-amd64-test", match: "target", plan: "not_provided"});
  assert.throws(() => view({...x64, arch: "aarch64"}), /invalid report/);
});
test("reports only board, image compatibility and setup status", () => {
  assert.deepEqual(view(base), {board: "Raspberry Pi Zero 2 W", image: "trixie-arm64", match: "target", plan: "not_provided"});
  assert.deepEqual(view({...base, hardware: "Raspberry Pi Zero W", image_model_match: "different",
    setup_plan: "valid", station_id: "lager-1", scanner_requested: "usb-hid"}),
  {board: "Raspberry Pi Zero W", image: "trixie-arm64", match: "different", plan: "valid"});
  assert.equal(view({...base, hardware: "unverified", image_model_match: "unknown"}).match, "unknown");
});

test("contradictory, malformed or oversized reports do not become accepted state", () => {
  for (const data of [
    {...base, hardware: "Raspberry Pi Zero W"},
    {...base, hardware: "<img onerror=alert(1)>"},
    {...base, passphrase: "synthetic-extra"},
    {...base, state: "paired"},
    {...base, setup_plan: "valid", station_id: "--x", scanner_requested: "usb-hid"},
    {...base, setup_plan: "valid"},
    [],
    null,
  ]) assert.throws(() => view(data), /invalid report/);
  assert.throws(() => project(" ".repeat(4097)), /invalid report/);
  assert.throws(() => project("{"));
});

const network = {
  network_probe: "observed", pairing: "not_implemented",
  wifi: {link: "waiting", ip: "none_observed"}, ethernet: {link: "up", ip: "present"},
};
const readNetwork = value => projectNetwork(JSON.stringify(value));

test("Wi-Fi and Ethernet preserve separate link and address states", () => {
  assert.deepEqual(readNetwork(network), {observed: true, wifi: network.wifi, ethernet: network.ethernet});
  const unknown = {link: "unknown", ip: "unknown"};
  assert.deepEqual(readNetwork({...network, network_probe: "unavailable", wifi: unknown, ethernet: unknown}),
    {observed: false, wifi: unknown, ethernet: unknown});
});

test("network viewer rejects non-redacted, wrong-format and contradictory snapshots", () => {
  for (const data of [
    base, {...network, ip: "192.0.2.1"}, {...network, pairing: "paired"},
    {...network, wifi: {...network.wifi, ssid: "test"}},
    {...network, wifi: {link: "not_detected", ip: "present"}},
    {...network, network_probe: "unavailable"},
    {...network, ethernet: null}, {...network, wifi: {link: "up", ip: "unknown"}}, null,
  ]) assert.throws(() => readNetwork(data), /invalid report/);
  assert.throws(() => projectNetwork(" ".repeat(4097)), /invalid report/);
});

test("ARMv6 SD reports distinguish original Zero, Pi 1 and Zero 2 W", () => {
  const zero = {...base, hardware: "Raspberry Pi Zero W", image_profile: "trixie-armel-zero", arch: "armv6l"};
  assert.deepEqual(view(zero), {board: "Raspberry Pi Zero W", image: "trixie-armel-zero", match: "target", plan: "not_provided"});
  assert.throws(() => view({...zero, arch: "aarch64"}), /invalid report/);
  assert.throws(() => view({...zero, hardware: "Raspberry Pi Zero 2 W"}), /invalid report/);
  assert.deepEqual(view({...zero, hardware: "Raspberry Pi Model B", image_model_match: "different"}),
    {board: "Raspberry Pi Model B", image: "trixie-armel-zero", match: "different", plan: "not_provided"});
});

test("Wi-Fi capabilities preserve per-radio combinations, without inferring actual mesh", () => {
  const viewWifi = value => projectWifiCapabilities(JSON.stringify(value));
  const radios = [{mesh_point_declared: true, ap_client_channels: null},
    {mesh_point_declared: false, ap_client_channels: 1}, {mesh_point_declared: false, ap_client_channels: 2}];
  assert.deepEqual(viewWifi({wifi_capabilities: "observed", radios}), {reason: null, radios});
  for (const reason of ["iw_missing", "probe_timeout", "probe_failed", "output_too_large", "no_radio_reported"]) {
    assert.deepEqual(viewWifi({wifi_capabilities: "unavailable", reason, radios: []}), {reason, radios: []});
  }
});

test("Wi-Fi capabilities reject identities, raw errors, mismatched and out-of-bounds reports", () => {
  const radio = {mesh_point_declared: false, ap_client_channels: 1};
  const observed = radios => ({wifi_capabilities: "observed", radios});
  const bad = [
    observed([{...radio, phy: "do-not-display"}]), observed([{...radio, ap_client_channels: 0}]),
    observed([{...radio, ap_client_channels: 65}]), observed([{...radio, ap_client_channels: "1"}]),
    observed([{...radio, mesh_point_declared: 1}]), observed([]), observed(Array(17).fill(radio)),
    {wifi_capabilities: "unavailable", reason: "probe_failed", radios: [radio]},
    {wifi_capabilities: "unavailable", reason: "sensitive-driver-output", radios: []},
    {...observed([radio]), ssid: "do-not-display"},
  ];
  for (const report of bad) assert.throws(() => projectWifiCapabilities(JSON.stringify(report)));
  assert.throws(() => projectWifiCapabilities(" ".repeat(4097)));
});

test("network viewer distinguishes IPv6-only links from IPv4 and checks aggregate consistency", () => {
  const viewNetwork = data => projectNetwork(JSON.stringify(data));
  const wireless = {link: "up", ip: "present", ipv4: "none_observed", ipv6: "present"};
  const wired = {link: "not_detected", ip: "none_observed", ipv4: "none_observed", ipv6: "none_observed"};
  const current = {network_probe: "observed", pairing: "not_implemented", wifi: wireless, ethernet: wired};
  assert.deepEqual(viewNetwork(current), {observed: true, wifi: wireless, ethernet: wired});
  for (const [transport, report] of [
    ["wifi", {...wireless, ip: "none_observed"}], ["wifi", {...wireless, ipv6: "unknown"}],
    ["wifi", {...wireless, ipv4: "192.0.2.25"}], ["ethernet", {link: "up", ip: "present"}],
  ]) assert.throws(() => viewNetwork({...current, [transport]: report}));
});

test("extended network observations require a real canonical UTC date", () => {
  const radio = {bus: "internal", stage: "connected", dhcp4: "observed",
    link: "up", ipv4: "present", ipv6: "none_observed"};
  const report = {...network, wifi: {link: "up", ip: "present", ipv4: "present", ipv6: "none_observed"},
    ethernet: {link: "not_detected", ip: "none_observed", ipv4: "none_observed", ipv6: "none_observed"},
    wifi_interfaces: [radio]};
  const timestamp = "2024-02-29T23:59:59Z";
  assert.deepEqual(readNetwork({...report, observed_at: timestamp}),
    {observed: true, wifi: report.wifi, ethernet: report.ethernet, radios: [radio], observedAt: timestamp});
  for (const invalid of ["2026-02-29T10:00:00Z", "2026-04-31T10:00:00Z", "2026-12-07T24:00:00Z",
    "2026-13-01T10:00:00Z", "2026-12-07T10:00:00+00:00"]) {
    assert.throws(() => readNetwork({...report, observed_at: invalid}), /invalid report/, invalid);
  }
});
