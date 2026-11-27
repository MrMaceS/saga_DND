import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import assert from 'node:assert/strict';
const out = await build({ entryPoints: [new URL('../../../web/hand/hand.js', import.meta.url).pathname], bundle: true, format: 'iife', write: false });
const dom = new JSDOM('<!doctype html><body><div id="conn" class="conn hidden"></div><div id="app"></div></body>', { url: 'http://localhost/web/hand/', runScripts: 'outside-only', pretendToBeVisual: true });
const w = dom.window; const socks = []; const sent = [];
w.WebSocket = class { constructor(u) { this.readyState = 1; socks.push(this); setTimeout(() => this.onopen && this.onopen({}), 0); } send(m) { sent.push(JSON.parse(m)); } close() {} };
w.WebSocket.OPEN = 1;
w.fetch = async () => ({ ok: true, status: 200, json: async () => ([]), text: async () => '[]' });
w.sessionStorage.setItem('saga.hand', JSON.stringify({ code: 'ABC', token: 't' }));
w.eval(out.outputFiles[0].text);
const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));
await tick(80);
const hero = { id: 'astrid', name: 'Астрид', title: 'Щитоносица', stats: { strength: 3, agility: 2, wits: 2, spirit: 2 }, hp: 100, hp_max: 100, attack: 8, weapon: null, bleeding: 0, wounds: [], inventory: [], gift: { name: 'д', text: 'т' } };
const st = (extra) => ({ session: { code: 'ABC', status: 'playing', round_no: 2, phase: 'declaring', settings: {} }, me: { player_name: 'Борис', hero_id: 'astrid', turn_status: 'idle' },
  lobby: { players: [] }, votes: [], reader: {}, hero, tasks: [], facts: [], clues: [], chips: { story: [], simple: 'Осмотреться' }, view: { zone_id: 'pier', zone_name: 'Пирс', level: 1 },
  map: { adjacency: {}, current_zone: 'pier', zones: [], links: [], here: [], tokens: [] }, heard_by: [], feed: [], terrain: [], consent_requests: [], can_act: true, pending_action: null, pending_roll: null, ...extra });
const push = async (s) => { socks[0].onmessage({ data: JSON.stringify({ type: 'hero.state', seq: 1, payload: s }) }); await tick(); };
try {
  await push(st({}));
  const d = w.document;
  assert.match(d.querySelector('.hint').textContent, /Ваш ход/);
  assert.ok(d.querySelector('details.howto').open, 'новичку «Как играть» раскрыт');
  await push(st({ pending_roll: { action_id: 7, label: 'Ударить', stat: 'Сила', dc: 12, button: 'БРОСИТЬ 1d20' }, me: { player_name: 'Б', hero_id: 'astrid', turn_status: 'awaiting_confirmation' } }));
  assert.match(d.querySelector('.hint').textContent, /БРОСИТЬ 1d20/);
  const btn = d.querySelector('#btn-roll'); assert.ok(btn);
  btn.click(); await tick();
  assert.deepEqual(sent.at(-1).type, 'roll.perform'); assert.equal(sent.at(-1).payload.action_id, 7);
  assert.match(d.querySelector('.hint').textContent, /Кубик брошен/); assert.ok(d.querySelector('.hint .spin'));
  await push(st({}));                                  // ответ сервера снимает ожидание
  assert.match(d.querySelector('.hint').textContent, /Ваш ход/);
  // враг боя и «Твои действия?» из реплики Диктора
  socks[0].onmessage({ data: JSON.stringify({ type: 'narration.public', seq: 2, payload: { kind: 'public', text: 'Страж рычит.', hero_id: 'astrid', prompt: 'Твои действия?' } }) });
  await push(st({ combat: { active: true, enemy: { id: 'guard_1', name: 'Страж тумана', condition: 'тяжело ранен' } } }));
  assert.match(d.querySelector('#enemy-card').textContent, /Страж тумана/);
  assert.match(d.querySelector('#enemy-card').textContent, /тяжело ранен/);
  assert.match(d.querySelector('.hint').textContent, /Твои действия\?/);
  console.log('PLAY_OK');
} catch (e) { console.log('FAIL', e.stack.split('\n').slice(0,5).join('\n')); console.log(w.document.body.innerHTML.slice(0, 600)); }
process.exit(0);
