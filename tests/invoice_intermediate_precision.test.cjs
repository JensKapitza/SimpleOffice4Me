const {test} = require('node:test');
const assert = require('node:assert/strict');
const {line} = require('../static/js/invoice_amounts.js');

test('discount must remain representable after saving in plain decimal notation', () => {
  const tooLong = '0.' + '1'.repeat(40) + 'e-32';
  assert.equal(line('1', '1', '0', tooLong), null);
  const accepted = '0.' + '0'.repeat(61) + '1';
  assert.deepEqual(line('0.5', '0.01', '0', accepted), {net: 0n, tax: 0n});
});

test('exact discount and VAT examples agree with server regression values', () => {
  const cases = [
    [['1','0.05','19','50.0000000000000000000000000001'], 2n, 0n],
    [['1','-0.05','19','50.0000000000000000000000000001'], -2n, 0n],
    [['1e10','1e20','0','99.9999999999999999999999999999'], 100n, 0n],
    [['1','950326806185091239377836.78','76.74','0'], 95032680618509123937783678n, 72928079106643901709855194n],
    [['0.5','0.01','0','1e-32'], 0n, 0n],
  ];
  for (const [args, net, tax] of cases) assert.deepEqual(line(...args), {net, tax});
});
