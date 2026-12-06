const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { JSDOM } = require('jsdom');
const SOURCE = readFileSync('custom_components/ha_entity_renamer/www/ha-entity-renamer.js', 'utf8');
const PROFILE = readFileSync('custom_components/ha_entity_renamer/core_profile.py', 'utf8');
const pyList = name => {
  const block = PROFILE.match(new RegExp(`^${name} = \\(([^)]*)\\)`, 'm'))[1];
  return [...block.matchAll(/'([^']+)'/g)].map(match => match[1]);
};
async function card(version, language = 'en', admin = true) {
  const dom = new JSDOM('', { runScripts: 'dangerously', pretendToBeVisual: true, url: 'http://localhost/' });
  dom.window.eval(SOURCE);
  const element = dom.window.document.createElement('ha-entity-renamer'); element.setConfig({ show_support: false });
  dom.window.document.body.append(element);
  const requests = [];
  const connection = new dom.window.EventTarget(); connection.connected = true;
  element.hass = { language, connection, config: { version }, user: { id: 'admin-a', is_admin: admin }, themes: {}, states: {},
    callWS: async message => { requests.push(message); return []; } };
  await new Promise(resolve => setImmediate(resolve));
  return { dom, element, requests };
}
test('card version list matches core_profile.py', () => {
  const js = JSON.parse(SOURCE.match(/const _CORE_QUALIFIED = (\[[^\]]*\]);/)[1].replace(/'/g, '"'));
  assert.deepEqual(js, pyList('QUALIFIED'));
  assert.equal(SOURCE.match(/const _CORE_MINIMUM = '([^']+)'/)[1], PROFILE.match(/^MINIMUM = '([^']+)'/m)[1]);
});
test('tested Home Assistant shows no version notice and no extra request', async () => {
  for (const version of ['2026.12.0', '2026.11.1', '2025.6.0']) {
    const f = await card(version);
    try {
      assert.equal(f.element.shadowRoot.querySelector('.core-notice'), null, version);
      assert.equal(f.requests.filter(message => message.type.startsWith('ha_entity_renamer/')).length, 0);
    } finally { f.dom.window.close(); }
  }
});
test('untested Home Assistant shows the notice in the card and before writing', async () => {
  const f = await card('2026.12.1');
  try {
    const notice = f.element.shadowRoot.querySelector('.core-notice');
    assert.ok(notice); assert.equal(notice.getAttribute('role'), 'status');
    assert.match(notice.textContent, /not tested on Home Assistant 2026\.12\.1/);
    assert.match(notice.textContent, /2026\.12\.0/); assert.doesNotMatch(notice.textContent, /b3/);
    f.element._writeWarning = 'registry'; f.element.render();
    assert.match(f.element.shadowRoot.querySelector('.core-warning').textContent, /not tested/);
  } finally { f.dom.window.close(); }
  const pl = await card('2027.1.0', 'pl');
  try { assert.match(pl.element.shadowRoot.querySelector('.core-notice').textContent, /nie była testowana na Home Assistant 2027\.1\.0/); }
  finally { pl.dom.window.close(); }
});
test('older and development releases are reported as unsupported; non-admins see nothing', async () => {
  const old = await card('2025.1.4');
  try { assert.match(old.element.shadowRoot.querySelector('.core-notice').textContent, /older than the minimum supported version \(2025\.6\.0\)/); }
  finally { old.dom.window.close(); }
  const dev = await card('2026.12.0.dev0');
  try { assert.match(dev.element.shadowRoot.querySelector('.core-notice').textContent, /older than the minimum|refused/); }
  finally { dev.dom.window.close(); }
  const user = await card('2026.12.1', 'en', false);
  try { assert.equal(user.element.shadowRoot.querySelector('.core-notice'), null); }
  finally { user.dom.window.close(); }
});
test('HTML in the reported version is escaped', async () => {
  const f = await card('2026.13.0<img src=x onerror=alert(1)>');
  try {
    const notice = f.element.shadowRoot.querySelector('.core-notice');
    assert.ok(notice); assert.equal(notice.querySelector('img'), null);
  } finally { f.dom.window.close(); }
});
