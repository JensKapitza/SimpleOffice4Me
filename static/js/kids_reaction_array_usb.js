(function (root) {
  "use strict";
  const core = typeof module === "object" && module.exports ? require("./kids_reaction_usb.js") : root.KidsReactionUsb;
  if (!core) return;
  const ID = /^[a-f0-9]{16}$/;
  const U32 = 0xffffffff;
  const MODES = ["locked", "shortcut", "game"];
  const bounded = (value, maximum = U32) => /^[1-9][0-9]{0,9}$/.test(value ?? "") &&
    Number(value) <= maximum ? Number(value) : null;

  class ArrayStations extends core.UsbStations {
    constructor(port, event, status, clocks = {}) {
      super(port, event, status, clocks);
      this.control = this.ack = this.seq = 0;
      this.keeps = [];
      this.identity = null;
      this.mode = "locked";
      this.permission = null;
      this.pending = null;
      this.round = false;
    }

    command(verb, ...args) {
      if (!this.ready || this.closed || this.control >= U32) return null;
      const seq = ++this.control;
      this.send([verb, this.epoch, seq, ...args].join(" "));
      return seq;
    }

    tick() {
      if (this.closed) return;
      const time = this.now();
      if (!this.ready) {
        if (time - this.started > 5500) void this.close("unrecognized");
        else this.send(`HELLO2 ${this.epoch}`);
        return;
      }
      if (time - this.lastAck > 1800) {
        void this.close("lost");
        return;
      }
      if (this.armTarget && time > this.armTarget.deadline) { void this.close("lost"); return; }
      if (this.pending && time > this.pending.expires) this.complete("not-confirmed");
      const keep = this.command("KEEP2");
      if (keep === null) void this.close("lost");
      else this.keeps = [...this.keeps, keep].slice(-6);
    }

    request(verb, args = [], result = null) {
      if (this.pending) return false;
      const seq = this.command(verb, ...args);
      if (seq === null || this.closed) return false;
      this.pending = { seq, verb, mode: args[0], result, expires: this.now() + 1100 };
      this.event({type: "pending"});
      return true;
    }

    setMode(mode) {
      return ["shortcut", "game"].includes(mode) && !this.round && this.request("MODE2", [mode]);
    }

    locate() { return !this.round && this.request("LOCATE2", [this.identity]); }

    begin() {
      if (this.round || this.mode !== "game" || this.permission !== true) return Promise.resolve(false);
      return new Promise(resolve => { if (!this.request("ROUND2", [], resolve)) resolve(false); });
    }

    finish() {
      if (!this.round) return Promise.resolve(false);
      this.off();
      return new Promise(resolve => { if (!this.request("END2", [], resolve)) resolve(false); });
    }

    arm({ticket, id, window}) {
      if (!this.round || this.armTarget || id !== 1 || !Number.isSafeInteger(ticket) ||
          ticket <= this.lastTicket || ticket > U32 ||
          (window !== 0 && (!Number.isInteger(window) || window < 4000 || window > 8000))) {
        void this.close("lost");
        return;
      }
      this.lastTicket = ticket;
      this.armTarget = {ticket, id, window, ack: false, deadline: this.now() + 1400};
      if (this.command("ARM2", ticket, window) === null) void this.close("lost");
    }

    off() {
      const ticket = this.armTarget?.ticket;
      this.armTarget = null;
      if (this.round && ticket) this.command("CANCEL2", ticket);
    }

    complete(result) {
      const done = this.pending?.result;
      this.pending = null;
      done?.(result === "round-confirmed" || result === "round-finished");
      this.event({type: result});
    }

    updateMode(mode) {
      this.mode = mode;
      this.event({type: "mode"});
    }

    onLine(line) {
      if (this.closed) return;
      const fields = line.split(" ");
      const [verb, epoch, identity, a, b, c, d] = fields;
      if (epoch !== this.epoch || !ID.test(identity ?? "")) return;
      if (verb === "READY2" && fields.length === 5 && !this.ready && b === "locked") {
        const count = bounded(a, 7);
        if (count === null || count < 2) return;
        this.identity = identity;
        this.count = count;
        this.ready = true;
        this.lastAck = this.now();
        this.status("ready");
        this.tick();
        return;
      }
      if (!this.ready || identity !== this.identity) return;
      if (verb === "PONG2" && fields.length === 6 && MODES.includes(b) && ["0", "1"].includes(c)) {
        const seq = bounded(a);
        if (seq !== null && this.ack < seq && this.keeps.includes(seq)) {
          this.ack = seq;
          this.keeps = this.keeps.filter(previous => previous > seq);
          this.lastAck = this.now();
          const permission = c === "1";
          if (this.mode !== b || this.permission !== permission) {
            this.permission = permission;
            this.updateMode(b);
          }
        }
      } else if (verb === "MODE2" && MODES.includes(a)) {
        if (fields.length === 4) this.updateMode(a);
        if (fields.length === 5 && this.pending?.verb === "MODE2" &&
            bounded(b) === this.pending.seq && this.pending.mode === a) {
          this.updateMode(a);
          this.complete("mode-confirmed");
        }
      } else if (verb === "ROUND2" && fields.length === 4 && this.pending?.verb === "ROUND2" &&
          bounded(a) === this.pending.seq) {
        this.round = true;
        this.roundSequence = this.pending.seq;
        this.lastTicket = 0;
        this.complete("round-confirmed");
      } else if (verb === "ENDED2" && fields.length === 5 && this.pending?.verb === "END2" &&
          MODES.includes(a) && bounded(b) === this.pending.seq) {
        this.round = false;
        this.updateMode(a);
        this.complete("round-finished");
      } else if (verb === "ABORTED2" && fields.length === 4 && a === "game_disabled" && this.round) {
        void this.close("dip-abort");
      } else if (verb === "PENDING2" && fields.length === 4 && a === "shortcut" && this.round) {
        this.event({type: "mode-deferred"});
      } else if (this.round && this.armTarget && bounded(a) === this.roundSequence &&
          ["TARGET2", "HIT2", "MISS2"].includes(verb)) {
        this.roundFrame(verb, fields.length, b, c, d);
      } else if (verb === "DENIED2" && fields.length === 5 && this.pending &&
          bounded(a) === this.pending.seq &&
          b === {MODE2: "mode", LOCATE2: "locate", ROUND2: "round"}[this.pending.verb]) {
        this.complete("denied");
      } else if (verb === "LOCATE2" && fields.length === 4 && this.pending?.verb === "LOCATE2" &&
          bounded(a) === this.pending.seq) {
        this.complete("located");
      } else if (verb === "BUTTON2" && fields.length === 5 && this.mode === "shortcut" && !this.round) {
        const seq = bounded(a);
        const button = bounded(b, this.count);
        if (seq !== null && seq > this.seq && button !== null) {
          this.seq = seq;
          // Setup UI only; the serial event does not run a workflow action.
          this.event({type: "button", button});
        }
      }
    }

    roundFrame(verb, length, a, b, c) {
      const target = this.armTarget;
      if (bounded(a) !== target.ticket) return;
      if (verb === "TARGET2" && length === 6 && !target.ack && b === String(target.window)) {
        target.ack = true;
        target.deadline = this.now() + (target.window || 120000) + 1400;
        this.event({type: "target", id: 1, ticket: target.ticket, window: target.window});
      } else if (target.ack && verb === "MISS2" && length === 5) {
        this.armTarget = null;
        this.event({type: "miss", id: 1, ticket: target.ticket});
      } else if (target.ack && verb === "HIT2" && length === 7 && bounded(b, this.count) !== null &&
          /^(0|[1-9][0-9]{0,5})$/.test(c ?? "") && Number(c) < (target.window || 120000)) {
        this.armTarget = null;
        this.event({type: "hit", id: 1, ticket: target.ticket, ms: Number(c)});
      }
    }

    async close(reason) {
      const done = this.pending?.result;
      this.pending = null;
      this.round = false;
      done?.(false);
      return super.close(reason);
    }
  }

  const api = {ArrayStations};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.KidsReactionArrayUsb = api;
}(globalThis));
