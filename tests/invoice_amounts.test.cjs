const {test} = require('node:test');
const assert = require('node:assert/strict');
const {line, format, render} = require('../static/js/invoice_amounts.js');

test('decimal input and rounding follow stored quantity, price, VAT and line discount', () => {
  const cases = [
    [['0,25', '40', '19', ''], 1000n, 190n],
    [['1', '1.005', '19', ''], 101n, 19n],
    [['0.3335', '10', '19.005', ''], 334n, 63n],
    [['1', '0.05', '19', '50'], 3n, 1n],
    [['1', '-0.05', '19', '50'], -3n, -1n],
    [['1e-1', '1e1', '0', '100'], 0n, 0n],
    [['1', '0.03', '19', ''], 3n, 1n],
  ];
  for (const [args, net, tax] of cases) assert.deepEqual(line(...args), {net, tax});
});
test('invalid inputs do not display a plausible but false total', () => {
  for (const args of [['0','1','19',''], ['1','bad','19',''], ['1','1','-1',''],
    ['1','1','19','101'], ['1','1','19','-1'], ['1','1e99999','19',''], ['1','NaN','19','']]) {
    assert.equal(line(...args), null);
  }
});
test('format preserves cents and sign, including currencies without ISO minor units', () => {
  assert.match(format(-1n, 'EUR'), /^-0,01/);
  assert.match(format(123456789012345678901n, 'JPY'), /1\.234\.567\.890\.123\.456\.789,01/);
});
test('render sums individually rounded taxes and is reusable for added/restored rows', () => {
  const elements = Object.fromEntries(['empty-lines','sum-net','sum-tax','sum-gross'].map(id => [id, {}]));
  const doc = {getElementById: id => elements[id]};
  const makeRow = price => {
    const cells = {'.line-qty': {value:'1'}, '.line-net': {value:price}, '.line-vat': {value:'19'}, '.line-total': {}};
    return {querySelector: selector => cells[selector]};
  };
  const rows = [makeRow('0.03'), makeRow('0.03')];
  const body = {children: rows, querySelectorAll: () => rows};
  render(body, doc, {value:'EUR'});
  assert.match(elements['sum-net'].textContent, /^0,06/);
  assert.match(elements['sum-tax'].textContent, /^0,02/);
  assert.match(elements['sum-gross'].textContent, /^0,08/);
  rows.push(makeRow('bad'));
  render(body, doc, {value:'EUR'});
  assert.equal(elements['sum-gross'].textContent, '—');
  rows.pop(); rows.pop();
  render(body, doc, {value:'EUR'});
  assert.match(elements['sum-gross'].textContent, /^0,04/);
});

test('quantity must remain positive at storage precision', () => {
  for (const qty of ['0.0004', '0,00049', '1e-10']) assert.equal(line(qty, '1000', '19', '0'), null);
  assert.deepEqual(line('0.0005', '1000', '19', '0'), {net: 100n, tax: 19n});
});
