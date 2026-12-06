const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

async function fixture(scan, settingsLinks = {}, capabilities = ['scan'], overrides = {}) {
  const nodes = [];
  function node(tag) {
    const value = {tag, children: [], attributes: {}, handlers: {}, textContent: '',
      append(...items) { this.children.push(...items); },
      appendChild(item) { this.children.push(item); },
      setAttribute(key, value) { this.attributes[key] = value; },
      removeAttribute(key) { delete this.attributes[key]; },
      addEventListener(key, fn) { this.handlers[key] = fn; },
      querySelectorAll() { return nodes.filter(item => item.tag === 'button'); }};
    Object.defineProperty(value, 'innerHTML', {set() { throw Error('Unsafe HTML rendering'); }});
    nodes.push(value); return value;
  }
  const elements = Object.fromEntries(['mini-service-control', 'mini-feedback', 'mini-control-cards', 'mini-refresh'].map(id => [id, node('div')]));
  elements['mini-service-control'].dataset = {api: '/api/mini-services', settingsLinks: JSON.stringify(settingsLinks)};
  const service = {id: 'audio-sender', name: 'Audio', state: 'stopped', capabilities, settings: {}, scan,
    owner: 'web', requires: ['web'], optional_requires: [], provides: ['audio-sender'], version: 'test', ...overrides};
  const timerDelays = [];
  let postFailure = false;
  const context = {Headers, AbortController,
    setTimeout: (fn, delay) => { timerDelays.push(delay); return 1; }, clearTimeout() {},
    document: {hidden: false, getElementById: id => elements[id], createElement: node, querySelector: () => ({content: 'csrf'})},
    fetch: async (url, options) => {
      if (options.method === 'POST' && postFailure) {
        service.scan = {state: 'failed', error: {message: 'Audio-Gerät fehlt.', action: 'Erneut suchen.'}};
        return {ok: false, json: async () => ({error: {message: 'Audio-Gerät fehlt.'}})};
      }
      return {ok: true, json: async () => ({services: [service]})};
    }};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/mini_services.js'), 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  return {nodes, elements, service, timerDelays, failPost() { postFailure = true; },
    scanNode: () => nodes.find(item => item.attributes.role === 'status')};
}

test('Scan states distinguish progress, failure, empty results and unsupported hardware checks', async () => {
  for (const [scan, expected] of [
    [undefined, /Noch keine Suche/],
    [{state: 'scanning', count: 0}, /Suche läuft/],
    [{state: 'failed', error: {message: '<Mikrofon fehlt>', action: 'Neu suchen.'}}, /Suche fehlgeschlagen.*<Mikrofon fehlt>.*Neu suchen/],
    [{state: 'completed', count: 0}, /Keine Treffer/],
    [{state: 'completed', count: 1, scope: 'Hardware nicht geprüft'}, /1 Treffer.*Hardware nicht geprüft/]
  ]) {
    const f = await fixture(scan);
    assert.match(f.scanNode().textContent, expected);
    assert.equal(f.scanNode().attributes['aria-live'], 'polite');
    const diagnosis = JSON.parse(f.nodes.find(item => item.tag === 'pre').textContent);
    assert.deepEqual(diagnosis.requires, ['web']);
    assert.equal(diagnosis.owner, 'web');
  }
});

test('Failed scan refreshes card and restores buttons while keeping the action error', async () => {
  const f = await fixture({state: 'completed', count: 3});
  f.failPost();
  const button = f.nodes.find(item => item.tag === 'button' && item.textContent === 'Suchen');
  await button.handlers.click();
  assert.match(f.scanNode().textContent, /Suche fehlgeschlagen/);
  assert.equal(f.elements['mini-feedback'].textContent, 'Audio-Gerät fehlt.');
  assert.equal(button.disabled, false);
  assert.equal(f.elements['mini-service-control'].attributes['aria-busy'], undefined);
});

 test('Missing required tools are visible and optional tools remain diagnostic', async () => {
  const f = await fixture();
  f.service.dependencies = [
    {programs: ['ffmpeg'], required: true, available: false},
    {programs: ['pactl'], required: false, available: false}
  ];
  await f.elements['mini-refresh'].handlers.click();
  const warning = f.nodes.find(item => item.textContent.includes('Erforderliche Programme fehlen'));
  assert.match(warning.textContent, /ffmpeg/);
  assert.doesNotMatch(warning.textContent, /pactl/);
  assert.equal(JSON.parse(f.nodes.find(item => item.tag === 'pre').textContent).dependencies.length, 2);
  f.service.dependencies[0].available = true;
  await f.elements['mini-refresh'].handlers.click();
  assert.match(warning.textContent, /Hardware.*nicht geprüft/);
});

test('Service cards expose only local configuration links with service labels', async () => {
  const f = await fixture(undefined, {'audio-sender': '/office/admin/mini-services/audio/streamer'});
  const link = f.nodes.find(item => item.tag === 'a');
  assert.equal(link.href, '/office/admin/mini-services/audio/streamer');
  assert.equal(link.attributes['aria-label'], 'Audio: Konfiguration öffnen');
  for (const url of ['https://example.org', '//example.org', 'javascript:alert(1)', '/\\example.org', '/ bad']) {
    const unsafe = await fixture(undefined, {'audio-sender': url});
    assert.equal(unsafe.nodes.filter(item => item.tag === 'a').length, 0);
  }
});

test('Lifecycle toggles reference readable inline help', async () => {
  const f = await fixture(undefined, {}, ['settings']);
  const inputs = f.nodes.filter(item => item.tag === 'input');
  assert.equal(inputs.length, 2);
  for (const input of inputs) {
    const help = f.nodes.find(item => item.id === input.attributes['aria-describedby']);
    assert.ok(help && help.textContent.length > 20);
  }
});

test('Hub waits for bounded LiteLLM actions and retains default timeouts elsewhere', async () => {
  for (const [timeout, expected] of [[90, 90000], [undefined, 15000], [Infinity, 15000], [121, 15000], [0, 15000]]) {
    const f = await fixture(undefined, {}, ['scan'], {id: 'litellm', action_timeout_seconds: timeout});
    f.timerDelays.length = 0;
    await f.nodes.find(item => item.tag === 'button' && item.textContent === 'Suchen').handlers.click();
    assert.equal(f.timerDelays[0], expected);
    assert.equal(f.timerDelays[1], 15000);
    assert.equal(f.elements['mini-service-control'].attributes['aria-busy'], undefined);
  }
});

test('Android cards do not advertise impossible server start actions', async () => {
  const net = await fixture(null, {dhcp: '/admin/mini-services/network'}, [], {
    id: 'dhcp', name: 'DHCP', owner: 'server-only', state: 'unavailable',
  });
  assert.equal(net.nodes.some(item => item.tag === 'a'), false);
  assert.equal(net.nodes.some(item => item.tag === 'button' && item.textContent === 'Starten'), false);
  assert.ok(net.nodes.some(item => item.textContent.includes('PC oder Pi')));
  const audio = await fixture(null, {'audio-sender': '/admin/mini-services/audio/streamer'}, [], {owner: 'android-native'});
  assert.ok(audio.nodes.some(item => item.tag === 'a' && item.textContent === 'Live Audio-Streamer öffnen'));
  assert.equal(audio.nodes.some(item => item.tag === 'button' && item.textContent === 'Starten'), false);
});
