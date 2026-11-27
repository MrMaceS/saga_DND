// Рисует настоящее состояние сервера (JSON из теста) на Руке и на Столе и проверяет экраны шага 7.
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const [handJson, tableJson] = process.argv.slice(2);
const handState = JSON.parse(readFileSync(handJson, 'utf-8'));
const tableState = JSON.parse(readFileSync(tableJson, 'utf-8'));
const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));

async function mount(entry, storageKey, storage, state, kind) {
  const out = await build({ entryPoints: [new URL(entry, import.meta.url).pathname], bundle: true, format: 'iife', write: false });
  const html = kind === 'table'
    ? readFileSync(new URL('../../../web/table/index.html', import.meta.url), 'utf-8').replace(/<script[\s\S]*?<\/script>/g, '')
    : '<!doctype html><body><div id="conn" class="conn hidden"></div><div id="app"></div></body>';
  const dom = new JSDOM(html, { url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true });
  const w = dom.window; const socks = []; const sent = [];
  w.WebSocket = class { constructor() { this.readyState = 1; socks.push(this); setTimeout(() => this.onopen && this.onopen({}), 0); } send(m) { sent.push(JSON.parse(m)); } close() {} };
  w.WebSocket.OPEN = 1;
  w.fetch = async (url) => ({ ok: true, status: 200, json: async () => (String(url).includes('/api/table/') ? state : []), text: async () => '[]' });
  w[storage].setItem(storageKey, JSON.stringify({ code: 'ABC', token: 't' }));
  w.eval(out.outputFiles[0].text);
  await tick(120);
  if (kind === 'hand') { socks[0].onmessage({ data: JSON.stringify({ type: 'hero.state', seq: 1, payload: state }) }); await tick(); }
  return { w, d: w.document, socks, sent };
}

try {
  // ---- Рука
  const hand = await mount('../../../web/hand/hand.js', 'saga.hand', 'sessionStorage', handState, 'hand');
  let d = hand.d;
  d.querySelector('[data-tab="bag"]').click(); await tick();
  assert.ok(d.querySelector('#gear'), 'есть часть «Снаряжение»');
  assert.ok(d.querySelector('#finds'), 'есть часть «Находки»');
  assert.match(d.querySelector('#gear').textContent, /топор \(атака 20\)/, 'оружие помечено числом атаки');
  assert.equal(d.querySelectorAll('#slots').length, 0, 'старого рюкзака на 4 слота нет');
  assert.doesNotMatch(d.body.textContent, /4 слота/);
  d.querySelector('[data-tab="saga"]').click(); await tick();
  assert.ok(d.querySelector('#abilities'), 'карточка способностей есть');
  assert.equal(d.querySelectorAll('#abilities .ability').length, 4, 'четыре способности: дар, действие, малая, слабость');
  const use = d.querySelector('[data-use="action_ability"]');
  assert.ok(use && !use.disabled && /Применить/.test(use.textContent), 'активную способность можно применить');
  assert.match(d.querySelector('#abilities').textContent, /цена 10 хп/, 'цена Ярости в хп видна');
  use.click(); await tick();
  assert.match(d.querySelector('#action-input').value, /Ярость/, 'название способности подставлено в заявку');
  console.log('HAND_OK');

  // ---- Стол
  const table = await mount('../../../web/table/table.js', 'saga.table', 'localStorage', tableState, 'table');
  d = table.d;
  assert.ok(d.querySelector('#roll-feed'), 'крупная лента бросков');
  assert.match(d.querySelector('#roll-feed').textContent, /Астрид: 24, полный ответ/, 'формат «Герой: число, доля ответа»');
  const enemy = d.querySelector('#enemy-card .enemy-hp');
  assert.ok(enemy && enemy.getAttribute('data-pct') === String(tableState.combat.enemy.hp_pct), 'полоска хп врага (число хп не показано)');
  assert.doesNotMatch(d.querySelector('#enemy-card').textContent, /\b80\b/, 'числа хп врага не показаны');
  assert.ok(d.querySelectorAll('.player .hpbar').length >= 2, 'полоски хп героев');
  assert.match(d.querySelector('#round').textContent, /Ход \d/);
  assert.ok(d.querySelector('.btn-skip[data-hero="eirik"]'), 'хост может пропустить молчащего');
  assert.match(d.body.textContent, /написал действие|думает/);
  console.log('TABLE_OK');
} catch (e) { console.log('FAIL', e.stack.split('\n').slice(0, 6).join('\n')); }
process.exit(0);
