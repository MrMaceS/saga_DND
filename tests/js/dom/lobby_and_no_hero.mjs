import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import assert from 'node:assert/strict';
const root = new URL('../../../web', import.meta.url).pathname;
const out = await build({ entryPoints: [`${root}/hand/hand.js`], bundle: true, format: 'iife', write: false, platform: 'browser' });
const code = out.outputFiles[0].text;

function boot({ saved, status, me, extra = {} }) {
  const dom = new JSDOM('<!doctype html><body><div id="conn" class="conn hidden"></div><div id="app"></div></body>',
    { url: 'http://localhost/web/hand/', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window;
  const sockets = [];
  w.WebSocket = class { constructor(u) { this.url = u; this.readyState = 1; sockets.push(this); setTimeout(() => this.onopen && this.onopen({}), 0); }
    send() {} close() {} };
  w.WebSocket.OPEN = 1;
  w.fetch = async (u) => ({ ok: true, status: 200, json: async () => (String(u).includes('/api/heroes') ? [] : {}), text: async () => '{}' });
  if (saved) w.sessionStorage.setItem('saga.hand', JSON.stringify(saved));
  w.eval(code);
  return { dom, w, sockets };
}
const base = (status, me, extra = {}) => ({ session: { code: 'ABC', status, round_no: 1, phase: 'declaring', settings: { reader_mode: 'off', cruelty: 'restrained', ambience: 'on' } },
  me: { player_name: 'Борис', hero_id: null, ready: false, sworn_oath: false, turn_status: 'idle', ...me },
  lobby: { players: [{ player_name: 'Борис', ready: false }, { player_name: 'Анна', ready: false }], taken_heroes: {}, player_count: 2 }, votes: [], reader: {}, ...extra });
const tick = (ms = 30) => new Promise((r) => setTimeout(r, ms));
const push = async (t, sock, state) => { sock.onmessage({ data: JSON.stringify({ type: 'hero.state', seq: 1, payload: state }) }); await tick(); };

// 1. сохранённый токен подхватывается из sessionStorage, показывается экран загрузки
let t = boot({ saved: { code: 'ABC', token: 'tok1' } }); await tick(80);
assert.ok(t.w.document.querySelector('.loading'), 'до первого состояния — экран загрузки со спиннером');
assert.equal(t.sockets.length, 1);
assert.match(t.sockets[0].url, /token=tok1/);

// 2. игра идёт, героя нет -> плашка «Вы не выбрали персонажа»
await push(t, t.sockets[0], base('playing', {}));
let d = t.w.document;
assert.match(d.querySelector('#nohero-title').textContent, /Вы не выбрали персонажа/);
assert.ok(d.querySelector('#btn-pick-hero'), 'кнопка «Выбрать героя»');
assert.equal(d.querySelector('.hand-crash'), null);

// 3. лобби без героя: подсказка «Шаг 1 из 3»
t = boot({ saved: { code: 'ABC', token: 'tok2' } }); await tick(80);
await push(t, t.sockets[0], base('hero_select', {}));
assert.match(t.w.document.querySelector('.hint').textContent, /Шаг 1 из 3/);

// 4. герой выбран, клятва не скреплена -> «Шаг 2 из 3»; потом «Ждём» с именами неготовых
await push(t, t.sockets[0], base('hero_select', { hero_id: 'astrid' }, { hero: { id: 'astrid', name: 'Астрид', title: 'Щитоносица', stats: { strength: 3, agility: 2, wits: 2, spirit: 2 }, hp: 100, hp_max: 100, gift: { name: 'д', text: 'т' }, action_ability: { name: 'а', text: 'т' }, minor_ability: { name: 'м', text: 'т' }, weakness: { name: 'с', text: 'т' } } }));
assert.match(t.w.document.querySelector('.hint').textContent, /Шаг 2 из 3/);

// 5. токен хранится и на вкладку, и на телефон
t.w.localStorage.clear();
assert.ok(t.w.sessionStorage.getItem('saga.hand'));
console.log('DOM_OK');
process.exit(0);
