"""Deterministic PCM injection for Quick Share media in isolated browser fixtures."""
from __future__ import annotations


def install_media_fixture(page):
    return bytes(page.evaluate("""async () => {
      const Context = window.AudioContext || window.webkitAudioContext;
      const makeProcessor = Context.prototype.createScriptProcessor;
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 2;
      const paint = canvas.getContext('2d');
      paint.fillStyle = '#d20';
      paint.fillRect(0, 0, 2, 2);
      const bytes = Uint8Array.from(atob(canvas.toDataURL('image/png').split(',')[1]), c => c.charCodeAt(0));
      const frames = await window.AcousticMediaCodec.frames(bytes);
      if (frames.length < 2) throw Error('fixture must contain multiple frames');
      const fixture = {session: null, async pump(part) {
        const session = this.session;
        if (!session?.callback) throw Error('receiver is not ready');
        const codec = window.AcousticMediaCodec;
        const p = codec.profile(session.context.sampleRate, 'audible');
        const selected = part === 'first' ? frames.slice(0, 1)
          : part === 'remaining' ? frames.slice(1) : frames;
        const pcm = new Float32Array(2048 + selected.length * p.packetSamples + 4096);
        selected.forEach((frame, i) => pcm.set(codec.wave(frame, p), 2048 + i * p.packetSamples));
        for (let i = 0; i < pcm.length && session.callback; i += 2048) {
          const chunk = pcm.subarray(i, i + 2048);
          session.callback({inputBuffer: {getChannelData: () => chunk}});
        }
        await Promise.resolve();
      }};
      window.__simpleofficeMediaFixture = fixture;
      // Use real Web Audio nodes and the real stream lifecycle. Pull-based audio
      // scheduling is replaced with exact chunks so headless CI jitter cannot
      // drop samples across two independent Web Audio clocks.
      Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
        configurable: true, value: async () => {
          const context = new Context();
          const source = context.createMediaStreamDestination();
          const session = {context: null, callback: null, stream: source.stream};
          fixture.session = session;
          source.stream.getTracks()[0].addEventListener('ended', () => context.close().catch(() => {}));
          session.closeSource = () => context.close().catch(() => {});
          return source.stream;
        }
      });
      Context.prototype.createScriptProcessor = function (...args) {
        const node = makeProcessor.apply(this, args);
        const session = fixture.session;
        session.context = this;
        Object.defineProperty(node, 'onaudioprocess', {
          configurable: true, get: () => session.callback, set: (callback) => {
            session.callback = callback;
            if (callback === null) session.closeSource();
          }
        });
        return node;
      };
      return Array.from(bytes);
    }"""))


def pump_media_pcm(page, part="all"):
    page.wait_for_function("() => typeof window.__simpleofficeMediaFixture?.session?.callback === 'function'")
    page.evaluate("part => window.__simpleofficeMediaFixture.pump(part)", part)
