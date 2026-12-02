"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const script = fs.readFileSync("static/js/record-table.js", "utf8");

function realm(scope, localStorage, rows = [{open: false}, {open: false}]) {
    const preference = {value: "simple"};
    const status = {textContent: ""};
    const temporary = {addEventListener: (name, fn) => { temporary[name] = fn; }};
    const form = {
        hidden: true, dataset: {saved: "saved", unsaved: "not stored", applied: "temporary"},
        elements: {namedItem: () => preference},
        querySelector: selector => selector === "[data-record-apply]" ? temporary : status,
        addEventListener: (name, fn) => { form.submit = fn; },
    };
    const table = {dataset: {recordView: scope}, querySelector: (selector) => selector === "[data-record-default-form]" ? form : null,
        querySelectorAll: () => rows};
    const context = {localStorage, document: {querySelectorAll: () => [table]}};
    vm.runInNewContext(script, context);
    return {preference, status, rows, bindRecordDetail: context.bindRecordDetail,
        apply(value) {
            preference.value = value;
            temporary.click();
        },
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

test("temporary modes leave the stored default and lazy requests alone", () => {
    const store = new Map();
    const storage = {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value)};
    const row = {open: false, dataset: {recordLazy: ""}, addEventListener(name, callback) { this[name] = callback; }};
    const view = realm("invoices.fixture", storage, [row]);
    let requests = 0;
    view.bindRecordDetail(row, {addEventListener() {}}, () => {requests += 1;});
    view.apply("detail");
    row.toggle();
    assert.equal(requests, 0);
    assert.equal(row.open, true);
    assert.equal(view.status.textContent, "temporary");
    assert.equal(store.size, 0);
    assert.ok(realm("invoices.fixture", storage).rows.every(item => !item.open));
    view.save("detail");
    view.apply("simple");
    assert.equal(row.open, false);
    assert.ok(realm("invoices.fixture", storage).rows.every(item => item.open));
});

test("staff contracts and time analysis remember different defaults", () => {
    const saved = new Map();
    const storage = {getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value)};
    realm("staff-contracts.fixture", storage).save("detail");
    assert.ok(realm("staff-contracts.fixture", storage).rows.every(row => row.open));
    assert.ok(realm("staff-time.fixture", storage).rows.every(row => !row.open));
    assert.ok(realm("staff-contracts.other", storage).rows.every(row => !row.open));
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

test("expanded field preferences are isolated per view and account and can be reset", () => {
    const saved = new Map();
    function make(scope, storage = {getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value)}) {
        const old = ['location', 'identifier', 'description'];
        const name = [...old, 'custom-property', ...(scope.startsWith('objects.') ? ['copies'] : [])];
        const inputs = name.map(value => ({value, checked: true, defaultChecked: true,
            dataset: old.includes(value) ? {} : {recordNewField: ""}}));
        const fields = name.map(recordField => ({hidden: false, dataset: {recordField}}));
        const group = {hidden: false, querySelectorAll: () => fields.slice(1, 3)};
        const status = {textContent: ""};
        const reset = {addEventListener: (_, listener) => { reset.click = listener; }};
        const form = {
            dataset: {saved: "stored", unsaved: "not stored"},
            querySelectorAll: () => inputs,
            querySelector: selector => selector === "[role=status]" ? status : reset,
            addEventListener: (_, listener) => { form.submit = listener; },
        };
        const panel = {hidden: true, querySelector: () => form};
        const context = {localStorage: storage, document: {querySelectorAll: () => []}};
        vm.runInNewContext(script, context);
        const table = {
            dataset: {recordView: scope}, querySelector: () => panel,
            querySelectorAll: selector => selector === "[data-record-field]" ? fields : [group],
        };
        context.configureRecordFields(table);
        return {panel, fields, group, status, reset,
            later(fields) {
                context.applyRecordFields(table, {
                    querySelectorAll: selector => selector === "[data-record-field]" ? fields : [],
                });
            },
            set(values) {
                for (const input of inputs) input.checked = values.includes(input.value);
                form.submit({preventDefault() {}});
            },
            visible: () => fields.filter(field => !field.hidden).map(field => field.dataset.recordField),
        };
    }
    const hardware = make("objects.jens");
    const software = make("software.jens");
    assert.equal(hardware.panel.hidden, false);
    hardware.set(["location"]);
    software.set(["identifier", "description"]);
    assert.equal(hardware.group.hidden, true);
    assert.deepEqual(make("objects.jens").visible(), ["location"]);
    const lateFields = ["location", "identifier"].map(recordField => ({hidden: false, dataset: {recordField}}));
    make("objects.jens").later(lateFields);
    assert.deepEqual(lateFields.map(field => field.hidden), [false, true]);
    make("software.jens").later(lateFields);
    assert.deepEqual(lateFields.map(field => field.hidden), [true, false]);
    assert.deepEqual(make("software.jens").visible(), ["identifier", "description"]);
    assert.deepEqual(make("objects.other").visible(), ["location", "identifier", "description", "custom-property", "copies"]);
    assert.deepEqual(make("objects.bad", {getItem: () => '["unsupported"]'}).visible(),
                     ["location", "identifier", "description", "custom-property", "copies"]);
    saved.set("simpleoffice.record-table.fields.v2.objects.changed", '["removed-option","identifier"]');
    assert.deepEqual(make("objects.changed").visible(), ["identifier"]);
    saved.set("simpleoffice.record-table.fields.v2.objects.invalid", '[null,"identifier"]');
    assert.deepEqual(make("objects.invalid").visible(), ["location", "identifier", "description", "custom-property", "copies"]);
    hardware.set([]);
    assert.deepEqual(make("objects.jens").visible(), []);
    hardware.reset.click();
    assert.deepEqual(make("objects.jens").visible(), ["location", "identifier", "description", "custom-property", "copies"]);
    saved.set("simpleoffice.record-table.fields.v1.objects.migrated", '["identifier"]');
    assert.deepEqual(make("objects.migrated").visible(), ["identifier", "custom-property", "copies"]);
    const migrated = make("objects.migrated");
    migrated.set(["identifier", "custom-property"]);
    assert.deepEqual(make("objects.migrated").visible(), ["identifier", "custom-property"]);
    const blocked = () => { throw new Error("blocked"); };
    const ephemeral = make("software.jens", {getItem: blocked, setItem: blocked});
    ephemeral.set(["identifier"]);
    assert.deepEqual(ephemeral.visible(), ["identifier"]);
    assert.equal(ephemeral.status.textContent, "not stored");
});

test("a hidden copies panel does not fetch when the record is opened", async () => {
    const disclosure = {open: true};
    const request = {hidden: false};
    const controls = {
        "[data-copy-status]": {},
        "[data-copy-list]": {},
        "[data-copy-retry]": {addEventListener() {}},
        "[data-record-load]": request,
    };
    const panel = {
        hidden: true, closest: () => disclosure,
        querySelector: key => controls[key], hasAttribute: () => false,
        dataset: {copiesUrl: "/library/books/test/copies"},
    };
    let load;
    const called = [];
    const origin = "https://example.test";
    vm.runInNewContext(fs.readFileSync("static/js/library-inline-copies.js", "utf8"), {
        document: {querySelectorAll: () => [panel]},
        bindRecordDetail: (_, button, handler) => { assert.equal(button, request); load = handler; },
        window: {location: {origin, href: origin + "/library"}},
        URL, fetch: url => {
            called.push(url.href);
            return {ok: true, json: () => ({ok: true, copies: [], count: 0})};
        },
    });
    controls["[data-copy-list]"].replaceChildren = () => {};
    await load();
    assert.deepEqual(called, []);
    assert.equal(request.hidden, false);
    panel.hidden = false;
    await load();
    await load();
    assert.deepEqual(called, [origin + panel.dataset.copiesUrl]);
});

test("dynamic record fields use labeled definition pairs with literal text", () => {
    const make = tag => ({tag, dataset: {}, children: [], append(...items) {this.children.push(...items);}});
    const ctx = {document: {querySelectorAll: () => [], createElement: make}};
    vm.runInNewContext(script, ctx);
    const list = make("dl");
    ctx.appendRecordField(list, "contract", "Contract", "<5:00 h>");
    const field = list.children[0];
    assert.equal(field.dataset.recordField, "contract");
    assert.deepEqual(field.children.map(node => [node.tag, node.textContent]), [["dt", "Contract"], ["dd", "<5:00 h>"]]);
});
