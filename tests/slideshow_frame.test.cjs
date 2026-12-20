const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../static/js/slideshow.js"), "utf8");
const css = fs.readFileSync(path.join(__dirname, "../static/css/slideshow.css"), "utf8");
const hook = source.replace(
  '  if (document.readyState === "loading") {',
  '  globalThis.testFrame = {addFrameControl};\n  if (document.readyState === "loading") {',
);

function frameControl(language, supported) {
  function node() {
    return {
      children: [], events: {}, dataset: {}, attributes: {},
      setAttribute(name, value) { this.attributes[name] = value; },
      append(child) { this.children.push(child); },
      addEventListener(event, callback) { this.events[event] = callback; },
      get value() { return this.selected ?? this.children[0]?.value; },
      set value(value) { this.selected = value; },
    };
  }
  const context = {
    document: {
      documentElement: {lang: language},
      readyState: "loading",
      addEventListener() {},
      createTextNode: value => value,
      createElement: node,
    },
    window: {CSS: {supports: () => supported}},
  };
  vm.runInNewContext(hook, context);
  const carousel = {dataset: {}};
  const anchor = {after(field) { this.field = field; }};
  context.testFrame.addFrameControl(carousel, anchor);
  return {carousel, field: anchor.field};
}

test("Auto is the default, with a named native control and fixed choices in German and English", () => {
  for (const [language, label] of [["de", "Bildformat"], ["en", "Image frame"]]) {
    const {carousel, field} = frameControl(language, true);
    assert.equal(field.children[0].textContent, label);
    const select = field.children[1];
    assert.equal(select.dataset.noHelp, "true");
    assert.equal(select.attributes["aria-labelledby"], field.children[0].id);
    assert.deepEqual(select.children.map(option => option.value), ["auto", "original", "wide", "classic", "portrait"]);
    assert.equal(carousel.dataset.slideFrame, "auto");
    for (const [choice, expected] of [["wide", "wide"], ["portrait", "portrait"], ["original", "original"],
                                     ["arbitrary", "auto"], ["auto", "auto"]]) {
      select.value = choice;
      select.events.change();
      assert.equal(carousel.dataset.slideFrame, expected);
    }
  }
});

test("older rendering engines retain the current viewer and do not get broken geometry controls", () => {
  const {carousel, field} = frameControl("de", false);
  assert.equal(field, undefined);
  assert.deepEqual(carousel.dataset, {});
});

test("fixed ratios fit inside the available space and keep contain", () => {
  assert.match(css, /width: min\(100cqw, calc\(100cqh \* var\(--slide-ratio\)\)\)/);
  assert.match(css, /\.slideshow-image\s*\{[^}]*object-fit: contain/);
  const ratio = .5625, width = 360, height = 580;
  const frameWidth = Math.min(width, height * ratio);
  assert.ok(frameWidth < width);
  assert.equal(frameWidth / ratio, height);
  assert.match(source, /"INPUT", "SELECT", "OPTION"/);
});
