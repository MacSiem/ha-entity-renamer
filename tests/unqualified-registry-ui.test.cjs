const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {JSDOM} = require('jsdom');
const tick = () => new Promise(resolve => setImmediate(resolve));
const op = 'limited-' + 'a'.repeat(32), inverse = 'limited-' + 'b'.repeat(32), fp = 'c'.repeat(64), reverseFp = 'd'.repeat(64);
const coverage = ['yaml', 'powercalc', 'energy', 'recorder'].map(source => ({source, status:'NOT_PERFORMED', reason:'unqualified_core_dependency_rewrite_skipped', blockers:[]}));
const changes = [{entity_id:'light.bed',fields:{entity_id:{before:'light.bed',after:'light.room'},name:{before:null,after:'Room'}}}];
function fixture(t, language='en') {
  const dom = new JSDOM('', {runScripts:'dangerously', pretendToBeVisual:true, url:'http://localhost/'});
  t.after(() => dom.window.close());
  dom.window.eval(readFileSync(join(__dirname,'../custom_components/ha_entity_renamer/www/ha-entity-renamer.js'),'utf8'));
  const card = dom.window.document.createElement('ha-entity-renamer');card.setConfig({show_support:false});dom.window.document.body.append(card);
  const connection = new dom.window.EventTarget();connection.connected=true;
  const requests=[], review={mode:'unqualified_registry',apply_available:true,confirmation_required:true,operation_id:op,fingerprint:fp,changes,dependencies:{coverage}};
  let state='awaiting_restart_verification', returned=true, reverseAvailable=false;
  const hass={language,connection,user:{id:'admin',is_admin:true},states:{},callWS:async message=>{
    requests.push(message);
    if(message.type==='config/entity_registry/list')return [{id:'uuid',entity_id:'light.bed',unique_id:'a',platform:'demo',name:null,device_id:'d'}];
    if(message.type==='config/device_registry/list')return [{id:'d',name:'Device',name_by_user:null}];
    if(message.type==='ha_entity_renamer/prepare')return review;
    if(message.type==='ha_entity_renamer/status')return {operations:[]};
    if(message.type==='ha_entity_renamer/unqualified/status')return {startup_verification_complete:true,operations:returned ? [{operation_id:op,fingerprint:fp,state,reverse_available:reverseAvailable,reverse_of:null,changes,dependencies:{coverage}}] : []};
    if(message.type==='ha_entity_renamer/apply')return {operation_id:message.operation_id,fingerprint:message.fingerprint,state:'awaiting_restart_verification'};
    if(message.type==='ha_entity_renamer/unqualified/reverse_prepare')return {...review,operation_id:inverse,fingerprint:reverseFp,reverse_of:op,changes:[{entity_id:'light.room',fields:{entity_id:{before:'light.room',after:'light.bed'},name:{before:'Room',after:null}}}]};
    throw Error('unexpected '+message.type);
  }};
  card.hass=hass;
  return {dom,card,hass,requests,review,setState:value=>state=value,setAvailable:value=>reverseAvailable=value,setReturned:value=>returned=value};
}
for(const lang of ['en','pl']) test('limited plan, explicit confirmation and waiting finish '+lang,async t=>{
  const f=fixture(t,lang);await tick();f.card._renameQueue=[{oldId:'light.bed',newId:'light.room',newName:'Room'}];f.card._showRenameConfirmation();
  await f.card._prepareMigration();assert.equal(f.card._migration.stage,'review');
  let text=f.card.shadowRoot.textContent;
  assert.match(text,lang==='pl'?/zależności nie zostaną przepisane/:/dependencies will not be rewritten/);
  assert.match(text,lang==='pl'?/Nie wykonano — zmień ręcznie/:/Not performed — change manually/);
  assert.equal(f.requests.filter(x=>x.type==='ha_entity_renamer/apply').length,0);
  f.card.shadowRoot.getElementById('applyMigration').click();
  assert.match(f.card.shadowRoot.querySelector('.write-warning-backdrop').textContent, lang==='pl'?/Potwierdź zmianę tylko w rejestrze/:/Confirm the registry-only change/);
  assert.equal(f.requests.filter(x=>x.type==='ha_entity_renamer/apply').length,0);
  f.card.shadowRoot.getElementById('continueWriteWarning').click();await tick();await tick();
  const writes=f.requests.filter(x=>x.type==='ha_entity_renamer/apply');assert.equal(writes.length,1);assert.equal(writes[0].confirm_unqualified,true);
  assert.equal(f.card._migration.stage,'awaiting_restart_verification');
  assert.match(f.card.shadowRoot.textContent,lang==='pl'?/Trwałość zostanie sprawdzona/:/Persistence awaits verification/);
  f.card.shadowRoot.getElementById('finishMigration').click();
  assert.match(f.card.shadowRoot.textContent,lang==='pl'?/Trwałość zostanie sprawdzona/:/Persistence awaits verification/);
});
test('lost response with unknown status never replays',async t=>{
  const f=fixture(t);await tick();f.setReturned(false);f.card._renameQueue=[{oldId:'light.bed',newId:'light.room'}];f.card._showRenameConfirmation();await f.card._prepareMigration();
  const call=f.hass.callWS;f.hass.callWS=async m=>{if(m.type==='ha_entity_renamer/apply'){f.requests.push(m);throw Error('lost');}return call(m);};
  await f.card._applyMigration();assert.equal(f.card._migration.stage,'unknown');assert.match(f.card.shadowRoot.textContent,/do not repeat/i);
  await f.card._inspectLimitedMigration();assert.equal(f.requests.filter(x=>x.type==='ha_entity_renamer/apply').length,1);assert.equal(f.card.shadowRoot.getElementById('prepareLimitedReverse'),null);
});
test('server history after new browser enables separately reviewed reverse',async t=>{
  const f=fixture(t);await tick();f.setState('applied');f.setAvailable(true);await f.card._findMigrationRecovery();
  const index=f.card._recoveryInventory.entries.findIndex(row=>row.limited);assert.ok(index>=0);f.card._selectMigrationRecovery(index);await tick();await tick();
  assert.equal(f.card._migration.stage,'applied');assert.ok(f.card.shadowRoot.getElementById('prepareLimitedReverse'));
  await f.card._prepareLimitedReverse();assert.equal(f.card._migration.stage,'review');assert.equal(f.card._migration.operation_id,inverse);
  assert.match(f.card.shadowRoot.textContent,/light\.room/);assert.equal(f.requests.filter(x=>x.type==='ha_entity_renamer/apply').length,0);
  f.card.shadowRoot.getElementById('applyMigration').click();f.card.shadowRoot.getElementById('continueWriteWarning').click();await tick();await tick();
  const calls=f.requests.filter(x=>x.type==='ha_entity_renamer/apply');assert.equal(calls.length,1);assert.equal(calls[0].operation_id,inverse);assert.equal(calls[0].confirm_unqualified,true);
});
test('malformed limited review cannot authorize a write',async t=>{
  const f=fixture(t);await tick();f.review.dependencies.coverage=coverage.slice(1);f.card._renameQueue=[{oldId:'light.bed',newId:'light.room'}];f.card._showRenameConfirmation();await f.card._prepareMigration();
  assert.equal(f.card._migration.stage,'refused');assert.equal(f.card.shadowRoot.getElementById('applyMigration'),null);
});

for (const language of ['en', 'pl']) {
  for (const failed of ['ordinary', 'limited']) test(`partial recovery inventory ${failed} unavailable ${language}`, async t => {
    const f=fixture(t,language); await tick();
    const original=f.hass.callWS;
    f.hass.callWS=async m => {
      if (m.type === (failed === 'ordinary' ? 'ha_entity_renamer/status' : 'ha_entity_renamer/unqualified/status')) throw Error('offline');
      if (m.type === 'ha_entity_renamer/status') return {operations:[{operation_id:'ordinary_op',fingerprint:fp,status:'unknown'}]};
      return original(m);
    };
    await f.card._findMigrationRecovery();
    const section=f.card.shadowRoot.querySelector('section[aria-label*="operac"], section[aria-label*="operations"]');
    assert.match(section.textContent,language === 'pl' ? /lista jest niepełna/ : /list is incomplete/);
    assert.match(section.textContent,failed === 'ordinary' ? /limited-/ : /ordinary_op/);
    assert.doesNotMatch(section.textContent,language === 'pl' ? /Nie znaleziono poprzednich/ : /No previous operations found/);
  });
  test(`invalid history keeps valid rows and reports invalid data ${language}`, async t => {
    const f=fixture(t,language); await tick(); const original=f.hass.callWS;
    f.hass.callWS=async m => m.type === 'ha_entity_renamer/status'
      ? {operations:[{operation_id:'ordinary_op',fingerprint:fp,status:'unknown'}, {operation_id:'bad'}]} : original(m);
    await f.card._findMigrationRecovery();
    const text=f.card.shadowRoot.textContent;
    assert.match(text,language === 'pl' ? /nieprawidłowe dane/ : /invalid data/);
    assert.match(text,/ordinary_op/); assert.match(text,/limited-/);
  });
  test(`malformed history response is not empty success ${language}`, async t => {
    const f=fixture(t,language); await tick(); f.setReturned(false); const original=f.hass.callWS;
    f.hass.callWS=async m => m.type === 'ha_entity_renamer/status' ? {operations:null} : original(m);
    await f.card._findMigrationRecovery(); const text=f.card.shadowRoot.textContent;
    assert.match(text,language === 'pl' ? /nieprawidłowe dane/ : /invalid data/);
    assert.doesNotMatch(text,language === 'pl' ? /Nie znaleziono poprzednich/ : /No previous operations found/);
  });
  test(`complete empty history is explicit ${language}`, async t => {
    const f=fixture(t,language); await tick(); f.setReturned(false); await f.card._findMigrationRecovery();
    assert.match(f.card.shadowRoot.textContent,language === 'pl' ? /Nie znaleziono poprzednich operacji/ : /No previous operations found/);
  });
}
