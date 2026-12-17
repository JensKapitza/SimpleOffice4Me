const {test} = require('node:test');
const assert = require('node:assert/strict');
const {buildGroups, buildLayout} = require('../static/js/finance_scan_groups.js');

test('exports normalized geometric row members, with no sample text', () => {
  const a = [.1, .2, .4, .25];
  const b = [.3, .3, .9, .4];
  assert.deepEqual(buildGroups([[b, a]]), {version: 1, groups: [
    {kind: 'booking_group', bounds: [.1, .2, .9, .4], lines: [a, b]},
  ]});
  assert.deepEqual(buildGroups([]), {version: 1, groups: []});
});

test('rejects duplicate assignments and invalid coordinates or group sizes', () => {
  const a = [.1, .2, .4, .25];
  const b = [.3, .3, .9, .4];
  const c = [.4, .1, .9, .2];
  assert.equal(buildGroups([[a], [b]]), null);
  assert.equal(buildGroups([[a, b], [c, a]]), null);
  assert.equal(buildGroups([[a, [0, NaN, 1, 1]]]), null);
  assert.equal(buildGroups([[a, [-1, 0, 1, 1]]]), null);
  assert.equal(buildGroups([[a, {text: 'not geometry'}]]), null);
});

test('template payload uses only recognized regions and no sample text', () => {
  const regions = [{kind: 'folio', bounds: [.1,.2,.3,.4], originalText: 'private'}];
  assert.deepEqual(buildLayout([], regions), {version:1,groups:[],regions:[{kind:'folio',bounds:[.1,.2,.3,.4]}]});
  assert.equal(buildLayout([], [{kind:'unexpected',bounds:[.1,.2,.3,.4]}]), null);
  assert.equal(buildLayout([], []), null);
});

test('structured statement geometry is optional and contains only validated positions', () => {
  const {buildStatement, buildLayout} = require('../static/js/finance_scan_groups.js');
  const input = {booking_band:'20 80', date:'5 18', amount:'72 95', folio:'70 4 95 14',
                 opening:'50 5 69,5 12', raw:'not exported'};
  const data = buildStatement(input);
  assert.deepEqual(data, {booking_band: [.2,.8], columns: {date:[.05,.18], amount:[.72,.95]},
                         folio:[.7,.04,.95,.14], opening:[.5,.05,.695,.12]});
  assert.equal(buildLayout([],[],data).version, 2);
  assert.equal(buildStatement({...input, amount:'17 95'}), null);
  assert.equal(buildStatement({...input, amount:'', debit:'72 80'}), null);
  assert.equal(buildStatement({...input, folio:'70 45 95 65'}), null);
});
