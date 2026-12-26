const assert = require("node:assert/strict");
const {test} = require("node:test");

const {openCameraStream} = require("../static/js/camera_capture.js");

test("permission denial does not retry camera access", async () => {
  const calls = [];
  const denied = Object.assign(new Error("permission denied"), {name: "NotAllowedError"});

  await assert.rejects(openCameraStream({
    async getUserMedia(constraints) {
      calls.push(constraints);
      throw denied;
    },
  }), {name: "NotAllowedError"});

  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0], {video: {facingMode: {exact: "environment"}}, audio: false});
});

test("unsupported rear-camera constraints retry with the default camera", async () => {
  const calls = [];
  const stream = {getTracks: () => []};

  const result = await openCameraStream({
    async getUserMedia(constraints) {
      calls.push(constraints);
      if (calls.length === 1) {
        throw Object.assign(new Error("rear camera unavailable"), {name: "OverconstrainedError"});
      }
      return stream;
    },
  });

  assert.equal(result, stream);
  assert.deepEqual(calls, [
    {video: {facingMode: {exact: "environment"}}, audio: false},
    {video: true, audio: false},
  ]);
});

test("cancellation during the first camera request prevents fallback access", async () => {
  for (const name of ["OverconstrainedError", "TypeError"]) {
    let rejectFirst;
    let calls = 0;
    let current = true;
    const pending = openCameraStream({
      getUserMedia() {
        calls++;
        if (calls === 1) return new Promise((_, reject) => { rejectFirst = reject; });
        return Promise.resolve({getTracks: () => []});
      },
    }, () => current);
    current = false;
    rejectFirst(Object.assign(new Error("unsupported constraint"), {name}));
    assert.equal(await pending, null);
    assert.equal(calls, 1, "an ended operation must not request another camera");
  }
});

test("a stream returned after cancellation has every track stopped", async () => {
  let completeRequest;
  let current = true;
  let stopped = 0;
  const pending = openCameraStream({
    getUserMedia: () => new Promise(resolve => { completeRequest = resolve; }),
  }, () => current);

  current = false;
  completeRequest({getTracks: () => [{stop: () => { stopped += 1; }}]});

  assert.equal(await pending, null);
  assert.equal(stopped, 1);
});

test("missing camera API fails explicitly", async () => {
  await assert.rejects(openCameraStream(null), {name: "NotSupportedError"});
});

const {captureJpegFrame} = require("../static/js/camera_capture.js");

function fixtureCanvas(blob, trace) {
  return {width: 0, height: 0, getContext: () => ({drawImage: (...args) => trace.push(args)}),
    toBlob(callback, type, quality) { trace.push([type, quality]); callback(blob); }};
}

test("explicit still frame creates a bounded JPEG without changing the source", async () => {
  const trace = [], video = {videoWidth: 1920, videoHeight: 1080, readyState: 2};
  const jpeg = new Blob([new Uint8Array([255, 216, 255, 217])], {type: "image/jpeg"});
  const canvas = fixtureCanvas(jpeg, trace);
  assert.equal(await captureJpegFrame(video, {maxPixels: 24000000, maxBytes: 1000, createCanvas: () => canvas}), jpeg);
  assert.deepEqual(trace[0], [video, 0, 0, 1920, 1080]);
  assert.equal(trace[1][0], "image/jpeg");
  assert.equal(canvas.width, 1);
  assert.equal(canvas.height, 1);
  assert.equal(video.videoWidth, 1920);
});

test("invalid and oversized dimensions fail before canvas allocation", async () => {
  const make = () => { throw new Error("must not allocate"); };
  for (const video of [{videoWidth: 0, videoHeight: 1, readyState: 2}, {videoWidth: 1920, videoHeight: 1080, readyState: 1}])
    await assert.rejects(() => captureJpegFrame(video, {maxPixels: 24000000, maxBytes: 1000, createCanvas: make}), {name: "InvalidStateError"});
  await assert.rejects(() => captureJpegFrame({videoWidth: 8000, videoHeight: 6000, readyState: 2}, {maxPixels: 24000000, maxBytes: 1000, createCanvas: make}), {name: "QuotaExceededError"});
});

test("oversize encoded image is rejected and pending capture cancellation discards it", async () => {
  const video = {videoWidth: 10, videoHeight: 10, readyState: 2};
  const jpeg = new Blob([new Uint8Array(20)], {type: "image/jpeg"});
  const canvas = fixtureCanvas(jpeg, []);
  await assert.rejects(() => captureJpegFrame(video, {maxPixels: 1000, maxBytes: 10, createCanvas: () => canvas}), {name: "QuotaExceededError"});
  assert.equal(canvas.width, 1);
  let done, current = true;
  const delayed = fixtureCanvas(jpeg, []);
  delayed.toBlob = callback => { done = callback; };
  const pending = captureJpegFrame(video, {maxPixels: 1000, maxBytes: 100, createCanvas: () => delayed, isCurrent: () => current});
  current = false;
  done(jpeg);
  assert.equal(await pending, null);
  assert.equal(delayed.width, 1);
});

test("no allocation after cancel and non-JPEG browser encoding fails honestly", async () => {
  const video = {videoWidth: 10, videoHeight: 10, readyState: 2};
  const limits = {maxPixels: 1000, maxBytes: 100};
  assert.equal(await captureJpegFrame(video, {...limits, isCurrent: () => false, createCanvas: () => { throw new Error("must not allocate"); }}), null);
  const wrong = fixtureCanvas(new Blob(["x"], {type: "image/png"}), []);
  await assert.rejects(() => captureJpegFrame(video, {...limits, createCanvas: () => wrong}), {name: "EncodingError"});
  assert.equal(wrong.width, 1);
});
