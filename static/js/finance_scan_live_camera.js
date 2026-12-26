(() => {
  "use strict";
  // The caller owns the file/preview form; this controller owns only the live
  // stream and explicit capture lifecycle. No submit or persistence here.
  function createLiveStillCapture({camera, mediaDevices, video, maxPixels, maxBytes, onState, onPhoto}) {
    let generation = 0;
    let stream = null;
    let state = "idle";
    const notify = (next, detail = null) => { state = next; onState(next, detail); };
    const stop = value => value?.getTracks().forEach(track => track.stop());
    const detach = () => {
      stop(stream);
      stream = null;
      video.srcObject = null;
    };
    const cancel = () => {
      generation += 1;
      detach();
      notify("idle");
    };
    async function open() {
      if (state !== "idle" && state !== "error") return;
      const current = ++generation;
      const isCurrent = () => current === generation;
      notify("opening");
      try {
        const requested = await camera.openCameraStream(mediaDevices, isCurrent);
        if (!requested) return;
        if (!isCurrent()) { stop(requested); return; }
        stream = requested;
        video.srcObject = requested;
        await video.play();
        if (isCurrent()) notify("ready");
      } catch (error) {
        if (!isCurrent()) return;
        detach();
        notify("error", error?.name || "CameraError");
      }
    }
    async function take() {
      if (state !== "ready" || !stream) return;
      const current = generation;
      const isCurrent = () => current === generation;
      notify("capturing");
      try {
        const blob = await camera.captureJpegFrame(video, {maxPixels, maxBytes, isCurrent});
        if (!isCurrent()) return;
        if (!blob) { cancel(); return; }
        detach();
        onPhoto(blob);
        if (isCurrent()) {
          generation += 1;
          notify("idle");
        }
      } catch (error) {
        if (!isCurrent()) return;
        detach();
        notify("error", error?.name || "CameraError");
      }
    }
    return Object.freeze({open, take, cancel});
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {createLiveStillCapture};
  if (typeof window !== "undefined") window.SimpleOfficeFinanceLiveCamera = {createLiveStillCapture};
})();
