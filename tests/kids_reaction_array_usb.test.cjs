"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const {ArrayStations} = require("../static/js/kids_reaction_array_usb.js");

const epoch = "0123456789abcdef", id = "1111111122222222", other = "5555555566666666";
function setup() {
  const frames = [], events = [], statuses = [];
  let now = 10;
  const port = {removeEventListener() {}, async close() {}};
  const a = new ArrayStations(port, event => events.push(event), x => statuses.push(x), {epoch, now: () => now});
  a.send = frame => frames.push(frame);
  const emit = (verb, fields = "", identity = id, token = epoch) =>
    a.onLine([verb, token, identity, fields].filter(Boolean).join(" "));
  return {a, frames, events, statuses, emit, step(delta) { now += delta; a.tick(); }};
}

test("v2 requires explicit matching board identity and only accepts its heartbeat", () => {
  const c = setup();
  c.emit("READY2", "7 shortcut");
  assert.equal(c.a.ready, false);
  c.emit("READY2", "7 locked", id, "0123456789abcdea");
  assert.equal(c.a.ready, false);
  c.emit("READY2", "7 locked");
  assert.deepEqual(c.statuses, ["ready"]);
  assert.equal(c.a.permission, null);
  assert.equal(c.frames[0], `KEEP2 ${epoch} 1`);
  c.emit("PONG2", "1 locked 1", other);
  assert.equal(c.a.permission, null);
  c.emit("PONG2", "1 locked 0");
  assert.equal(c.a.permission, false);
  c.emit("PONG2", "1 game 1");
  assert.equal(c.a.permission, false);
  assert.equal(c.a.mode, "locked");
  c.step(1801);
  assert.deepEqual(c.statuses, ["ready", "lost"]);
});

test("requests are confirmed by sequence, denial, identity and mode; setup events stay deduplicated", () => {
  const c = setup();
  c.emit("READY2", "5 locked");
  c.emit("PONG2", "1 locked 0");
  assert.equal(c.a.setMode("shortcut"), true);
  assert.equal(c.a.locate(), false);
  c.emit("MODE2", "shortcut 2", other);
  c.emit("MODE2", "game 2");
  assert.equal(c.a.mode, "locked");
  c.emit("MODE2", "shortcut 2");
  assert.equal(c.a.mode, "shortcut");
  c.emit("BUTTON2", "1 5");
  c.emit("BUTTON2", "1 5");
  c.emit("BUTTON2", "2 6");
  assert.deepEqual(c.events.filter(x => x.type === "button"), [{type:"button", button:5}]);
  assert.equal(c.a.locate(), true);
  assert.equal(c.frames.at(-1), `LOCATE2 ${epoch} 3 ${id}`);
  c.emit("LOCATE2", "3", other);
  assert.ok(c.a.pending);
  c.emit("DENIED2", "3 mode");
  assert.ok(c.a.pending);
  c.emit("DENIED2", "3 locate");
  assert.equal(c.events.at(-1).type, "denied");
  assert.equal(c.a.locate(), true);
  c.emit("LOCATE2", "4");
  assert.equal(c.events.at(-1).type, "located");
});

test("unconfirmed commands time out without pretending a local mode changed", () => {
  const c = setup();
  c.emit("READY2", "5 locked");
  c.emit("PONG2", "1 locked 1");
  c.a.setMode("game");
  c.emit("PONG2", "2 game 1"); // sequence 2 belongs to MODE, not a keep
  assert.equal(c.a.mode, "locked");
  c.step(1101);
  assert.equal(c.events.at(-1).type, "not-confirmed");
  c.emit("MODE2", "game 2"); // late ack cannot complete a stale request
  assert.equal(c.a.mode, "locked");
});

test("browser v2 exchanges frames with the actual firmware session", {timeout: 7000}, async ({signal}) => {
  const {spawn} = require("node:child_process");
  const {createInterface} = require("node:readline");
  const {resolve} = require("node:path");
  const firmware = resolve(__dirname, "..", "hardware", "kids-reaction-pico");
  const python = `
import json
import sys
sys.path.insert(0, sys.argv[1])
from array_session import ArraySession
from button_modes import ButtonModes

now = 0
out = []
led = []
board = ArraySession("0123456789abc111", ButtonModes(5, lambda a, b: a-b), lambda: now,
                     lambda a, b: a-b, lambda data: out.append(data.decode().strip()),
                     lambda _: None, led.append)
for line in sys.stdin:
    item = json.loads(line)
    now += item.get("wait", 0)
    wire = (item["frame"] + chr(10)).encode() if "frame" in item else b""
    board.pump(tuple(i in item.get("keys", []) for i in range(1, 6)), wire, item.get("allow", False))
    print(json.dumps({"out": out, "led": led[-1], "mode": board.inputs.mode}), flush=True)
    out.clear()
`;
  const child = spawn(process.env.PYTHON ?? "python", ["-c", python, firmware], {signal});
  const cli = createInterface({input:child.stdout});
  const results = cli[Symbol.asyncIterator]();
  const c = setup();
  c.a.started = 10;
  let errors = "";
  child.stderr.setEncoding("utf8").on("data", part => { errors += part; });
  const closed = new Promise(resolve => child.once("close", resolve));
  try {
    let allowed = false;
    const device = async options => {
      child.stdin.write(JSON.stringify({allow:allowed, ...options}) + "\n");
      const row = await results.next();
      assert.equal(row.done, false, errors);
      const reply = JSON.parse(row.value);
      for (const frame of reply.out) c.a.onLine(frame);
      return reply;
    };
    const flush = async () => {
      while (c.frames.length) await device({frame:c.frames.shift()});
    };
    await device({});
    await device({wait:25});
    c.step(0);
    await flush();
    assert.equal(c.a.identity, "0123456789abc111");
    assert.equal(c.a.permission, false);
    c.a.setMode("game");
    await flush();
    assert.equal(c.events.at(-1).type, "denied");
    c.a.setMode("shortcut");
    await flush();
    assert.equal(c.a.mode, "shortcut");
    await device({wait:2,keys:[5]});
    await device({wait:25,keys:[5]});
    assert.deepEqual(c.events.at(-1), {type:"button", button:5});
    c.a.locate();
    const blink = await device({frame:c.frames.shift()});
    assert.equal(blink.led, true);
    assert.equal(c.events.at(-1).type, "located");

    allowed = true;
    c.step(400);
    await flush();
    assert.equal(c.a.permission, true);
    assert.equal(c.a.setMode("game"), true);
    await flush();
    const began = c.a.begin();
    await flush();
    assert.equal(await began, true);
    assert.equal(c.a.locate(), false);
    assert.equal(c.a.setMode("shortcut"), false);
    c.a.arm({ticket:1, id:1, window:0});
    await flush();
    assert.equal(c.events.at(-1).type, "target");
    await device({wait:55, keys:[4]});
    await device({wait:25, keys:[4]});
    assert.deepEqual(c.events.at(-1), {type:"hit", id:1, ticket:1, ms:55});
    c.a.arm({ticket:2, id:1, window:4500});
    await flush();
    assert.equal(c.events.at(-1).type, "target");
    c.a.off();
    await flush();
    const ended = c.a.finish();
    await flush();
    assert.equal(await ended, true);
    assert.equal(c.a.round, false);
    const previous = c.a.roundSequence;
    const again = c.a.begin();
    await flush();
    assert.equal(await again, true);
    assert.notEqual(c.a.roundSequence, previous);
    c.a.arm({ticket:1, id:1, window:4500});
    await flush();
    c.emit("HIT2", `${previous} 1 4 12`, c.a.identity);
    assert.ok(c.a.armTarget, "prior room's cue reply was ignored");
    const leftAgain = c.a.finish();
    await flush();
    assert.equal(await leftAgain, true);
    assert.equal(c.a.locate(), true);
    await flush();
    const expired = await device({wait:2200});
    assert.equal(expired.led, false);
    assert.equal(expired.mode, "locked");
  } finally {
    child.stdin.end();
    cli.close();
    assert.equal(await closed, 0, errors);
  }
});

test("physical DIP denial during a granted room releases the port and ignores following hits", async () => {
  const c = setup();
  c.emit("READY2", "5 locked");
  c.emit("PONG2", "1 game 1");
  const acquired = c.a.begin();
  c.emit("ROUND2", "2");
  assert.equal(await acquired, true);
  c.a.arm({ticket:6,id:1,window:7000});
  c.emit("TARGET2", "2 6 7000");
  c.emit("ABORTED2", "game_disabled");
  c.emit("HIT2", "2 6 1 81");
  assert.deepEqual(c.statuses, ["ready", "dip-abort"]);
  assert.equal(c.events.filter(x => x.type === "hit").length, 0);
  assert.equal(c.a.armTarget, null);
});

test("serial connection preserves the browser timer receiver when it opens and closes", async () => {
  const oldInterval = globalThis.setInterval;
  const oldClear = globalThis.clearInterval;
  let set = 0, cleared = 0, portClosed = 0;
  globalThis.setInterval = function (callback, ms) {
    assert.equal(this, globalThis, "the browser timer must be called on its host");
    assert.equal(typeof callback, "function");
    assert.equal(ms, 400);
    set++;
    return 83;
  };
  globalThis.clearInterval = function (id) {
    assert.equal(this, globalThis, "the browser timer must be cleared on its host");
    assert.equal(id, 83);
    cleared++;
  };
  let endRead;
  const port = {
    async open() {},
    addEventListener() {}, removeEventListener() {},
    readable: {getReader: () => ({
      read: () => new Promise(resolve => { endRead = resolve; }),
      async cancel() { endRead({done:true}); },
      releaseLock() {},
    })},
    writable: {getWriter: () => ({async write() {}, async abort() {}, releaseLock() {}})},
    async close() { portClosed++; },
  };
  try {
    const a = new ArrayStations(port, () => {}, () => {}, {epoch});
    await a.open();
    await a.close();
    assert.deepEqual([set, cleared, portClosed], [1, 1, 1]);
  } finally {
    globalThis.setInterval = oldInterval;
    globalThis.clearInterval = oldClear;
  }
});
