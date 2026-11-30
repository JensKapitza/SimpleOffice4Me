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
      if (this.pending && time > this.pending.expires) this.complete("not-confirmed");
      const keep = this.command("KEEP2");
      if (keep === null) void this.close("lost");
      else this.keeps = [...this.keeps, keep].slice(-6);
    }

    request(verb, ...args) {
      if (this.pending) return false;
      const seq = this.command(verb, ...args);
      if (seq === null || this.closed) return false;
      this.pending = { seq, verb, mode: args[0], expires: this.now() + 1100 };
      this.event({type: "pending"});
      return true;
    }

    setMode(mode) {
      return ["shortcut", "game"].includes(mode) && this.request("MODE2", mode);
    }

    locate() { return this.request("LOCATE2", this.identity); }

    complete(result) {
      this.pending = null;
      this.event({type: result});
    }

    updateMode(mode) {
      this.mode = mode;
      this.event({type: "mode"});
    }

    onLine(line) {
      if (this.closed) return;
      const fields = line.split(" ");
      const [verb, epoch, identity, a, b, c] = fields;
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
      } else if (verb === "DENIED2" && fields.length === 5 && this.pending &&
          bounded(a) === this.pending.seq &&
          b === (this.pending.verb === "MODE2" ? "mode" : "locate")) {
        this.complete("denied");
      } else if (verb === "LOCATE2" && fields.length === 4 && this.pending?.verb === "LOCATE2" &&
          bounded(a) === this.pending.seq) {
        this.complete("located");
      } else if (verb === "BUTTON2" && fields.length === 5 && this.mode === "shortcut") {
        const seq = bounded(a);
        const button = bounded(b, this.count);
        if (seq !== null && seq > this.seq && button !== null) {
          this.seq = seq;
          // Setup UI only; the serial event does not run a workflow action.
          this.event({type: "button", button});
        }
      }
    }

    async close(reason) {
      this.pending = null;
      return super.close(reason);
    }
  }

  const api = {ArrayStations};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.KidsReactionArrayUsb = api;
}(globalThis));
