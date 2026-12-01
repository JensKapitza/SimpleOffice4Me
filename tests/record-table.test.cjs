"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const script = fs.readFileSync("static/js/record-table.js", "utf8");

function realm(scope, localStorage, rows = [{open: false}, {open: false}]) {
    const preference = {value: "simple"};
    const status = {textContent: ""};
    const form = {
        hidden: true, dataset: {saved: "saved", unsaved: "not stored"},
        elements: {namedItem: () => preference}, querySelector: () => status,
        addEventListener: (name, fn) => { form.submit = fn; },
    };
    const table = {dataset: {recordView: scope}, querySelector: () => form,
        querySelectorAll: () => rows};
    const context = {localStorage, document: {querySelectorAll: () => [table]}};
    vm.runInNewContext(script, context);
    return {preference, status, rows, bindRecordDetail: context.bindRecordDetail,
        save(value) {
            this.preference.value = value;
            let prevented = false;
            form.submit({preventDefault() { prevented = true; }});
            assert.equal(prevented, true);
        },
    };
}

test("explicit choice survives reopen; individual row does not affect default", () => {
    const store = new Map();
    const storage = {getItem: (key) => store.get(key), setItem: (key, value) => store.set(key, value)};
    const view = realm("objects.fixture", storage);
    view.rows[0].open = true;
    assert.equal(store.size, 0);
    assert.ok(realm("objects.fixture", storage).rows.every(row => !row.open));
    view.save("detail");
    assert.equal(view.status.textContent, "saved");
    assert.ok(realm("objects.fixture", storage).rows.every(row => row.open));
    assert.ok(realm("software.fixture", storage).rows.every(row => !row.open));
    assert.ok(realm("objects.other", storage).rows.every(row => !row.open));
    view.save("simple");
    assert.ok(realm("objects.fixture", storage).rows.every(row => !row.open));
});

test("privacy-mode storage failure does not prevent using either mode", () => {
    const blocked = () => {throw new Error("storage blocked");};
    const view = realm("objects.fixture", {getItem: blocked, setItem: blocked});
    assert.ok(view.rows.every(row => !row.open));
    view.save("detail");
    assert.ok(view.rows.every(row => row.open));
    assert.equal(view.status.textContent, "not stored");
    view.save("simple");
    assert.ok(view.rows.every(row => !row.open));
});

test("preset opens remote detail shells without fetch; click or manual reopen loads one row", () => {
    const store = new Map();
    const storage = {getItem: (key) => store.get(key), setItem: (key, value) => store.set(key, value)};
    function remoteRow() {
        return {open: false, dataset: {recordLazy: ""}, addEventListener(name, fn) { this[name] = fn; }};
    }
    const first = realm("invoices.fixture", storage, [remoteRow(), remoteRow()]);
    first.save("detail");
    const rows = [remoteRow(), remoteRow()];
    const second = realm("invoices.fixture", storage, rows);
    const buttons = [];
    const loaded = [];
    for (const [index, row] of rows.entries()) {
        const button = {hidden: true, addEventListener(name, fn) { this[name] = fn; }};
        buttons.push(button);
        second.bindRecordDetail(row, button, () => loaded.push(index));
        assert.equal(row.open, true);
        assert.equal(button.hidden, false);
        row.toggle();
    }
    assert.deepEqual(loaded, []);
    buttons[0].click();
    assert.deepEqual(loaded, [0]);
    rows[1].open = false;
    rows[1].toggle();
    rows[1].open = true;
    rows[1].toggle();
    assert.deepEqual(loaded, [0, 1]);
    assert.ok(realm("books.fixture", storage, [remoteRow()]).rows.every(row => !row.open));
    assert.ok(realm("staff-time.fixture", storage, [remoteRow()]).rows.every(row => !row.open));
    assert.ok(realm("invoices.other", storage, [remoteRow()]).rows.every(row => !row.open));
    second.save("simple");
    // A rapid reopen can precede the coalesced close event in a browser.
    rows[0].open = true;
    rows[0].toggle();
    assert.deepEqual(loaded, [0, 1, 0]);
    assert.ok(realm("invoices.fixture", storage, [remoteRow()]).rows.every(row => !row.open));
});
