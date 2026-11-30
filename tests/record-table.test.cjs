"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const script = fs.readFileSync("static/js/record-table.js", "utf8");

function realm(scope, localStorage) {
    const preference = {value: "simple"};
    const status = {textContent: ""};
    const rows = [{open: false}, {open: false}];
    const form = {
        hidden: true, dataset: {saved: "saved", unsaved: "not stored"},
        elements: {namedItem: () => preference}, querySelector: () => status,
        addEventListener: (name, fn) => { form.submit = fn; },
    };
    const table = {dataset: {recordView: scope}, querySelector: () => form,
        querySelectorAll: () => rows};
    vm.runInNewContext(script, {localStorage, document: {querySelectorAll: () => [table]}});
    return {preference, status, rows,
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
