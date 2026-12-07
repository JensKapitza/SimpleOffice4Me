"use strict";
const { keyStation, elapsedMs } = require("../static/js/kids_reaction_game.js");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const script = readFileSync(new URL("../static/js/kids_reaction_rooms.js", `file://${__filename}`), "utf8");
const drain = () => new Promise(setImmediate);

function mockElement() {
  const listeners = new Map();
  return {
    dataset: {}, hidden: false, textContent: "", disabled: false, value: "", focused: false, children: [],
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    getAttribute(name) { return this.attributes[name] ?? null; },
    addEventListener: (event, handle) => listeners.set(event, handle),
    focus() { this.focused = true; },
    replaceChildren(...items) { this.children = items; },
    dispatch(type, fields = {}) {
      const event = { target: this, prevented: false, preventDefault() { this.prevented = true; }, ...fields };
      listeners.get(type)?.(event);
      return event;
    },
  };
}

function harness(token = "fictive-station-token", search = "", withUsb = false, options = {}) {
  const elements = new Map();
  const get = (name) => {
    if (!elements.has(name)) elements.set(name, mockElement());
    return elements.get(name);
  };
  const calls = [];
  const navigated = [];
  const bindings = [];
  const responses = [];
  const jobs = new Map();
  const frames = [];
  if (options.profileEnabled) {
    const row = mockElement();
    const field = mockElement();
    field.dataset.picoButton = "5";
    field.closest = () => row;
    field.options = [{value:""}, {value:"reaction", dataset:{picoUrl:"/kids/reaktionsparcours/"}}];
    bindings.push(field);
    get("pico-bindings").querySelectorAll = () => bindings;
  }
  const document = {
    ...mockElement(), hidden: false,
    createElement: mockElement,
    querySelector: () => ({
      dataset: { api: "/rooms/api", csrf: "fictive-csrf-token", en: "1", qr: "/rooms/qr",
        picoProfile: options.profileEnabled ? "/rooms/pico-profile/0000000000000000" : undefined },
      querySelector: (selector) => get(selector.match(/^\[data-room-([a-z-]+)\]$/)[1]),
    }),
  };
  let now = 100;
  let timerId = 0;
  const window = {
    ...mockElement(),
    location: { search, origin:"https://localhost", href:"https://localhost/rooms", assign: url => navigated.push(url) },
    setTimeout(fn, delay) { jobs.set(++timerId, { fn, delay }); return timerId; },
    clearTimeout(id) { jobs.delete(id); },
    requestAnimationFrame(fn) { frames.push(fn); },
  };
  const snapshot = (overrides = {}) => ({
    station: 2, role: "station", join_code: null, phase: "lobby", mode: "practice",
    target: null, stations: [1, 2], turn: 1, rows: [], scores: [], winner: null, ...overrides,
  });
  const respond = (next) => responses.push(next);
  async function cycle(delay = 500) {
    const timer = [...jobs].find(([, item]) => item.delay === delay);
    assert.ok(timer, `No timer for ${delay} ms`);
    jobs.delete(timer[0]);
    now += delay;
    timer[1].fn();
    await drain();
  }
  const chosen = [];
  const board = { commands: [], status: null, event: null };
  window.top = window;
  window.isSecureContext = !options.insecure;
  class FakeSerial {
    constructor(port, event, status) {
      assert.equal(port, "explicit port");
      board.event = event;
      board.status = status;
    }
    async open() { if (!options.manualHandshake) board.status("ready"); }
    arm(target) { board.commands.push({ arm: { ...target } }); }
    off() { board.commands.push("stop"); }
    async close() { board.commands.push("close"); }
  }
  class FakeArray extends FakeSerial {
    identity = "3322110055447766";
    count = 7;
    mode = options.arrayGameReady ? "game" : options.profileEnabled ? "shortcut" : "locked";
    permission = Boolean(options.arrayGameReady);
    begin() { board.commands.push("begin"); return options.arrayConfirm ?? Promise.resolve(true); }
    finish() { board.commands.push("finish"); return Promise.resolve(true); }
    setMode(mode) { board.commands.push("mode:" + mode); }
    locate() { board.commands.push("locate:" + this.identity); }
  }
  runInNewContext(script, {
    document, window, AbortController, URLSearchParams, URL,
    navigator: withUsb ? { serial: { async requestPort(portOptions) {
      chosen.push(portOptions);
      if (options.waitForPicker) await options.waitForPicker;
      if (options.cancelPicker) throw Object.assign(new Error("Cancelled"), { name: "NotFoundError" });
      return "explicit port";
    } } } : {},
    KidsReactionUsb: withUsb ? { UsbStations: FakeSerial, PORT_FILTERS: [{ usbVendorId: 0x10c4 }] } : undefined,
    KidsReactionArrayUsb: options.arrayEnabled ? {ArrayStations: FakeArray} : undefined,
    KidsReactionGame: { keyStation, elapsedMs: (start) => elapsedMs(start, now) },
    performance: { now: () => now },
    async fetch(url, options) {
      calls.push({ url, body: options.body ? JSON.parse(options.body) : null, headers: options.headers, keepalive: options.keepalive });
      const payload = responses.shift();
      assert.ok(payload, "Expected a fake response for this HTTP request");
      return { ok:true, json: async () => payload };
    },
  });
  async function join() {
    respond(snapshot({ token }));
    get("code").value = "aaab2222";
    get("join").dispatch("submit");
    await drain();
    assert.equal(calls[0].body.code, "AAAB2222");
    assert.equal(calls[0].url, "/rooms/api");
    assert.equal(get("code").value, "");
    assert.ok(get("keyboard").focused);
  }
  return { get, calls, navigated, bindings, document, window, frames, snapshot, respond, cycle, join, board, chosen, clock: (ms) => { now += ms; } };
}

test("only the assigned station receives the visible touch/key cue; valid local presses are sent exactly once", async () => {
  const h = harness();
  await h.join();
  h.respond(h.snapshot({ phase: "playing", target: { station: 1, ticket: 1, window: 7000 } }));
  await h.cycle();
  assert.equal(h.get("target").textContent, "Active station: 1");
  assert.equal(h.get("touch").dataset.active, "no");
  assert.equal(h.calls.filter((x) => x.body.action === "ack").length, 0);
  const own = h.snapshot({ phase: "playing", target: { station: 2, ticket: 2, window: 7000 } });
  h.respond(own);
  h.respond(own);
  await h.cycle();
  assert.equal(h.calls.at(-1).body.action, "ack");
  assert.equal(h.get("touch").disabled, true);
  h.frames.shift()();
  assert.equal(h.get("touch").textContent, "Touch me · Key 2");
  assert.equal(h.get("prompt").textContent, "Touch me · Key 2");
  assert.equal(h.get("touch").disabled, false);

  const keyboard = h.get("keyboard");
  const touch = h.get("touch");
  assert.equal(keyboard.dispatch("keydown", { key: "1" }).prevented, false);
  assert.equal(keyboard.dispatch("keydown", { key: "2", repeat: true }).prevented, false);
  assert.equal(keyboard.dispatch("keydown", { key: "2", ctrlKey: true }).prevented, false);
  assert.equal(keyboard.dispatch("keydown", { key: "2", target: h.get("leave") }).prevented, false);
  h.document.dispatch("keydown", { key: "2" });
  assert.equal(h.calls.filter((x) => x.body.action === "press").length, 0);
  h.clock(241);
  h.respond(h.snapshot({ phase: "playing", target: { station: 1, ticket: 3, window: 7000 } }));
  assert.equal(keyboard.dispatch("keydown", { key: "2" }).prevented, true);
  touch.dispatch("click");
  await drain();
  assert.equal(h.calls.filter((x) => x.body.action === "press").length, 1);
  assert.deepEqual(h.calls.at(-1).body, { action: "press", ticket: 2, ms: 241 });
  assert.equal(h.calls.at(-1).headers["X-CSRF-Token"], "fictive-csrf-token");
  assert.equal(h.calls.at(-1).headers["X-Reaction-Station"], "fictive-station-token");
  assert.equal(h.get("touch").disabled, true);
});

test("visibility loss clears the cue, releases the room and never automatically reconnects", async () => {
  const h = harness();
  await h.join();
  const own = h.snapshot({ phase: "playing", target: { station: 2, ticket: 1, window: 7000 } });
  h.respond(own);
  h.respond(own);
  await h.cycle();
  assert.equal(h.frames.length, 1);
  h.respond({ phase: "closed" });
  h.document.hidden = true;
  h.document.dispatch("visibilitychange");
  h.frames.shift()();
  assert.equal(h.get("touch").disabled, true);
  assert.equal(h.get("play").hidden, true);
  assert.equal(h.get("entry").hidden, false);
  h.document.hidden = false;
  h.document.dispatch("visibilitychange");
  await drain();
  assert.equal(h.calls.at(-1).body.action, "leave");
  assert.equal(h.calls.at(-1).keepalive, true);
});

test("host stop releases everyone and clears the visible code", async () => {
  const h = harness();
  h.respond(h.snapshot({ station: 1, role: "host", token: "host-token", join_code: "ABCDEFGH" }));
  h.get("host").dispatch("click");
  await drain();
  assert.equal(h.get("invite").hidden, false);
  assert.match(h.get("invite").textContent, /ABCDEFGH/);
  assert.equal(h.get("leave").textContent, "Stop room for everyone");
  h.respond({ phase: "closed" });
  h.get("leave").dispatch("click");
  await drain();
  assert.equal(h.calls.at(-1).body.action, "stop");
  assert.equal(h.get("play").hidden, true);
  assert.equal(h.get("active").hidden, true);
  assert.equal(h.get("invite").textContent, "");
});

test("host invite shows a QR code that disappears when the room closes", async () => {
  const h = harness();
  h.respond(h.snapshot({ station: 1, role: "host", token: "host-token", join_code: "ABCDEFGH" }));
  h.get("host").dispatch("click");
  await drain();
  assert.equal(h.get("qr-wrap").hidden, false);
  assert.equal(h.get("qr").getAttribute("src"), "/rooms/qr?code=ABCDEFGH");
  h.respond({ phase: "closed" });
  h.get("leave").dispatch("click");
  await drain();
  assert.equal(h.get("qr-wrap").hidden, true);
  assert.equal(h.get("qr").getAttribute("src"), null);
});

test("host can start the ordered room mode and players see its status", async () => {
  const h = harness();
  h.respond(h.snapshot({ station: 1, role: "host", token: "host-token", join_code: "ABCDEFGH" }));
  h.get("host").dispatch("click");
  await drain();
  h.get("mode").value = "ordered";
  const playing = h.snapshot({
    station: 1, role: "host", phase: "playing", mode: "ordered", turn: 1,
    sequence: [1, 2, 1, 2, 2, 1], target: { station: 1, ticket: 1, window: 0 },
  });
  h.respond(playing);
  h.respond(playing);
  h.get("start").dispatch("click");
  await drain();
  assert.deepEqual(h.calls.findLast((call) => call.body.action === "start").body,
    { action: "start", mode: "ordered" });
  assert.equal(h.get("notice").textContent, "Sequence round");
});

test("shared room code from the URL is prefilled, invalid codes are ignored", async () => {
  const good = harness("fictive-station-token", "?code=abcdefgh");
  assert.equal(good.get("code").value, "ABCDEFGH");
  const bad = harness("fictive-station-token", "?code=evil!!!");
  assert.equal(bad.get("code").value, "");
  const none = harness();
  assert.equal(none.get("code").value, "");
});

test("explicitly selected Pico submits its own time once, never browser arrival delay", async () => {
  const h = harness("fictive-station-token", "", true);
  h.get("usb").dispatch("click");
  assert.equal(h.chosen.length, 0);
  h.get("usb").dispatch("click", { isTrusted: true });
  await drain();
  assert.equal(h.chosen.length, 1);
  await h.join();
  const target = h.snapshot({ phase: "playing", target: { station: 2, ticket: 9, window: 7000 } });
  h.respond(target);
  h.respond(target);
  await h.cycle();
  assert.deepEqual(h.board.commands, [{ arm: { ticket: 9, id: 1, window: 7000 } }]);
  assert.equal(h.calls.at(-1).body.action, "ack");
  assert.equal(h.frames.length, 0);
  h.get("touch").dispatch("click");
  h.get("keyboard").dispatch("keydown", { key: "2" });
  h.board.event({ type: "hit", id: 1, ticket: 9, ms: 173 });
  h.board.event({ type: "target", id: 1, ticket: 8, window: 7000 });
  assert.equal(h.calls.filter((call) => call.body.action === "press").length, 0);
  h.board.event({ type: "target", id: 1, ticket: 9, window: 7000 });
  assert.equal(h.get("touch").textContent, "Press the lit button");
  assert.equal(h.get("touch").disabled, true);
  h.clock(950);
  h.respond(h.snapshot({ phase: "playing", target: { station: 1, ticket: 10, window: 7000 } }));
  h.board.event({ type: "hit", id: 1, ticket: 9, ms: 173 });
  h.board.event({ type: "hit", id: 1, ticket: 9, ms: 184 });
  await drain();
  assert.equal(h.calls.filter((call) => call.body.action === "press").length, 1);
  assert.deepEqual(h.calls.at(-1).body, { action: "press", ticket: 9, ms: 173 });
  assert.equal(h.calls.at(-1).headers["X-Reaction-Station"], "fictive-station-token");
  assert.equal(h.board.commands.at(-1), "stop");
});

test("loss of connected Pico ends the current room, without switching to virtual input", async () => {
  const h = harness("fictive-station-token", "", true);
  h.get("usb").dispatch("click", { isTrusted: true });
  await drain();
  await h.join();
  const target = h.snapshot({ phase: "playing", target: { station: 2, ticket: 3, window: 7000 } });
  h.respond(target);
  h.respond(target);
  await h.cycle();
  h.respond({ phase: "closed" });
  h.board.status("lost");
  h.board.event({ type: "hit", id: 1, ticket: 3, ms: 30 });
  await drain();
  assert.equal(h.calls.at(-1).body.action, "leave");
  assert.equal(h.calls.filter((call) => call.body.action === "press").length, 0);
  assert.equal(h.get("entry").hidden, false);
  assert.equal(h.get("touch").disabled, true);
  assert.equal(h.board.commands.at(-1), "close");
});

test("pending Pico setup visibly blocks room entry and can be cancelled without a late callback switching input", async () => {
  const h = harness("fictive-station-token", "?code=abcdefgh", true, { manualHandshake: true });
  h.get("usb").dispatch("click", { isTrusted: true });
  await drain();
  assert.equal(h.get("host").disabled, true);
  assert.equal(h.get("join-submit").disabled, true);
  assert.equal(h.get("code").disabled, true);
  assert.equal(h.get("usb").textContent, "Cancel Pico setup");
  h.get("host").dispatch("click");
  h.get("join").dispatch("submit");
  assert.equal(h.calls.length, 0);

  h.get("usb").dispatch("click", { isTrusted: true });
  assert.equal(h.get("host").disabled, false);
  assert.equal(h.get("join-submit").disabled, false);
  assert.equal(h.get("code").value, "ABCDEFGH");
  assert.deepEqual(h.board.commands, ["close"]);
  assert.match(h.get("usb-status").textContent, /On-screen/);
  h.board.status("ready");
  assert.match(h.get("usb-status").textContent, /On-screen/);
  await h.join();
  const target = h.snapshot({ phase: "playing", target: { station: 2, ticket: 3, window: 7000 } });
  h.respond(target);
  h.respond(target);
  await h.cycle();
  assert.equal(h.frames.length, 1);
  assert.deepEqual(h.board.commands, ["close"]);
});

test("Pico setup reports a cancelled chooser separately from incompatible firmware", async () => {
  const cancelled = harness("token", "", true, { cancelPicker: true });
  cancelled.get("usb").dispatch("click", { isTrusted: true });
  await drain();
  assert.match(cancelled.get("usb-status").textContent, /No adapter selected/);
  assert.equal(cancelled.get("host").disabled, false);

  const wrong = harness("token", "", true, { manualHandshake: true });
  wrong.get("usb").dispatch("click", { isTrusted: true });
  await drain();
  wrong.board.status("unrecognized");
  assert.match(wrong.get("usb-status").textContent, /did not answer.*firmware/i);
  assert.equal(wrong.get("host").disabled, false);

  const unsupported = harness("token", "", true, { insecure: true });
  assert.match(unsupported.get("usb-status").textContent, /trusted HTTPS/);
  assert.equal(unsupported.get("host").disabled, false);
});

test("leaving while the browser chooser is open ignores its later selection", async () => {
  let finishPicker;
  const waitForPicker = new Promise((resolve) => { finishPicker = resolve; });
  const h = harness("token", "", true, { waitForPicker });
  h.get("usb").dispatch("click", { isTrusted: true });
  assert.equal(h.get("usb").disabled, true);
  h.get("usb").dispatch("click", { isTrusted: true });
  assert.equal(h.chosen.length, 1);

  h.document.hidden = true;
  h.document.dispatch("visibilitychange");
  h.document.hidden = false;
  finishPicker();
  await drain();
  assert.equal(h.board.status, null);
  assert.equal(h.get("usb").disabled, false);
  assert.equal(h.get("host").disabled, false);
  assert.equal(h.calls.length, 0);
});

test("array setup shows confirmed identity, blocks rooms and never dispatches a workflow", async () => {
  const h = harness("fake", "", true, {arrayEnabled:true});
  assert.equal(h.get("usb-protocol-wrap").hidden, false);
  h.get("usb-protocol").value = "array";
  h.get("usb").dispatch("click", {isTrusted:true});
  await drain();
  assert.equal(h.get("usb-array").hidden, false);
  assert.match(h.get("usb-array-identity").textContent, /3322110055447766.*7 buttons/);
  assert.match(h.get("usb-array-status").textContent, /Connected.*Locked.*DIP/);
  assert.equal(h.get("usb-array-game").disabled, true);
  assert.equal(h.get("code").disabled, true);
  h.get("host").dispatch("click", {isTrusted:true});
  h.get("join").dispatch("submit");
  h.get("usb-array-locate").dispatch("click"); // not a physical UI gesture
  assert.deepEqual(h.board.commands, []);
  h.get("usb-array-locate").dispatch("click", {isTrusted:true});
  assert.deepEqual(h.board.commands, ["locate:3322110055447766"]);
  h.board.event({type:"button", button:3});
  assert.equal(h.get("usb-array-note").textContent, "Button pressed: 3");
  assert.deepEqual(h.calls, []);
  h.document.hidden = true;
  h.document.dispatch("visibilitychange");
  assert.equal(h.get("usb-array").hidden, true);
  assert.equal(h.get("code").disabled, false);
  assert.deepEqual(h.board.commands, ["locate:3322110055447766", "close"]);
});

test("array room waits for firmware acknowledgement and forwards only the granted cue", async () => {
  let approve;
  const arrayConfirm = new Promise(resolve => { approve = resolve; });
  const h = harness("fictive-station-token", "", true, {arrayEnabled:true, arrayGameReady:true, arrayConfirm});
  h.get("usb-protocol").value = "array";
  h.get("usb").dispatch("click", {isTrusted:true});
  await drain();
  assert.equal(h.get("host").disabled, false);
  h.respond(h.snapshot({token:"fictive-station-token"}));
  h.get("code").value = "AAAB2222";
  h.get("join").dispatch("submit");
  assert.deepEqual(h.board.commands, ["begin"]);
  assert.equal(h.calls.length, 0);
  assert.equal(h.get("host").disabled, true);
  approve(true);
  await drain();
  assert.equal(h.calls[0].body.action, "join");
  const target = h.snapshot({phase:"playing", target:{station:2, ticket:7, window:4500}});
  h.respond(target);
  h.respond(target);
  await h.cycle();
  assert.equal(h.board.commands.at(-1).arm.ticket, 7);
  h.board.event({type:"hit", id:1, ticket:7, ms:82});
  assert.equal(h.calls.filter(x => x.body.action === "press").length, 0);
  h.board.event({type:"target", id:1, ticket:7});
  h.respond(target);
  h.board.event({type:"hit", id:1, ticket:7, ms:82});
  await drain();
  assert.deepEqual(h.calls.at(-1).body, {action:"press", ticket:7, ms:82});
  h.respond({});
  h.get("leave").dispatch("click");
  await drain();
  assert.equal(h.board.commands.includes("finish"), true);
  assert.equal(h.calls.at(-1).body.action, "leave");
  assert.equal(h.get("usb-array").hidden, false);
});

test("per-board page shortcut requires deliberate opt-in and never navigates for an unbound button", async () => {
  const h = harness("fake", "", true, {arrayEnabled:true, profileEnabled:true});
  h.respond({name:"Werkstatt", bindings:{"5":"reaction"}});
  h.get("usb-protocol").value = "array";
  h.get("usb").dispatch("click", {isTrusted:true});
  await drain();
  assert.match(h.get("usb-array-identity").textContent, /^Werkstatt .*3322110055447766/);
  assert.equal(h.calls[0].url, "/rooms/pico-profile/3322110055447766");
  assert.equal(h.calls[0].body, null);
  const arm = h.get("pico-profile-arm");
  assert.equal(arm.getAttribute("aria-pressed"), "false");
  h.board.event({type:"button", button:5});
  arm.dispatch("click"); // not trusted
  h.board.event({type:"button", button:5});
  assert.deepEqual(h.navigated, []);
  arm.dispatch("click", {isTrusted:true});
  h.board.event({type:"button", button:4});
  assert.deepEqual(h.navigated, []);
  h.board.event({type:"button", button:5});
  h.board.event({type:"button", button:5});
  assert.deepEqual(h.navigated, ["https://localhost/kids/reaktionsparcours/"]);

  h.get("pico-profile-name").value = "Eingang";
  h.get("pico-profile-name").dispatch("input");
  assert.equal(arm.disabled, true);
  h.respond({name:"Eingang", bindings:{"5":"reaction"}});
  h.get("pico-profile-save").dispatch("click", {isTrusted:true});
  await drain();
  assert.deepEqual(h.calls[1].body, {name:"Eingang", bindings:{"5":"reaction"}});
  assert.equal(arm.getAttribute("aria-pressed"), "false");
  h.document.hidden = true;
  h.document.dispatch("visibilitychange");
  h.board.event({type:"button", button:5});
  assert.equal(h.navigated.length, 1);
});
