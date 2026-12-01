const {test} = require("node:test");
const assert = require("node:assert/strict");
const {project} = require("../static/js/inventory_station_status");

const base = {
  state: "unpaired", hardware: "Raspberry Pi Zero 2 W", arch: "aarch64",
  image_profile: "trixie-arm64", image_model_match: "target", network_join: "not_requested",
  local_store: "not_initialized", setup_plan: "not_provided",
};
const view = data => project(JSON.stringify(data));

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
