const {test} = require('node:test');
const assert = require('node:assert/strict');
const {line, render} = require('../static/js/invoice_amounts.js');

test('required line amounts must not be inferred as zero from empty fields', () => {
  for (const column of [0, 1, 2]) {
    for (const blank of ['', ' \t', null, undefined]) {
      const args = ['1', '40', '19', ''];
      args[column] = blank;
      assert.equal(line(...args), null, `column ${column}: ${String(blank)}`);
    }
  }
  for (const zero of ['0', '0,00', 0]) {
    assert.deepEqual(line('1', zero, zero, ''), {net: 0n, tax: 0n});
  }
  assert.deepEqual(line('1', '40', '0', ''), {net: 4000n, tax: 0n});
});

test('clearing a required price or VAT hides the line and invoice totals until corrected', () => {
  const elements = Object.fromEntries(['empty-lines', 'sum-net', 'sum-tax', 'sum-gross'].map(id => [id, {}]));
  const cells = {'.line-qty': {value: '1'}, '.line-net': {value: '40'}, '.line-vat': {value: '19'}, '.line-total': {}};
  const rows = [{querySelector: selector => cells[selector]}];
  const show = () => render({children: rows, querySelectorAll: () => rows}, {getElementById: id => elements[id]}, {value: 'EUR'});
  for (const field of ['.line-net', '.line-vat']) {
    const original = cells[field].value;
    cells[field].value = '';
    show();
    for (const id of ['sum-net', 'sum-tax', 'sum-gross']) assert.equal(elements[id].textContent, '\u2014');
    assert.equal(cells['.line-total'].textContent, '\u2014');
    cells[field].value = original;
    show();
    assert.match(elements['sum-gross'].textContent, /^47,60/);
  }
});
