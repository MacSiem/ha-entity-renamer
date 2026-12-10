const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { JSDOM } = require('jsdom');
const SOURCE = readFileSync('custom_components/ha_entity_renamer/www/ha-entity-renamer.js', 'utf8');
async function fixture({ devices = 1, entities } = {}) {
  const dom = new JSDOM('', { runScripts: 'dangerously', pretendToBeVisual: true, url: 'http://localhost/' });
  dom.window.eval(SOURCE);
  const card = dom.window.document.createElement('ha-entity-renamer'); card.setConfig({ show_support: false }); dom.window.document.body.append(card);
  const deviceRows = Array.from({ length: devices }, (_, i) => ({ id: 'd' + i, name: 'Device ' + i }));
  const entityRows = entities || deviceRows.map((d, i) => ({ entity_id: 'sensor.device_' + i, device_id: d.id, unique_id: 'u' + i }));
  const requests = [], connection = new dom.window.EventTarget(); connection.connected = true;
  const hass = { language: 'en', connection, user: { id: 'admin-a', is_admin: true }, themes: {}, states: {}, callWS: async message => {
    requests.push(message);
    if (message.type === 'config/device_registry/list') return deviceRows;
    if (message.type === 'config/entity_registry/list') return entityRows;
    throw new Error('Fixture rejects ' + message.type);
  } };
  card.hass = hass; await new Promise(resolve => setImmediate(resolve));
  return { dom, card, hass, requests };
}
test('search keeps one stylesheet node and replaces only the content', async () => {
  const f = await fixture({ devices: 300 });
  try {
    const root = f.card.shadowRoot, style = root.querySelector('style[data-er-style]');
    assert.ok(style); assert.equal(root.querySelectorAll('style').length, 1);
    for (const ch of 'device 12') {
      const input = root.getElementById('searchInput');
      input.value += ch; input.dispatchEvent(new f.dom.window.Event('input'));
    }
    assert.equal(root.querySelector('style[data-er-style]'), style);
    assert.equal(root.querySelectorAll('style').length, 1);
    assert.equal(root.getElementById('searchInput').value, 'device 12');
    assert.equal(root.activeElement, root.getElementById('searchInput'));
    f.card.hass = { ...f.hass, language: 'pl' };
    assert.notEqual(root.querySelector('style[data-er-style]'), null);
  } finally { f.dom.window.close(); }
});
test('state updates do not read computed styles; a theme change does', async () => {
  const f = await fixture();
  try {
    let reads = 0; const original = f.dom.window.getComputedStyle;
    f.dom.window.getComputedStyle = (...args) => { reads++; return original.apply(f.dom.window, args); };
    for (let i = 0; i < 5; i++) f.card.hass = { ...f.hass, states: { ['sensor.x' + i]: {} } };
    const ordinary = reads;
    f.card.hass = { ...f.hass, themes: { darkMode: true } };
    assert.ok(reads > ordinary, 'theme change re-reads the theme');
    assert.equal(ordinary, 0);
  } finally { f.dom.window.close(); }
});
test('confirmed history entry queues its reversal through the normal queue', async () => {
  const f = await fixture({ entities: [{ entity_id: 'sensor.new_name', device_id: 'd0', unique_id: 'u0' }] });
  try {
    f.card._renameLog = [
      { oldId: 'sensor.old_name', newId: 'sensor.new_name', operationKind: 'entity', status: 'ok', writePhase: 'readback_confirmed', completedAt: '2026-12-06T08:00:00Z' },
      { oldId: 'sensor.other_old', newId: 'sensor.other_new', operationKind: 'entity', status: 'ok', writePhase: 'readback_confirmed', completedAt: '2026-12-06T08:00:00Z' },
      { oldId: 'sensor.failed_old', newId: 'sensor.new_name', operationKind: 'entity', status: 'error', writePhase: 'not_started', completedAt: '2026-12-06T08:00:00Z' }];
    f.card._activeTab = 'log'; f.card.render();
    const buttons = f.card.shadowRoot.querySelectorAll('[data-queue-reversal-current]');
    assert.equal(buttons.length, 1, 'only the confirmed entry whose new ID still exists');
    buttons[0].click();
    assert.equal(f.card._activeTab, 'queue');
    assert.deepEqual(JSON.parse(JSON.stringify(f.card._renameQueue.map(row => [row.oldId, row.newId, row.source]))), [['sensor.new_name', 'sensor.old_name', 'history']]);
    assert.equal(f.requests.filter(message => message.type.endsWith('/update')).length, 0, 'nothing is applied without Review');
    f.card._activeTab = 'log'; f.card.render();
    assert.equal(f.card.shadowRoot.querySelectorAll('[data-queue-reversal-current]').length, 0, 'not offered twice');
  } finally { f.dom.window.close(); }
});
test('card registers once in the card picker', async () => {
  const dom = new JSDOM('', { runScripts: 'dangerously', url: 'http://localhost/' });
  try {
    dom.window.eval(SOURCE);
    try { dom.window.eval(SOURCE); } catch (_) { /* second define may throw */ }
    assert.equal(dom.window.customCards.filter(card => card.type === 'ha-entity-renamer').length, 1);
    assert.match(dom.window.customCards[0].documentationURL, /github\.com\/MacSiem\/ha-entity-renamer/);
  } finally { dom.window.close(); }
});
