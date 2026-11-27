import { h, clear, toast, hpBar, hpPct, askConfirm, OUTCOMES, STAT_NAMES, rollSummary } from '../shared/dom.js';
import { api, store } from '../shared/api.js';
import { Socket } from '../shared/socket.js';
import { avatar } from '../shared/avatar.js';
import { renderMap } from '../shared/map.js';
import { clockEl } from '../shared/clocks.js';
import { sound } from '../shared/sound.js';
import { installDiagnostics } from '../shared/diag.js';
import { initCover } from '../shared/cover.js';
initCover();

installDiagnostics('table');

const KEY = 'saga.table';
const app = document.getElementById('app');
const overlay = document.getElementById('overlay');
const conn = document.getElementById('conn');
const READER = { off: 'Выкл', rotate: 'По кругу', volunteers: 'Добровольцы' };
const CRUELTY = { restrained: 'Сдержанная', bloody: 'Кровавая' };

let sess = store.get(KEY);          // { code, token }
let state = null, socket = null, mapData = null, mapKey = '', soundOn = true;
let narration = [];
let timers = [];

const headers = () => ({ 'X-Table-Token': sess.token });
const heroName = (id) => (state && state.players && (state.players.find((p) => p.hero_id === id) || {}).hero_name) || id;

// ------------------------------------------------------------- старт
async function boot() {
  if (sess) {
    try { state = await api.get(`/api/table/${sess.code}`, headers()); connect(); render(); return; }
    catch { store.del(KEY); sess = null; }
  }
  showStart();
}

function showStart() {
  document.body.classList.add('cover');
  if (socket) { socket.close(); socket = null; }
  state = null;
  clear(app);
  const screen = h('div', { class: 'screen stack' }, h('h1', { text: 'Сага Мьёльнира · Стол' }),
    h('p', { class: 'muted', text: 'Этот экран показывают всем: карта, часы угроз и рассказ диктора.' }));
  const buttons = h('div', { class: 'row wrap' },
    h('button', { class: 'primary', id: 'btn-new', text: 'Новая сага', onclick: showCreate }));
  screen.append(buttons);
  const resumeBox = h('div', { class: 'stack' });
  screen.append(h('h2', { text: 'Продолжить сагу' }), resumeBox);
  api.resumable().then((list) => {
    if (!list.length) resumeBox.append(h('p', { class: 'muted', text: 'Сохранённых саг пока нет.' }));
    for (const s of list) {
      resumeBox.append(h('div', { class: 'card row' },
        h('div', { class: 'grow' }, h('b', { text: s.name }), h('div', { class: 'muted small', text: `Код ${s.code} · раунд ${s.round_no} · игроков ${s.players}` })),
        h('button', { text: 'Продолжить', onclick: () => resume(s.code) }),
        h('button', { class: 'ghost', text: 'Удалить', onclick: async () => {
          try { const r = await api.post(`/api/sessions/${s.code}/resume`); if (await discardSaga(s.code, r.table_token)) showStart(); }
          catch (e) { toast(e.message); }
        } })));
    }
  }).catch(() => resumeBox.append(h('p', { class: 'muted', text: 'Не удалось получить список сохранений.' })));
  app.append(screen);
}

async function discardSaga(code, token) {
  if (!(await askConfirm('Удалить сагу вместе с сохранениями? Игроки вернутся на экран входа.', { yes: 'Удалить', no: 'Оставить' }))) return false;
  try { await api.del(`/api/sessions/${code}`, { 'X-Table-Token': token }); }
  catch (e) { toast(e.message); return false; }
  return true;
}

async function leaveToMenu() {
  if (!(await askConfirm('Выйти в главное меню? Сага сохранится, её можно продолжить из списка.', { yes: 'В меню', no: 'Остаться', danger: false }))) return;
  store.del(KEY); sess = null; hideOverlay(); showStart();
}

async function resume(code) {
  try {
    const r = await api.post(`/api/sessions/${code}/resume`);
    sess = { code: r.join_code, token: r.table_token }; store.set(KEY, sess);
    state = await api.get(`/api/table/${sess.code}`, headers());
    connect(); render();
  } catch (e) { toast(e.message); }
}

async function showCreate() {
  document.body.classList.add('cover');
  clear(app);
  let stories = [];
  try { stories = await api.stories(); } catch { toast('Не удалось загрузить истории'); }
  let selected = (stories.find((s) => s.playable) || {}).id, count = 4;
  const name = h('input', { id: 'saga-name', value: 'Ночь у Хладмарка', maxlength: 60, 'aria-label': 'Название сессии' });
  const hint = h('p', { class: 'muted small' });
  const cards = h('div', { class: 'stories' });
  const stepper = h('div', { class: 'stepper', role: 'group', 'aria-label': 'Число игроков' });
  const draw = () => {
    clear(cards); clear(stepper);
    for (const s of stories) {
      cards.append(h('div', { class: `story${s.id === selected ? ' sel' : ''}${s.playable ? '' : ' off'}`, 'data-story': s.id,
        tabindex: 0, role: 'button', 'aria-disabled': !s.playable,
        onclick: () => { if (s.playable) { selected = s.id; draw(); } } },
        h('b', { text: s.title }), h('div', { class: 'muted small', text: s.genre }),
        h('p', { class: 'small', text: s.blurb }),
        h('div', { class: 'chip', text: s.playable ? `Рекомендуется ${s.recommended[0]}–${s.recommended[1]} · играть можно ${s.allowed[0]}–${s.allowed[1]}` : 'Скоро' })));
    }
    for (let n = 2; n <= 6; n++) stepper.append(h('button', { class: n === count ? 'sel' : '', text: String(n), onclick: () => { count = n; draw(); } }));
    const st = stories.find((s) => s.id === selected);
    hint.textContent = st ? `Сценарий подстроится под ${count} игроков. Сложность и число врагов не меняются.` : '';
  };
  draw();
  app.append(h('div', { class: 'screen stack' },
    h('h1', { text: 'Создать сагу' }), h('label', {}, 'Название сессии', name), h('h2', { text: 'История' }), cards,
    h('h2', { text: 'Количество игроков' }), stepper, hint,
    h('div', { class: 'row' }, h('button', { class: 'ghost', text: 'Назад', onclick: showStart }),
      h('button', { class: 'primary', id: 'btn-create', text: 'Создать сессию', onclick: async () => {
        try {
          const r = await api.post('/api/sessions', { name: name.value, story_id: selected, player_count: count });
          sess = { code: r.join_code, token: r.table_token }; store.set(KEY, sess);
          state = await api.get(`/api/table/${sess.code}`, headers());
          connect(); render();
        } catch (e) { toast(e.message); }
      } }))));
}

// -------------------------------------------------------------- сеть
function connect() {
  if (socket) socket.close();
  socket = new Socket(`/ws/table/${sess.code}?token=${sess.token}`, {
    onStatus: (ok, code) => {
      conn.classList.toggle('hidden', ok);
      if (!ok && code === 4401) { store.del(KEY); sess = null; toast('Токен Стола недействителен'); showStart(); }
    },
    onMessage: onMessage,
  });
  socket.connect();
}

function onMessage(msg) {
  const p = msg.payload;
  if (msg.type === 'table.state') { state = p; sound.setMusic(p.music); render(); }
  else if (msg.type === 'narration.public') { narration.push(p); narration = narration.slice(-6); updateNarration(); }
  else if (msg.type === 'cutscene.play') enqueueCutscene(p);
  else if (msg.type === 'cutscene.skip') skipCutscenes();
  else if (msg.type === 'roll.public') showDice(p);
  else if (msg.type === 'vote.request') toast(p.text || 'Идёт голосование', 'info');
  else if (msg.type === 'session.closed') { store.del(KEY); sess = null; toast('Сага закрыта', 'info'); showStart(); }
  else if (msg.type === 'session.paused') toast('Сага сохранена и поставлена на паузу', 'info');
  else if (msg.type === 'defense.result') toast(`${p.hero_name}: защита, урон ${p.damage} (осталось ${p.hp} хп)`, 'info', 6000);
  else if (msg.type === 'gods.hint') toast(`Голос богов: ${p.text}`, 'info', 9000);
  else if (msg.type === 'spirit.whisper') toast(`Дух ${p.hero_name}: ${p.text}`, 'info', 7000);
}

// ------------------------------------------------------------ рендер
function render() {
  if (!state) return;
  const status = state.session.status;
  document.body.classList.toggle('cover', status === 'lobby' || status === 'hero_select');
  if (status === 'lobby' || status === 'hero_select') renderLobby();
  else renderPlay();
  if (status === 'paused') showPause(); else if (overlay.dataset.kind === 'pause') hideOverlay();
}

function settingsView(st) {
  const s = st.session.settings || {};
  return h('div', { class: 'row wrap' },
    h('span', { class: 'chip', text: `Чтец: ${READER[s.reader_mode] || s.reader_mode}` }),
    h('span', { class: 'chip', text: `Жестокость: ${CRUELTY[s.cruelty] || s.cruelty}` }),
    h('span', { class: 'chip', text: `Эмбиент: ${s.ambience === 'on' ? 'вкл' : 'выкл'}` }));
}

function renderLobby() {
  clear(app);
  const url = `${location.origin}/web/hand/?code=${state.session.code}`;
  const players = state.lobby.players;
  const allReady = players.length >= 2 && players.every((p) => p.hero_id && p.ready && p.sworn_oath);
  const reason = players.length < 2 ? 'Нужно минимум 2 игрока' : (players.every((p) => p.hero_id) ? 'Ждём, пока все скрепят клятву и нажмут «Готов»' : 'Не все выбрали героев');
  const list = h('div', { class: 'players' });
  for (const p of players) {
    list.append(h('div', { class: 'player', 'data-player': p.player_name },
      p.hero_id ? avatar(p.hero_id, p.hero_name, 44) : h('span', { class: 'avatar', style: 'width:44px;height:44px;display:inline-block' }),
      h('div', { class: 'grow' }, h('b', { text: p.player_name }), h('div', { class: 'muted small', text: p.hero_name || 'выбирает героя…' })),
      h('span', { class: `chip ${p.sworn_oath ? 'ok' : ''}`, text: p.sworn_oath ? 'клятва' : 'без клятвы' }),
      h('span', { class: `chip ${p.ready ? 'ok' : ''}`, text: p.ready ? 'готов' : 'не готов' })));
  }
  for (let i = players.length; i < state.session.player_count; i++) list.append(h('div', { class: 'player muted', text: 'Ожидание игрока…' }));
  const votes = (state.votes || []).map((v) => h('div', { class: 'chip warn', text: `Голосование: ${v.key} → ${v.value} (${Object.values(v.votes).filter(Boolean).length} за)` }));
  app.append(h('div', { class: 'screen stack' },
    h('h1', { text: state.session.name }), h('div', { class: 'muted', text: state.session.story_title }),
    h('div', { class: 'card stack' }, h('div', { class: 'muted', text: 'Код приглашения' }),
      h('div', { class: 'big-code', id: 'join-code', text: state.session.code }),
      h('div', {}, 'Игроки открывают на телефоне: ', h('b', { id: 'join-url', text: url })),
      h('div', { class: 'muted small', text: 'Телефоны и ноутбук должны быть в одной сети Wi-Fi. Порт 8000 должен быть открыт в файрволе.' })),
    h('h2', { text: `Игроки ${players.length} из ${state.session.player_count}` }), list,
    h('h2', { text: 'Настройки вечера' }), settingsView(state), ...votes,
    h('div', { class: 'row' },
      h('button', { class: 'primary', id: 'btn-start', text: 'Начать сагу', disabled: !allReady, onclick: async () => {
        try { await api.post(`/api/sessions/${sess.code}/start`, {}, headers()); } catch (e) { toast(e.message); }
      } }), allReady ? null : h('span', { class: 'muted', text: reason }),
      h('span', { class: 'grow' }),
      h('button', { class: 'ghost', id: 'btn-cancel-saga', text: 'Отменить сагу', onclick: async () => { if (await discardSaga(sess.code, sess.token)) { store.del(KEY); sess = null; showStart(); } } }))));
}

function renderPlay() {
  const st = state;
  const tokens = (st.players || []).filter((p) => p.zone_id).map((p) => ({ hero_id: p.hero_id, name: p.hero_name, zone_id: p.zone_id, wounded: p.hp < p.hp_max }));
  clear(app);
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const mapBox = h('div', { class: 'map-wrap focus', id: 'focus-map' }, svg);
  const focus = (st.tiles && st.tiles[0]) ? st.tiles[0].name : '';
  const clocks = h('div', { class: 'clocks', id: 'clocks' });
  const players = h('div', { class: 'stack', id: 'players' });
  for (const p of st.players || []) {
    players.append(h('div', { class: 'player', 'data-hero': p.hero_id },
      avatar(p.hero_id, p.hero_name, 38),
      h('div', { class: 'grow' }, h('b', { text: p.hero_name }), h('div', { class: 'muted small', text: p.player_name })),
      hpBar(p.hp, p.hp_max),
      h('span', { class: `chip ${p.turn_status === 'awaiting_confirmation' ? 'warn' : p.away || p.left ? 'bad' : ''}`, text: p.left ? 'ушёл, ведёт диктор' : p.away ? 'нет связи' : p.turn_label }),
      waitingFor(st, p) ? h('button', { class: 'ghost btn-skip', 'data-hero': p.hero_id, text: 'Пропустить', title: 'Герой осторожно держится без броска', onclick: () => skipHero(p.hero_id) }) : null));
  }
  const enemy = st.combat && st.combat.enemy;
  if (enemy) {          // враг боя: имя и состояние словами (числа хп врага не показываются)
    players.prepend(h('div', { class: 'player enemy', id: 'enemy-card', 'data-enemy': enemy.id },
      h('b', { text: `⚔ ${enemy.name}` }), h('div', { class: 'grow' }, enemy.hp_pct != null ? hpPct(enemy.hp_pct) : null),
      h('span', { class: 'chip bad', text: enemy.condition || enemy.status || '' })));
  }
  const tiles = h('div', { class: 'tiles', id: 'tiles' });
  for (const t of st.tiles || []) {
    tiles.append(h('div', { class: 'tile' }, h('b', { text: t.name }), ...t.hero_ids.map((id) => avatar(id, heroName(id), 28))));
  }
  const reader = st.reader ? h('span', { class: 'chip', text: `📖 Читает вслух: ${heroName(st.reader)}` }) : null;
  const top = h('div', { class: 'top' },
    h('h2', { style: 'margin:0', text: `${st.session.name} · ${focus}` }),
    h('span', { class: 'chip', id: 'round', text: `Ход ${st.session.round_no}` }),
    h('span', { class: 'chip', id: 'phase', text: PHASES[st.session.phase] || '' }),
    h('span', { class: 'chip', id: 'waiting', text: st.turn && st.turn.waiting_for.length ? `Ждём: ${st.turn.waiting_for.join(', ')}` : '' }),
    st.combat && st.combat.active ? h('span', { class: 'chip bad', text: 'Бой' }) : null,
    reader, st.split ? h('span', { class: 'banner', text: 'Отряд разделён. Говорите только с теми, кто рядом' }) : null,
    h('span', { class: 'grow' }),
    h('button', { id: 'btn-save', text: 'Сохранить', disabled: st.session.phase !== 'declaring', title: st.session.phase !== 'declaring' ? 'Сейчас сохранить нельзя' : '', onclick: saveNow }),
    h('button', { id: 'btn-exit', text: 'Сохранить и выйти', onclick: exitRequest }),
    h('button', { id: 'btn-menu', class: 'ghost', text: 'В меню', onclick: leaveToMenu }),
    h('button', { id: 'btn-sound', class: 'ghost', text: soundOn ? '🔊' : '🔇', 'aria-label': 'Звук', onclick: () => { soundOn = !soundOn; sound.setEnabled(soundOn); render(); } }));
  const narr = h('div', { class: 'narr', id: 'narration', 'aria-live': 'polite' });
  app.append(h('div', { class: 'play' }, top, mapBox,
    h('div', { class: 'side' }, h('div', { class: 'card' }, h('h3', { text: 'Угрозы' }), clocks), h('div', { class: 'card' }, h('h3', { text: 'Отряд' }), players), rollFeedCard(st), voicesCard(st)),
    tiles, narr));
  drawMap(svg, tokens, clocks);
  updateNarration();
  if (st.scene_lost) app.append(sceneLostPanel());
}

// Крупная лента бросков: «Рагнар: 14, ¾ ответа», новые снизу.
function rollFeedCard(st) {
  const rolls = (st.roll_feed || []).slice(-6);
  if (!rolls.length) return null;
  return h('div', { class: 'card stack', id: 'roll-feed' }, h('h3', { text: 'Броски' }),
    ...rolls.map((r) => h('p', { class: `roll-line ${r.kind === 'defense' ? 'defense' : ''}`, 'data-roll': r.id, text: r.text })));
}

// «Голос богов» (намёки о смерти) и реплики духов: общая плашка Стола.
function voicesCard(st) {
  const gods = st.gods_voice || [];
  const spirits = st.spirit_lines || [];
  if (!gods.length && !spirits.length) return null;
  return h('div', { class: 'card stack', id: 'voices' },
    gods.length ? h('div', { id: 'gods-voice' }, h('h3', { text: 'Голос богов' }), ...gods.map((g) => h('p', { class: 'gods', text: g }))) : null,
    spirits.length ? h('div', { id: 'spirit-lines' }, h('h3', { text: 'Духи шепчут' }), ...spirits.map((l) => h('p', { class: 'small', text: `${l.hero_name}: ${l.text}` }))) : null);
}

const PHASES = { declaring: 'Пишем заявки', parsing: 'Диктор разбирает заявки', rolling: 'Бросаем кубики', defending: 'Защита' };

// Хост видит «Пропустить» только у того, кого сейчас ждёт ход.
function waitingFor(st, p) {
  const name = (p.hero_name || '').split(' ')[0];
  return !p.away && !p.left && st.turn && st.turn.waiting_for.includes(name);
}
async function skipHero(heroId) {
  try { await api.post(`/api/sessions/${sess.code}/skip/${heroId}`, {}, headers()); }
  catch (e) { toast(e.message); }
}

function sceneLostPanel() {
  return h('div', { class: 'overlay', id: 'scene-lost', role: 'alertdialog' }, h('div', { class: 'card stack' },
    h('h2', { text: 'Сцена проиграна' }),
    h('p', { text: 'Все герои пали. Сага может вернуться к последнему сохранению и начать сцену заново.' }),
    h('button', { class: 'primary', id: 'btn-restart-scene', text: 'Начать сцену заново', onclick: restartScene })));
}
async function restartScene() {
  try { await api.post(`/api/saves/${sess.code}/restart-scene`, {}, headers()); toast('Сцена начата заново', 'info'); }
  catch (e) { toast(e.message); }
}

function drawMap(svg, tokens, clocksEl) {
  const paint = () => {
    if (!mapData) return;
    renderMap(svg, mapData, { tokens });
    clear(clocksEl);
    if (!mapData.clocks.length) clocksEl.append(h('div', { class: 'muted small', text: 'Пока всё тихо. Или вы ещё ничего не заметили.' }));
    for (const c of mapData.clocks) clocksEl.append(clockEl(c));
  };
  paint();
  api.tableMap(sess.code, sess.token).then((m) => { mapData = m; if (svg.isConnected) paint(); }).catch(() => {});
}

function updateNarration() {
  const el = document.getElementById('narration');
  if (!el) return;
  clear(el);
  const last = narration.length ? narration[narration.length - 1] : (state && state.feed && state.feed.length ? state.feed[state.feed.length - 1] : null);
  if (!last) { el.append(h('span', { class: 'muted', text: 'Диктор ждёт ваших решений.' })); return; }
  el.append(last.hero_id ? h('span', { class: 'who', text: heroName(last.hero_id) }) : null, last.text,
    last.prompt ? h('div', { class: 'muted prompt', text: last.prompt }) : null);
}

async function saveNow() {
  try { await api.post(`/api/saves/${sess.code}/manual`, {}, headers()); toast('Сага сохранена', 'info'); }
  catch (e) { toast(e.message); }
}
async function exitRequest() {
  try { await api.post(`/api/sessions/${sess.code}/exit`, {}, headers()); toast('Ждём согласия всех игроков на телефонах', 'info'); }
  catch (e) { toast(e.message); }
}

// ---------------------------------------------------------- оверлеи и кат-сцены
const MAX_CUTSCENE_S = 75;           // страховка: звук длиннее не играем
let cutQueue = [];                   // кат-сцены идут строго по одной
let cutCurrent = null;               // { cs, media, finish }
let lastCut = { id: '', at: 0 };

function clearTimers() { timers.forEach(clearTimeout); timers = []; }
function stopMedia() {
  if (!cutCurrent) return;
  for (const m of cutCurrent.media) { try { m.pause(); } catch { /* уже остановлено */ } }
  cutCurrent.media = [];
}
function hideOverlay() { clearTimers(); stopMedia(); if (!cutCurrent) sound.stopVoice(); cutCurrent = null; overlay.classList.add('hidden'); overlay.dataset.kind = ''; clear(overlay); }

function enqueueCutscene(cs) {
  const now = Date.now();
  if (cs.id === lastCut.id && now - lastCut.at < 5000) return;   // защита от двойной доставки события
  lastCut = { id: cs.id, at: now };
  cutQueue.push(cs);
  if (!cutCurrent) nextCutscene();
}

function nextCutscene() {
  const cs = cutQueue.shift();
  if (!cs) { sound.stopVoice(); sound.unduck(); hideOverlay(); return; }
  runCutscene(cs);
}

function skipCutscenes() {
  cutQueue = [];
  sound.stopVoice(); sound.unduck();
  hideOverlay();
}

function runCutscene(cs) {
  sound.stopVoice(); sound.duck();               // один голос за раз; музыка и эмбиент приглушены
  clearTimers(); clear(overlay);
  overlay.dataset.kind = 'cutscene'; overlay.classList.remove('hidden');
  const sub = h('div', { class: 'sub', 'aria-live': 'assertive' });
  const media = [];
  const backdrop = cs.video_url ? h('video', { class: 'bg', src: cs.video_url, loop: true, playsinline: true })
    : cs.still_url ? h('img', { class: 'bg', src: cs.still_url, alt: '' }) : null;
  if (backdrop && cs.video_url) {
    backdrop.muted = true;                        // голос диктора идёт отдельной дорожкой, звук видео не нужен
    media.push(backdrop);
    try { const pr = backdrop.play(); if (pr && pr.catch) pr.catch(() => {}); } catch { /* автозапуск недоступен */ }
  }
  overlay.append(backdrop, h('div', { class: 'letter t' }), h('div', { class: 'letter b' }),
    h('div', { class: 'fg' }, h('div', { class: 'muted', text: cs.title }), sub,
      h('div', { class: 'muted small', text: 'Пропустить: большинство игроков нажимает «Пропустить» на телефоне' })));

  let done = false;
  const current = { cs, media, finish: null };
  const finish = () => { if (done) return; done = true; clearTimers(); stopMedia(); cutCurrent = null; nextCutscene(); };
  current.finish = finish;
  cutCurrent = current;
  const showLines = (scale) => { for (const line of cs.subtitles) timers.push(setTimeout(() => { sub.textContent = line.text; }, line.time * 1000 * scale)); };
  const timedOnly = () => { showLines(1); timers.push(setTimeout(finish, (cs.duration + 2.5) * 1000)); };

  if (cs.audio_url && soundOn && typeof Audio !== 'undefined') {
    const audio = sound.playVoice(cs.audio_url) || new Audio(cs.audio_url);
    media.push(audio);
    let started = false;
    const begin = () => {
      if (started || done) return;
      started = true;
      const real = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : cs.duration;
      showLines(real / cs.duration);              // субтитры растягиваются под реальную длину озвучки
      timers.push(setTimeout(finish, Math.min(real + 1.5, MAX_CUTSCENE_S) * 1000));
    };
    audio.addEventListener('playing', begin);
    audio.addEventListener('ended', () => { timers.push(setTimeout(finish, 1200)); });
    audio.addEventListener('error', () => { if (!started) { started = true; timedOnly(); } });
    try {
      const pr = audio.play();
      if (pr && pr.catch) pr.catch(() => { if (!started) { started = true; toast('Нажмите на экран, чтобы включить звук', 'info'); timedOnly(); } });
    } catch { started = true; timedOnly(); }
    timers.push(setTimeout(() => { if (!started) { started = true; timedOnly(); } }, 4000));   // звук не стартовал
  } else {
    timedOnly();
  }
}

function showDice(r) {
  if (cutCurrent || cutQueue.length) return;      // во время кат-сцены кубик не перебивает рассказ
  clearTimers(); clear(overlay); overlay.dataset.kind = 'dice'; overlay.classList.remove('hidden');
  const num = h('div', { class: 'num', text: '…' });
  const box = h('div', { class: 'dice spin' }, h('div', { text: `${r.hero_name} · ${r.label}` }), num,
    h('div', { class: 'muted', id: 'dice-detail', text: '' }));
  overlay.append(box);
  let i = 0;
  const spin = setInterval(() => { num.textContent = String(((i++ * 7) % 20) + 1); }, 70);
  timers.push(setTimeout(() => {
    clearInterval(spin); box.classList.remove('spin'); num.textContent = String(r.natural);
    const two = r.dice && r.dice.length > 1 ? `кубики ${r.dice.join(' и ')}, ` : '';
    box.querySelector('#dice-detail').textContent = two + rollSummary(r);
  }, 1100));
  timers.push(setTimeout(hideOverlay, 3600));
}

function showPause() {
  cutQueue = []; stopMedia(); sound.stopVoice(); sound.unduck(); cutCurrent = null;
  clearTimers(); clear(overlay); overlay.dataset.kind = 'pause'; overlay.classList.remove('hidden');
  overlay.append(h('div', { class: 'card stack' }, h('h2', { text: 'Сага на паузе' }),
    h('p', { class: 'muted', text: 'Состояние сохранено. Игроки вернутся на своих героев, когда снова откроют телефоны.' }),
    h('button', { class: 'primary', id: 'btn-resume', text: 'Продолжить', onclick: () => resume(sess.code) }),
    h('button', { class: 'ghost', text: 'В главное меню', onclick: () => { store.del(KEY); sess = null; hideOverlay(); showStart(); } })));
}

boot();
