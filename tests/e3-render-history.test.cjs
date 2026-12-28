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
    root.getElementById('searchInput').focus();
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
test('search filters existing groups and entities, keeps selection, counts and new data', async () => {
  const entities = [
    {entity_id:'sensor.alpha_temperature', device_id:'d0', unique_id:'a', name:'Temperature'},
    {entity_id:'sensor.alpha_power', device_id:'d0', unique_id:'b', name:'Power'},
    {entity_id:'sensor.beta_temperature', device_id:'d1', unique_id:'c', name:'Temperature'},
    {entity_id:'sensor.orphan', device_id:null, unique_id:'d', name:'Orphan'},
  ];
  const f = await fixture({devices:2, entities});
  try {
    const root=f.card.shadowRoot;
    f.card._expandedDevices.add('d0'); f.card._selectedDevice='d0'; f.card.render();
    const field=root.getElementById('searchInput'), group=root.querySelector('[data-device-group="d0"]');
    const alpha=group.querySelector('[data-device-entity="sensor.alpha_temperature"]');
    field.focus(); field.value='power'; field.setSelectionRange(2, 4); field.dispatchEvent(new f.dom.window.Event('input'));
    assert.equal(root.getElementById('searchInput'),field); assert.equal(root.activeElement,field);
    assert.equal(field.selectionStart,2); assert.equal(field.selectionEnd,4);
    assert.equal(root.querySelector('[data-device-group="d0"]'),group); assert.equal(group.hidden,false);
    assert.equal(alpha.hidden,true); assert.equal(group.querySelector('[data-device-entity="sensor.alpha_power"]').hidden,false);
    assert.equal(root.querySelector('[data-device-group="d1"]').hidden,true);
    assert.match(group.querySelector('[data-device-count]').textContent,/1/);
    assert.match(root.querySelector('.list-chips [data-list-filter="all"]').textContent,/\(1\)/);
    assert.equal(f.card._selectedDevice,'d0'); assert.equal(f.card._expandedDevices.has('d0'),true);
    field.value='nothing matches'; field.dispatchEvent(new f.dom.window.Event('input'));
    assert.equal(root.querySelector('[data-device-empty]').hidden,false);
    field.value=''; field.dispatchEvent(new f.dom.window.Event('input'));
    assert.equal(root.querySelector('[data-device-empty]').hidden,true); assert.equal(alpha.hidden,false);
    assert.equal(root.querySelector('[data-device-group="__renamer_unassigned__"]').hidden,false);
    f.card._renameQueue=[{oldId:'sensor.alpha_power'}]; f.card._automaticRows=[{oldId:'sensor.beta_temperature',conflict:true}]; f.card.render();
    const next=root.getElementById('searchInput'); next.value='temperature'; next.dispatchEvent(new f.dom.window.Event('input'));
    assert.match(root.querySelector('.list-chips [data-list-filter="all"]').textContent,/\(2\)/);
    assert.match(root.querySelector('.list-chips [data-list-filter="conflicts"]').textContent,/\(1\)/);
    f.card._listFilters.devices='available'; f.card.render();
    assert.equal(root.querySelector('[data-device-group="d1"]'),null);
    assert.equal(root.querySelector('[data-device-group="d0"]').hidden,false);
    f.card._entities.push({entity_id:'sensor.alpha_humidity',device_id:'d0',unique_id:'e',name:'Humidity'});
    f.card._deviceEntities.d0.push(f.card._entities.at(-1)); f.card.render();
    const after=root.getElementById('searchInput'); after.value='humidity'; after.dispatchEvent(new f.dom.window.Event('input'));
    assert.equal(root.querySelector('[data-device-entity="sensor.alpha_humidity"]').hidden,false);
    assert.equal(root.querySelector('[data-device-entity="sensor.alpha_temperature"]').hidden,true);
  } finally { f.dom.window.close(); }
});
test('incremental search matches the existing filtered list and chip counts', async () => {
  const entities = [
    {entity_id:'sensor.alpha_temp',device_id:'d0',unique_id:'a',name:'Temp'},
    {entity_id:'sensor.alpha_power',device_id:'d0',unique_id:'b',name:'Power'},
    {entity_id:'sensor.beta_temp',device_id:'d1',unique_id:'c',name:'Temp'},
    {entity_id:'sensor.orphan',device_id:null,unique_id:'d',name:'Orphan'},
  ];
  const f=await fixture({devices:2,entities});
  try {
    f.card._renameQueue=[{oldId:'sensor.alpha_power'}];
    f.card._automaticRows=[{oldId:'sensor.beta_temp',conflict:true}];
    const root=f.card.shadowRoot, filters=['all','available','queued','conflicts','new'];
    for (const filter of filters) {
      f.card._listFilters.devices=filter; f.card._searchQuery=''; f.card.render();
      for (const query of ['temp','power','device 1','orphan','absent','']) {
        const field=root.getElementById('searchInput');field.value=query;field.dispatchEvent(new f.dom.window.Event('input'));
        const expected=f.card._getFilteredDevices().map(d=>d.id);
        const visible=[...root.querySelectorAll('[data-device-group]')].filter(n=>!n.hidden).map(n=>n.dataset.deviceGroup);
        assert.deepEqual(visible,Array.from(expected),`${filter}/${query}`);
        for (const key of filters) {
          const groups=[...f.card._devices,{id:'__renamer_unassigned__',unassigned:true}];
          const count=groups.reduce((n,d)=>n+f.card._deviceRows(d,key).length,0);
          assert.match(root.querySelector(`.list-chips [data-list-filter="${key}"]`).textContent,new RegExp(`\\(${count}\\)$`),`${filter}/${query}/${key}`);
        }
        assert.equal(root.querySelector('[data-device-empty]').hidden,expected.length>0);
      }
    }
  } finally {f.dom.window.close();}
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
