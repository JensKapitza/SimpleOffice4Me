(() => {
  "use strict";

  const FALLBACK_CONSTRAINT_ERRORS = new Set(["OverconstrainedError", "TypeError"]);

  async function openCameraStream(mediaDevices, isCurrent = () => true) {
    if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
      const error = new Error("Camera capture is not supported.");
      error.name = "NotSupportedError";
      throw error;
    }

    let stream;
    try {
      stream = await mediaDevices.getUserMedia({
        video: {facingMode: {exact: "environment"}},
        audio: false,
      });
    } catch (error) {
      if (!FALLBACK_CONSTRAINT_ERRORS.has(error?.name)) throw error;
      if (!isCurrent()) return null;
      stream = await mediaDevices.getUserMedia({video: true, audio: false});
    }

    if (!isCurrent()) {
      stream.getTracks().forEach(track => track.stop());
      return null;
    }
    return stream;
  }

  function captureError(name, message) {
    return Object.assign(new Error(message), {name});
  }

  // Capture only when the caller requests a still frame. This helper never
  // opens a camera, persists a photo, or starts an upload.
  async function captureJpegFrame(video, {
    maxPixels, maxBytes, createCanvas = () => document.createElement("canvas"),
    isCurrent = () => true,
  } = {}) {
    if (!isCurrent()) return null;
    if (!Number.isSafeInteger(maxPixels) || maxPixels <= 0 ||
        !Number.isSafeInteger(maxBytes) || maxBytes <= 0) {
      throw captureError("TypeError", "Valid capture limits are required.");
    }
    const width = video?.videoWidth, height = video?.videoHeight;
    if (!Number.isInteger(video?.readyState) || video.readyState < 2 || !Number.isSafeInteger(width) || width <= 0 ||
        !Number.isSafeInteger(height) || height <= 0) {
      throw captureError("InvalidStateError", "No camera frame is available.");
    }
    if (width > Math.floor(maxPixels / height)) {
      throw captureError("QuotaExceededError", "Camera frame exceeds the pixel limit.");
    }
    const canvas = createCanvas();
    try {
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext("2d");
      if (!context) throw captureError("NotSupportedError", "Cannot capture a camera frame.");
      context.drawImage(video, 0, 0, width, height);
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.9));
      if (!isCurrent()) return null;
      if (!blob || blob.type !== "image/jpeg" || blob.size <= 0) {
        throw captureError("EncodingError", "Cannot encode a JPEG frame.");
      }
      if (blob.size > maxBytes) {
        throw captureError("QuotaExceededError", "JPEG exceeds the byte limit.");
      }
      return blob;
    } finally {
      canvas.width = canvas.height = 1;
    }
  }

  const cameraCapture = {openCameraStream, captureJpegFrame};
  if (typeof module !== "undefined" && module.exports) module.exports = cameraCapture;
  if (typeof window !== "undefined") window.SimpleOfficeCamera = cameraCapture;
})();
