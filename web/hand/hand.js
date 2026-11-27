import { h, clear, s, toast, hpBar, hpPct, askConfirm, STAT_NAMES, OUTCOMES, MODE_LABELS, rollSummary } from '../shared/dom.js';
import { api } from '../shared/api.js';
import { installDiagnostics } from '../shared/diag.js';
import { Socket } from '../shared/socket.js';
import { avatar } from '../shared/avatar.js';
import { renderMap } from '../shared/map.js';
import { initCover } from '../shared/cover.js';

const diag = installDiagnostics('hand');
const KEY = 'saga.hand';

// Токен устройства: sessionStorage держит его за вкладкой (две вкладки на одном телефоне не путаются),
// localStorage возвращает игрока после того, как iOS выгрузил вкладку или закрыл браузер.
const tokenStore = {
  get() { for (const st of [() => sessionStorage, () => localStorage]) { try { const v = st().getItem(KEY); if (v) return JSON.parse(v); } catch { /* хранилище недоступно */ } } return null; },
  set(v) { const raw = JSON.stringify(v); for (const st of [() => sessionStorage, () => localStorage]) { try { st().setItem(KEY, raw); } catch { /* приватный режим */ } } },
  del() { for (const st of [() => sessionStorage, () => localStorage]) { try { st().removeItem(KEY); } catch { /* ничего */ } } },
};
const SEEN_KEY = 'saga.howto.seen';
let lastPrompt = '';          // «Твои действия?» из последней реплики Диктора
let waiting = null;           // 'reading' | 'rolling' | null: что сейчас ждём от сервера
let waitTimer = 0;
const setWaiting = (v) => { waiting = v; clearTimeout(waitTimer); if (v) waitTimer = setTimeout(() => { waiting = null; if (state) render(); }, 25000); };
const app = document.getElementById('app');
const conn = document.getElementById('conn');
const READER = { off: 'Выкл', rotate: 'По кругу', volunteers: 'Добровольцы' };
const CRUELTY = { restrained: 'Сдержанная', bloody: 'Кровавая' };
const BODY = { head: 'Голова', torso: 'Торс', arm: 'Рука', leg: 'Нога' };
const SEV = { light: 'лёгкая', heavy: 'тяжёлая' };

let sess = null;              // { code, token }
let state = null, socket = null, heroes = null;
let tab = 'loc';
let draft = '';               // текст в строке ввода сохраняется между перерисовками
let skipUntil = 0;
let exitVote = null;
let shareFor = null, speakMode = null;

const send = (type, payload = {}) => { if (!socket || !socket.send(type, payload)) toast('Нет связи с сервером'); };

// ----------------------------------------------------------- вход
async function boot() {
  const params = new URLSearchParams(location.search);
  const saved = tokenStore.get();
  const codeFromUrl = (params.get('code') || '').toUpperCase();
  if (saved && (!codeFromUrl || saved.code === codeFromUrl)) {
    try { await api.get(`/api/hand/${saved.code}?device_token=${encodeURIComponent(saved.token)}`); sess = saved; connect(); return; }
    catch { tokenStore.del(); }
  }
  renderJoin(codeFromUrl);
}

function renderJoin(code = '') {
  if (!document.body.classList.contains('cover')) document.body.classList.add('cover');
  clear(app);
  const codeIn = h('input', { id: 'code', value: code, placeholder: 'Код (например K7M2XQ9R)', maxlength: 8, autocapitalize: 'characters', 'aria-label': 'Код сессии' });
  const nameIn = h('input', { id: 'player-name', placeholder: 'Ваше имя', maxlength: 30, 'aria-label': 'Ваше имя' });
  app.append(h('div', { class: 'wrap stack' }, h('h1', { text: 'Сага Мьёльнира' }),
    h('p', { class: 'muted', text: 'Введите код, который показан на Столе.' }), codeIn, nameIn,
    h('button', { class: 'primary', id: 'btn-join', text: 'Присоединиться', onclick: async () => {
      try {
        const c = codeIn.value.trim().toUpperCase();
        const r = await api.post(`/api/sessions/${c}/join`, { player_name: nameIn.value });
        sess = { code: c, token: r.device_token }; tokenStore.set(sess); connect();
      } catch (e) { toast(e.code === 'session_not_found' ? 'Сессия с таким кодом не найдена' : e.message); }
    } })));
}

function connect() {
  if (socket) socket.close();
  socket = new Socket(`/ws/hand/${sess.code}?token=${sess.token}`, {
    onStatus: (ok, code) => {
      conn.classList.toggle('hidden', ok);
      if (!ok && code === 4401) { leaveLocal('Сессия недоступна. Подключитесь заново.'); }
      else if (!ok && code === 4000 && sess) { leaveLocal(); }
    },
    onMessage,
  });
  if (!state) renderLoading('Подключаемся к Столу…');
  socket.connect();
}

function onMessage(msg) {
  const p = msg.payload;
  if (msg.type === 'hero.state') {
    state = p;
    if (!p.pending_roll && waiting === 'rolling') setWaiting(null);
    if (p.pending_action && waiting === 'reading') setWaiting(null);
    render();
  }
  else if (msg.type === 'narration.public' && p.kind === 'public' && p.prompt) { lastPrompt = p.prompt; if (state) render(); }
  else if (msg.type === 'action.recognized') { if (waiting === 'reading') setWaiting(null); }
  else if (msg.type === 'error') {
    setWaiting(null);
    if (p.code === 'forbidden' && /нет героя/i.test(p.message || '') && !(state && state.me && state.me.hero_id)) renderNoHero();
    else { toast(p.message || p.code); if (state) render(); }
  }
  else if (msg.type === 'roll.public') toast(`${p.hero_name}: ${rollSummary(p)}`, 'info', 6000);
  else if (msg.type === 'defense.result') toast(`${p.hero_name}: защита, урон ${p.damage}, осталось ${p.hp} хп`, p.damage ? 'warn' : 'info', 6000);
  else if (msg.type === 'defense.request') toast(`${p.enemy} бьёт по вам: защищайтесь`, 'warn', 6000);
  else if (msg.type === 'gods.hint') toast(`Голос богов: ${p.text}`, 'info', 9000);
  else if (msg.type === 'spirit.whisper') toast(`Дух ${p.hero_name}: ${p.text}`, 'info', 7000);
  else if (msg.type === 'narration.public' && p.kind === 'cutscene') { skipUntil = Date.now() + 25000; render(); }
  else if (msg.type === 'vote.request' && p.kind === 'exit') { exitVote = p; render(); }
  else if (msg.type === 'session.closed') { leaveLocal('Хост закрыл сагу. Можно присоединиться к другой.'); }
  else if (msg.type === 'session.paused') { exitVote = null; toast('Сага сохранена и на паузе', 'info'); }
}

// Выход из саги: на сервере место освобождается (лобби) или героя берёт диктор (игра), на устройстве очищается всё.
function leaveLocal(message) {
  if (socket) { socket.close(); socket = null; }
  tokenStore.del(); sess = null; state = null; exitVote = null; draft = ''; tab = 'loc';
  if (message) toast(message, 'info');
  renderJoin();
}

async function leaveGame() {
  const inGame = state && state.session.status !== 'lobby' && state.session.status !== 'hero_select';
  const ok = await askConfirm(inGame
    ? 'Выйти из игры? Ваш герой останется в саге, его будет вести диктор. Вернуться в эту партию будет нельзя.'
    : 'Выйти из саги? Выбранный герой освободится, и вы сможете присоединиться к другой партии.',
  { yes: 'Выйти', no: 'Остаться' });
  if (!ok) return;
  const code = sess.code, token = sess.token;
  try { await api.post(`/api/sessions/${code}/leave`, { device_token: token }); }
  catch (e) { if (e.status !== 401 && e.status !== 404) { toast(e.message); return; } }   // сессии уже нет: всё равно выходим
  leaveLocal('Вы вышли из саги. Введите код другой партии.');
}

const leaveButton = () => h('button', { class: 'ghost', id: 'btn-leave', text: 'Выйти из игры', onclick: leaveGame });

// ------------------------------------------------- подсказки для новичков
function hintFor() {
  if (!state) return { step: '…', text: 'Подключаемся…', wait: true };
  const st = state.session.status, me = state.me;
  if (st === 'lobby' || st === 'hero_select') {
    if (!me.hero_id) return { step: 'Шаг 1 из 3', text: 'Выберите героя: нажмите «Выбрать героя» на карточке.' };
    if (!me.sworn_oath) return { step: 'Шаг 2 из 3', text: 'Скрепите клятву: держите кнопку ᛟ три секунды, не отпуская.' };
    if (!me.ready) return { step: 'Шаг 3 из 3', text: 'Нажмите «Готов». Хост начнёт сагу на Столе.' };
    const late = (state.lobby.players || []).filter((p) => !p.ready).map((p) => p.player_name);
    return { step: 'Ждём', text: late.length ? `Ещё не готовы: ${late.join(', ')}.` : 'Все готовы. Хост начинает сагу.', wait: true };
  }
  if (st === 'paused') return { step: 'Пауза', text: 'Сага сохранена. Ждём, когда хост продолжит.', wait: true };
  if (st === 'finished') return { step: 'Конец', text: 'Сага окончена.' };
  if (!state.hero) return { step: '!', text: 'К устройству не привязан герой.' };
  if (me.turn_status === 'downed') return { step: 'Беда', text: 'Герой погиб. Союзник рядом может вас воскресить, а пока шепчите подсказки живым.' };
  if (waiting === 'rolling') return { step: 'Бросок', text: 'Кубик брошен. Диктор описывает, что получилось.', wait: true };
  if (waiting === 'reading') return { step: 'Заявка', text: 'Читаю вашу заявку…', wait: true };
  if ((state.consent_requests || []).length) return { step: 'Вас зовут', text: 'Соратник просит о помощи. Ответьте на вкладке «Локация».' };
  if (state.pending_roll) return { step: 'Ваш бросок', text: 'Нажмите большую кнопку «БРОСИТЬ 1d20». Кубик бросит сервер.' };
  const pa = state.pending_action;
  if (pa && pa.status === 'draft') return { step: 'Проверьте', text: 'Это карточка «Я понял так». Верно? Подтвердите или отмените.' };
  return { step: 'Ваш ход', text: `${lastPrompt || 'Твои действия?'} Напишите, что делает герой, или выберите подсказку. Остальные вас не ждут.` };
}

function hintEl() {
  const hint = hintFor();
  const seen = (() => { try { return localStorage.getItem(SEEN_KEY) === '1'; } catch { return true; } })();
  const howto = h('details', { class: 'howto', open: !seen, ontoggle: (e) => { if (!e.target.open) { try { localStorage.setItem(SEEN_KEY, '1'); } catch { /* ничего */ } } } },
    h('summary', { text: 'Как играть' }),
    h('ol', { class: 'small' },
      h('li', { text: 'Напишите своими словами, что делает ваш герой.' }),
      h('li', { text: 'Проверьте карточку «Я понял так» и подтвердите.' }),
      h('li', { text: 'Нажмите «БРОСИТЬ 1d20». Результат сразу меняет мир.' }),
      h('li', { text: 'Не ждите остальных: каждый действует сам. Слушайте Диктора на Столе.' })));
  return h('div', { class: 'hintbox' },
    h('div', { class: 'hint', role: 'status', 'aria-live': 'polite' },
      hint.wait ? h('span', { class: 'spin', 'aria-hidden': 'true' }) : null,
      h('span', { class: 'hint-step', text: hint.step }), h('span', { class: 'hint-text', text: hint.text })),
    howto);
}

function renderLoading(text) {
  clear(app);
  app.append(h('div', { class: 'wrap stack loading', role: 'status' }, h('span', { class: 'spin big', 'aria-hidden': 'true' }), h('p', { class: 'muted', text })));
}

// Нет героя у устройства: понятная плашка вместо пустого или сломанного интерфейса.
function renderNoHero() {
  clear(app);
  const inLobby = state && (state.session.status === 'lobby' || state.session.status === 'hero_select');
  const pick = () => {
    if (state && (state.session.status === 'lobby' || state.session.status === 'hero_select')) { renderHeroSelect(); return; }
    const code = sess ? sess.code : '';
    leaveLocal('В идущей саге героя выбрать нельзя. Введите код и присоединитесь к следующей партии.');
    renderJoin(code);
  };
  app.append(h('div', { class: 'modal-back', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'nohero-title' },
    h('div', { class: 'modal card stack' },
      h('h2', { id: 'nohero-title', text: 'Вы не выбрали персонажа' }),
      h('p', { class: 'muted', text: inLobby ? 'Чтобы играть, выберите одного из готовых героев.'
        : 'Сага уже идёт, а к этому телефону не привязан герой. Выбрать его можно только в лобби, поэтому присоединитесь заново к следующей партии.' }),
      h('button', { class: 'primary', id: 'btn-pick-hero', text: 'Выбрать героя', onclick: pick }),
      leaveButton())));
}

// ---------------------------------------------------------- рендер
// Любой сбой отрисовки не должен оставлять пустой экран: ошибка уходит в журнал сервера, игрок видит плашку.
function render() {
  try { renderScreen(); } catch (e) { diag.report('render', e && e.message, { stack: e && e.stack, status: state && state.session && state.session.status }); diag.fatal(e && e.message); }
}

function renderScreen() {
  if (!state) return;
  const keep = document.activeElement && document.activeElement.id === 'action-input';
  const st = state.session.status;
  const wantCover = st === 'lobby' || st === 'hero_select';
  if (document.body.classList.contains('cover') !== wantCover) document.body.classList.toggle('cover', wantCover);
  if (st === 'lobby' || st === 'hero_select') { if (!state.me.hero_id) renderHeroSelect(); else renderReady(); }
  else if (!state.me.hero_id || !state.hero) renderNoHero();
  else renderPlay();
  if (keep) { const el = document.getElementById('action-input'); if (el) el.focus(); }
}

async function loadHeroes() { if (!heroes) heroes = await api.heroes(); return heroes; }

function statsEl(stats) {
  return h('div', { class: 'stats' }, Object.entries(STAT_NAMES).map(([k, name]) => h('div', { class: 'stat' }, h('b', { text: stats[k] }), h('span', { class: 'muted small', text: name }))));
}

async function renderHeroSelect() {
  const list = await loadHeroes();
  if (!state || state.me.hero_id) return;
  const taken = state.lobby.taken_heroes || {};
  clear(app);
  const box = h('div', { class: 'heroes' });
  for (const hero of list) {
    const by = taken[hero.id];
    box.append(h('div', { class: `card hero-pick${by ? ' taken' : ''}`, 'data-hero': hero.id },
      h('div', { class: 'hero-card' }, avatar(hero.id, hero.name, 56),
        h('div', {}, h('h3', { text: hero.name }), h('div', { class: 'muted', text: hero.title }))),
      statsEl(hero.stats),
      h('div', { class: 'row small', style: 'margin-top:.5em' }, h('span', { class: 'muted', text: 'Хп' }), hpBar(hero.hp, hero.hp_max)),
      h('p', { class: 'small' }, h('b', { text: `Дар «${hero.gift.name}»: ` }), hero.gift.text),
      h('p', { class: 'small' }, h('b', { text: `${hero.action_ability.name}: ` }), hero.action_ability.text),
      h('p', { class: 'small' }, h('b', { text: `⚡ ${hero.minor_ability.name}: ` }), hero.minor_ability.text),
      h('p', { class: 'small muted' }, h('b', { text: `Слабость «${hero.weakness.name}»: ` }), hero.weakness.text),
      h('button', { class: 'primary', 'data-pick': hero.id, text: by ? `Занят: ${by}` : 'Выбрать героя', disabled: !!by, onclick: () => claim(hero.id) })));
  }
  app.append(h('div', { class: 'wrap stack' }, hintEl(), h('h2', { text: 'Выберите героя' }), h('p', { class: 'muted', text: `Игрок: ${state.me.player_name}. Героя выбирают из готовых, создавать не нужно.` }), box, leaveButton()));
}

async function claim(heroId) {
  try { await api.post(`/api/sessions/${sess.code}/claim`, { hero_id: heroId, device_token: sess.token }); }
  catch (e) { toast(e.code === 'hero_taken' ? 'Этого героя уже выбрали' : e.message); }
}

function renderReady() {
  const hero = state.hero;
  clear(app);
  const me = state.me;
  const holdBtn = h('button', { class: 'oath', id: 'oath', 'aria-label': 'Удерживайте 3 секунды, чтобы скрепить клятву' }, h('span', { text: me.sworn_oath ? '✔' : 'ᛟ' }));
  if (!me.sworn_oath) wireHold(holdBtn);
  const settings = state.session.settings;
  const sel = (key, options, current) => h('select', { 'data-setting': key, 'aria-label': key, onchange: (e) => { send('setting.propose', { key, value: e.target.value }); e.target.value = current; } },
    Object.entries(options).map(([v, label]) => h('option', { value: v, selected: v === current, text: label })));
  const votes = (state.votes || []).map((v) => {
    const mine = v.votes[state.me.hero_id];
    return h('div', { class: 'card', 'data-vote': v.id },
      h('div', { text: `Предложено: ${v.key === 'reader_mode' ? 'Чтец' : v.key === 'cruelty' ? 'Жестокость' : 'Эмбиент'} → ${READER[v.value] || CRUELTY[v.value] || v.value}` }),
      h('div', { class: 'muted small', text: v.rule === 'unanimous' ? 'Нужно согласие всех' : 'Решает большинство' }),
      mine === undefined ? h('div', { class: 'row' },
        h('button', { class: 'primary', text: 'Согласен', onclick: () => send('setting.vote', { vote_id: v.id, agree: true }) }),
        h('button', { text: 'Против', onclick: () => send('setting.vote', { vote_id: v.id, agree: false }) })) : h('div', { class: 'chip', text: mine ? 'Вы согласны' : 'Вы против' }));
  });
  app.append(h('div', { class: 'wrap stack' }, hintEl(),
    h('div', { class: 'card hero-card' }, avatar(hero.id, hero.name, 64), h('div', {}, h('h2', { text: hero.name }), h('div', { class: 'muted', text: hero.title }))),
    h('div', { class: 'card' }, statsEl(hero.stats), h('div', { class: 'row', style: 'margin-top:.5em' }, h('span', { class: 'muted', text: 'Хп' }), hpBar(hero.hp, hero.hp_max))),
    h('div', { class: 'card stack' }, h('h3', { text: 'Клятва стола' }),
      h('p', { class: 'small' }, '«Я говорю вслух только то, что услышал бы мой герой. Я не подсказываю тем, кто далеко. Тайны моего героя остаются моими.»'),
      holdBtn, h('div', { class: 'muted small', style: 'text-align:center', text: me.sworn_oath ? 'Клятва скреплена' : 'Удерживайте кнопку 3 секунды' })),
    h('div', { class: 'card stack' }, h('h3', { text: 'Настройки вечера' }),
      h('label', {}, 'Чтец (решает большинство)', sel('reader_mode', READER, settings.reader_mode)),
      h('label', {}, 'Жестокость (нужно согласие всех)', sel('cruelty', CRUELTY, settings.cruelty)),
      h('label', {}, 'Эмбиент и музыка (решает большинство)', sel('ambience', { on: 'Включён', off: 'Выключен' }, settings.ambience)),
      settings.reader_mode === 'volunteers' ? h('button', { text: state.reader && state.reader.is_me ? 'Я больше не хочу читать' : 'Хочу читать вслух', onclick: () => send('reader.volunteer', { on: !(state.reader && state.reader.is_me) }) }) : null),
    ...votes,
    h('button', { class: me.ready ? '' : 'primary', id: 'btn-ready', disabled: !me.sworn_oath, text: me.ready ? 'Я не готов' : 'Готов', onclick: async () => {
      try { await api.post(`/api/sessions/${sess.code}/ready`, { device_token: sess.token, is_ready: !me.ready }); } catch (e) { toast(e.message); }
    } }),
    h('p', { class: 'muted small', text: me.sworn_oath ? 'Ждём, пока все будут готовы. Хост начнёт сагу на Столе.' : 'Сначала скрепите клятву.' }),
    h('button', { class: 'ghost', text: 'Сменить героя', disabled: me.ready, onclick: () => { state.me.hero_id = null; renderHeroSelect(); } }),
    leaveButton()));
}

function wireHold(btn) {
  let raf = 0, start = 0;
  const stop = () => { cancelAnimationFrame(raf); start = 0; btn.style.setProperty('--p', 0); };
  const tick = async () => {
    const p = Math.min(100, ((performance.now() - start) / 3000) * 100);
    btn.style.setProperty('--p', p);
    if (p >= 100) {
      start = 0;
      try { await api.post(`/api/sessions/${sess.code}/oath`, { device_token: sess.token }); } catch (e) { toast(e.message); }
      return;
    }
    raf = requestAnimationFrame(tick);
  };
  const begin = (e) => { if (e.type === 'keydown') e.preventDefault(); if (start) return; start = performance.now(); raf = requestAnimationFrame(tick); };
  btn.addEventListener('pointerdown', begin);                      // без preventDefault: свайп с кнопки прокручивает страницу (pointercancel сбросит удержание)
  btn.addEventListener('contextmenu', (e) => e.preventDefault()); // долгий тап на Android не должен открывать меню
  for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) btn.addEventListener(ev, stop);
  btn.addEventListener('keydown', (e) => { if ((e.key === ' ' || e.key === 'Enter') && !start) begin(e); });
  btn.addEventListener('keyup', stop);
}

// ------------------------------------------------------------- игра
function renderPlay() {
  clear(app);
  const hero = state.hero, me = state.me;
  const turnLabel = { idle: 'свободен', thinking: 'думаешь', action_chosen: 'действие выбрано', awaiting_confirmation: 'готов бросить', in_group_action: 'идёшь с товарищем', downed: 'погиб' }[me.turn_status] || me.turn_status;
  const header = h('div', { class: 'header' }, h('div', { class: 'row' }, avatar(hero.id, hero.name, 44),
    h('div', { class: 'grow' }, h('b', { text: hero.name }), h('div', { class: 'row small' }, hpBar(hero.hp, hero.hp_max), h('span', { class: 'chip', id: 'hp', text: `Хп ${hero.hp}/${hero.hp_max}` }))),
    h('div', { style: 'text-align:right' }, h('div', { class: 'chip', id: 'turn-chip', text: turnLabel }), h('div', { class: 'muted small', text: `Ход ${state.session.round_no}` })),
    h('button', { class: 'ghost', id: 'btn-leave-top', text: 'Выйти', 'aria-label': 'Выйти из игры', onclick: leaveGame })));
  const views = { loc: viewLocation, bag: viewBag, saga: viewSaga, body: viewBody };
  const body = h('div', { class: 'wrap stack' }, hintEl());
  if (state.session.status === 'paused') body.append(h('div', { class: 'banner', style: 'padding:.6em', text: 'Сага на паузе. Ждём Стол.' }));
  body.append(...views[tab]());
  const tabs = h('nav', { class: 'tabs', role: 'tablist' }, [['loc', 'Локация'], ['bag', 'Рюкзак'], ['saga', 'Моя сага'], ['body', 'Тело']].map(([k, label]) =>
    h('button', { class: tab === k ? 'on' : '', role: 'tab', 'data-tab': k, 'aria-selected': tab === k, text: label, onclick: () => { tab = k; render(); } })));
  app.append(header, body, rollDock(), tabs);
}

// Нижняя «зона большого пальца»: контекстная кнопка броска.
function rollDock() {
  const pr = state.pending_roll, pa = state.pending_action;
  const dock = h('div', { class: 'dock', id: 'dock' });
  const pd = state.pending_defense;
  if (pd) {                // фаза защиты: враг бьёт, кнопка бросает защиту, урон виден сразу
    dock.append(h('div', { class: 'dock-info' }, h('b', { text: `${pd.enemy} бьёт по вам` }), h('span', { class: 'muted small', text: pd.count > 1 ? ` · ударов: ${pd.count}` : '' })),
      h('button', { class: 'primary roll', id: 'btn-defend', text: pd.button || 'ЗАЩИТА 1d20', onclick: (e) => { e.currentTarget.disabled = true; send('defense.roll'); } }));
  } else if (pr) {
    dock.append(h('div', { class: 'dock-info' }, h('b', { text: pr.label }), h('span', { class: 'muted small', text: pr.stat ? ` · ${pr.stat}, сложность ${pr.dc}` : '' })),
      h('button', { class: 'primary roll', id: 'btn-roll', text: waiting === 'rolling' ? 'Бросаем…' : (pr.button || 'БРОСИТЬ 1d20'), disabled: waiting === 'rolling', onclick: (e) => { e.currentTarget.disabled = true; setWaiting('rolling'); send('roll.perform', { action_id: pr.action_id }); render(); } }));
  } else if (pa && pa.status === 'draft' && pa.card && pa.card.is_possible && !pa.card.needs_clarification) {
    dock.append(h('div', { class: 'dock-info' }, h('b', { text: pa.card.label }), h('span', { class: 'muted small', text: pa.card.target ? ` · ${pa.card.target}` : '' })),
      h('button', { class: 'primary roll', id: 'btn-dock-confirm', text: 'ДА, ВЕРНО', onclick: () => send('action.confirm', { action_id: pa.id }) }));
  } else if (state.turn && state.turn.declared) {
    dock.append(h('div', { class: 'dock-info', id: 'wait-info' }, h('b', { text: 'Заявка принята' }),
      h('span', { class: 'muted small', text: state.turn.phase === 'parsing' ? ' · диктор разбирает заявки…' : (state.turn.waiting_for.length ? ` · ждём: ${state.turn.waiting_for.join(', ')}` : '') })));
  } else dock.classList.add('hidden');
  return dock;
}

function messageEl(m) {
  return h('div', { class: `msg ${m.kind || 'public'}` }, m.text);
}

function viewLocation() {
  const v = state.view, out = [];
  out.push(h('div', { class: 'card', id: 'view-card' },
    v.image_url ? h('img', { src: v.image_url, alt: v.zone_name, style: 'width:100%;border-radius:8px' }) : null,
    h('h3', { text: v.zone_name }), h('div', { class: 'muted small', text: v.level ? `Вы знаете об этом месте: уровень ${v.level} из 3` : 'Вы осматриваетесь…' })));
  out.push(h('div', { class: 'card' }, h('div', { class: 'row' }, h('b', { text: 'Тебя слышат:' }),
    state.heard_by.length ? state.heard_by.map((x) => h('span', { class: 'chip', text: x.name.split(' ')[0] })) : h('span', { class: 'muted', text: 'никого рядом' }))));
  const foe = state.combat && state.combat.enemy;
  if (foe) {            // враг боя: имя и состояние словами (числа хп врага не показываются)
    out.push(h('div', { class: 'card enemy-card', id: 'enemy-card' }, h('div', { class: 'row' }, h('b', { text: `⚔ ${foe.name}` }),
      foe.hp_pct != null ? hpPct(foe.hp_pct) : null, h('span', { class: 'chip bad', text: foe.condition || foe.status || '' }))));
  }
  // личная карта: имена только у зон, где побывал именно этот герой
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const adj = state.map.adjacency[state.map.current_zone] || [];
  const mine = [{ hero_id: state.hero.id, name: state.hero.name, zone_id: state.map.current_zone },
    ...state.heard_by.map((x) => ({ hero_id: x.hero_id, name: x.name, zone_id: state.map.current_zone }))];
  renderMap(svg, state.map, { currentZone: state.map.current_zone, tokens: mine.slice(0, 3),
    clickable: (z) => adj.includes(z.id) && state.session.status === 'playing',
    onZoneClick: (z) => send('move.step', { target_zone: z.id }) });
  out.push(h('div', { class: 'card' }, h('div', { class: 'muted small', text: 'Нажмите на соседнюю зону, чтобы перейти (шаг бесплатный)' }), h('div', { class: 'map-wrap', style: 'height:230px' }, svg)));
  // известные задачи
  const tasks = h('div', { class: 'stack', id: 'tasks' });
  for (const t of state.tasks) tasks.append(h('div', { class: 'msg', 'data-task': t.id }, h('span', { class: 'badge', text: t.level }), ' ', t.text));
  if (!state.tasks.length) tasks.append(h('div', { class: 'muted', text: 'Вы пока ничего не заметили.' }));
  out.push(h('div', { class: 'card' }, h('h3', { text: 'Что вам известно' }), tasks));
  // лента
  const feed = h('div', { class: 'feed', id: 'feed' }, state.feed.slice(-25).map(messageEl));
  out.push(h('div', { class: 'card' }, h('h3', { text: 'Лента саги' }), feed));
  setTimeout(() => { const f = document.getElementById('feed'); if (f) f.scrollTop = f.scrollHeight; });
  if (state.reader && state.reader.is_me) {
    const last = [...state.feed].reverse().find((m) => m.kind === 'public' || m.kind === 'cutscene');
    out.push(h('div', { class: 'card reader', id: 'reader-block' }, h('div', { class: 'muted small', text: 'Читай вслух' }), last ? last.text : 'Пока читать нечего.'));
  }
  if (Date.now() < skipUntil) out.push(h('button', { text: 'Пропустить кат-сцену', onclick: () => { send('cutscene.skip'); skipUntil = 0; render(); } }));
  for (const c of state.consent_requests) {
    out.push(h('div', { class: 'card recognized', 'data-consent': c.action_id }, h('b', { text: `${c.from_name.split(' ')[0]} зовёт вас` }), h('div', { text: c.intent }),
      h('div', { class: 'row' }, h('button', { class: 'primary', text: 'Присоединиться', onclick: () => send('consent.respond', { action_id: c.action_id, accept: true }) }),
        h('button', { text: 'Отклонить', onclick: () => send('consent.respond', { action_id: c.action_id, accept: false }) }))));
  }
  if (exitVote) out.push(h('div', { class: 'card recognized' }, h('b', { text: 'Сохранить и выйти?' }), h('div', { class: 'small muted', text: 'Нужно согласие всех игроков' }),
    h('div', { class: 'row' }, h('button', { class: 'primary', text: 'Согласен', onclick: () => { send('exit.vote', { agree: true }); exitVote = null; render(); } }),
      h('button', { text: 'Против', onclick: () => { send('exit.vote', { agree: false }); exitVote = null; render(); } }))));
  out.push(...actionBlock());
  return out;
}

function actionBlock() {
  if (state.spirit && state.spirit.is_dead) return spiritBlock();
  const out = [];
  const pa = state.pending_action;
  const declaring = state.session.status === 'playing' && state.can_act !== false;
  if (pa && pa.card) out.push(recognizedCard(pa));
  const input = h('textarea', { id: 'action-input', rows: 2, placeholder: 'Что делает герой?', maxlength: 300, disabled: !declaring, 'aria-label': 'Что делает герой?',
    oninput: (e) => { draft = e.target.value; } });
  input.value = draft;
  const submit = () => { const t = input.value.trim(); if (!t) return; setWaiting('reading'); send('action.submit_text', { raw_text: t }); draft = ''; input.value = ''; render(); };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } });
  const chips = h('div', { class: 'row wrap', id: 'chips' });
  for (const c of state.chips.story) chips.append(h('button', { class: 'chip', 'data-chip': 'story', text: c, onclick: () => { input.value = draft = c; input.focus(); } }));
  if (state.chips.simple) chips.append(h('button', { class: 'chip', 'data-chip': 'simple', text: state.chips.simple, onclick: () => { input.value = draft = state.chips.simple; input.focus(); } }));
  const others = state.lobby.players.filter((p) => p.hero_id && p.hero_id !== state.hero.id);
  out.push(h('div', { class: 'card stack' }, chips, input,
    h('div', { class: 'row wrap' },
      h('button', { class: 'primary grow', id: 'btn-send', text: 'Отправить', disabled: !declaring, onclick: submit }),
      h('button', { id: 'btn-whisper', text: 'Шепнуть', disabled: !declaring, onclick: () => { speakMode = speakMode === 'whisper' ? null : 'whisper'; render(); } }),
      h('button', { id: 'btn-shout', text: 'Окрикнуть', disabled: !declaring, onclick: () => { speakMode = speakMode === 'shout' ? null : 'shout'; render(); } })),
    speakMode ? speakForm(others) : null));
  const lines = state.spirit_lines || [];
  if (lines.length) out.push(h('div', { class: 'card stack', id: 'spirit-lines' }, h('b', { text: 'Духи шепчут' }),
    ...lines.slice(-3).map((l) => h('p', { class: 'small', text: `${l.hero_name}: ${l.text}` }))));
  return out;
}

// Погибший игрок: смотрит и шепчет подсказки живым (до 50 знаков, одна реплика за ход).
function spiritBlock() {
  const sp = state.spirit;
  const input = h('input', { id: 'spirit-input', maxlength: sp.limit, placeholder: `Подсказка живым, до ${sp.limit} знаков`, disabled: !sp.can_whisper, 'aria-label': 'Подсказка духа' });
  const go = () => { const t = input.value.trim(); if (!t) return; send('spirit.whisper', { text: t }); input.value = ''; };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } });
  return [h('div', { class: 'card stack', id: 'spirit-box' }, h('b', { text: 'Вы стали духом' }),
    h('p', { class: 'muted', text: sp.can_whisper ? 'Шепните живым подсказку.' : 'В этот ход вы уже шепнули.' }),
    input, h('button', { class: 'primary', id: 'btn-spirit', text: 'Шепнуть', disabled: !sp.can_whisper, onclick: go }),
    ...(state.spirit_lines || []).map((l) => h('p', { class: 'small', text: `${l.hero_name}: ${l.text}` })))];
}

function speakForm(others) {
  const who = h('select', { id: 'speak-target', 'aria-label': 'Кому' }, others.map((p) => h('option', { value: p.hero_id, text: p.hero_name })));
  const text = h('input', { id: 'speak-text', placeholder: speakMode === 'whisper' ? 'Шёпот (только герои в вашей зоне)' : 'Окрик (бросок Духа)', maxlength: 200 });
  return h('div', { class: 'stack' }, who, text, h('button', { id: 'btn-speak-go', text: speakMode === 'whisper' ? 'Прошептать' : 'Крикнуть', onclick: () => {
    if (!text.value.trim()) return;
    send(speakMode === 'whisper' ? 'whisper.send' : 'shout.send', { target_hero: who.value, content: text.value }); speakMode = null; render();
  } }));
}

function recognizedCard(pa) {
  const c = pa.card;
  const body = h('div', { class: 'card recognized stack', id: 'recognized' }, h('b', { text: 'Я понял так' }));
  if (c.needs_clarification) {
    body.append(h('div', { text: c.clarifying_question }), c.alternative ? h('div', { class: 'muted small', text: `Например: ${c.alternative}` }) : null);
  } else if (!c.is_possible) {
    body.append(h('div', { text: c.rejection_reason }), c.alternative ? h('div', { class: 'muted small', text: `Можно: ${c.alternative}` }) : null);
  } else {
    body.append(h('div', {}, h('b', { text: c.label }), c.target ? ` · ${c.target}` : ''));
    body.append(h('div', { class: 'row wrap' },
      c.no_roll ? h('span', { class: 'chip', text: 'без броска' })
        : h('span', { class: 'chip', text: c.difficulty == null ? (c.stat || 'чистый d20') : `${c.stat}: сложность ${c.difficulty}` }),
      c.mode ? h('span', { class: 'chip ' + (c.mode === 'advantage' ? 'good' : 'warn'), text: MODE_LABELS[c.mode] }) : null,
      ...(c.edge_reasons || []).map((x) => h('span', { class: 'chip muted', text: x })),
      c.target_enemy ? h('span', { class: 'chip warn', text: `цель: ${c.target_enemy.name}` }) : null,
      c.move_to ? h('span', { class: 'chip', text: c.cross_location ? 'переход в другую локацию' : 'шаг в соседнюю зону' }) : null,
      ...c.consent_from.map((x) => h('span', { class: 'chip warn', text: `нужно согласие: ${x.name.split(' ')[0]}` })),
      c.side_action ? h('span', { class: 'chip', text: `${c.side_action.type === 'shout' ? 'окрик' : 'шёпот'} → ${(c.side_action.target_name || '').split(' ')[0]}` }) : null));
  }
  const canConfirm = pa.status === 'draft' && !c.needs_clarification && c.is_possible;
  body.append(h('div', { class: 'row' },
    canConfirm ? h('button', { class: 'primary', id: 'btn-confirm', text: 'Подтвердить', onclick: () => send('action.confirm', { action_id: pa.id }) }) : null,
    pa.status === 'confirmed' ? h('span', { class: 'chip ok', text: 'Подтверждено' }) : null,
    h('button', { id: 'btn-cancel', text: pa.status === 'confirmed' ? 'Отменить' : 'Исправить', onclick: () => send('action.cancel') })));
  return body;
}

function itemLine(it) {
  const bits = [];
  if (it.attack) bits.push(`атака ${it.attack}`);
  if (it.armor === 'heavy') bits.push('тяжёлая броня: помеха на все действия');
  if (it.heal_hp) bits.push(`лечит ${it.heal_hp} хп, но ${it.side_effect}`);
  return h('div', { class: 'slot full', 'data-item': it.name }, h('b', { text: it.name }), bits.length ? h('span', { class: 'muted small', text: ` (${bits.join('; ')})` }) : null);
}

// Рюкзак из двух частей, без лимита слотов: снаряжение героя и находки (найденное и придуманное диктором).
function viewBag() {
  const hero = state.hero;
  const gear = hero.gear && hero.gear.length ? hero.gear.map(itemLine) : [h('div', { class: 'muted', text: 'Снаряжения нет.' })];
  const finds = hero.finds && hero.finds.length ? hero.finds.map(itemLine) : [h('div', { class: 'muted', text: 'Находок пока нет.' })];
  const clues = state.clues.length ? state.clues.map((c) => h('div', { class: 'msg', text: c.text })) : [h('div', { class: 'muted', text: 'Записок и улик пока нет.' })];
  return [h('div', { class: 'card stack', id: 'gear' }, h('h3', { text: 'Снаряжение' }), ...gear,
      h('div', { class: 'muted small', text: `Без оружия атака 8; сейчас ${hero.attack}.` })),
    h('div', { class: 'card stack', id: 'finds' }, h('h3', { text: 'Находки' }), ...finds),
    h('div', { class: 'card stack', id: 'clues' }, h('h3', { text: 'Записки и улики' }), ...clues)];
}

// Четыре способности героя: цена в хп, «раз за сцену», кнопка подставляет название в заявку (сервер всё проверяет).
function abilitiesCard() {
  const hero = state.hero, status = hero.ability_status || {};
  const row = (key, label, ab) => {
    const usable = key in status, err = status[key];
    const note = [ab.cost_hp ? `цена ${ab.cost_hp} хп` : null, ab.once_per ? 'раз за сцену' : null].filter(Boolean).join(', ');
    return h('div', { class: 'stack ability', 'data-ability': key },
      h('div', {}, h('b', { text: `${label} «${ab.name}»` }), note ? h('span', { class: 'muted small', text: ` · ${note}` }) : null),
      h('div', { class: 'small', text: ab.text }),
      usable ? h('button', { class: err ? '' : 'primary', disabled: !!err, 'data-use': key, text: err ? err : 'Применить',
        onclick: () => { draft = ab.name; tab = 'loc'; render(); } }) : null);
  };
  return h('div', { class: 'card stack', id: 'abilities' }, h('h3', { text: 'Способности' }),
    row('gift', 'Дар', hero.gift), row('action_ability', 'Действие', hero.action_ability),
    row('minor_ability', 'Малая', hero.minor_ability), row('weakness', 'Слабость', hero.weakness));
}

function viewSaga() {
  const hero = state.hero, out = [];
  out.push(h('div', { class: 'card stack' }, h('h3', { text: 'Цель' }), h('div', { text: hero.goal.text }),
    h('div', { class: 'stack' }, hero.goal.steps.map((step, i) => h('div', { class: `chip ${i < hero.goal.progress ? 'ok' : ''}`, text: `${i + 1}. ${step}` })))));
  const secret = (label, sec) => h('div', { class: 'card', 'data-secret': label }, h('b', { text: label }), sec.state === 'sealed'
    ? h('div', { class: 'muted', text: '✉ Запечатано. Что-то с тобой не так…' }) : h('div', { text: sec.text }), sec.state === 'known' ? h('div', { class: 'muted small', text: 'Знает: только ты' }) : null);
  out.push(secret('Тайна судьбы', hero.secrets.story), secret('Личная тайна', hero.secrets.personal));
  out.push(abilitiesCard());
  out.push(h('div', { class: 'card stack' }, h('div', { class: 'muted small', text: 'Хотите сменить партию? Герой останется в саге, его поведёт диктор.' }), leaveButton()));
  const journal = h('div', { class: 'stack', id: 'journal' });
  const facts = [...state.tasks.map((t) => ({ id: `task:${t.id}:${t.level}`, text: t.text, level: t.level })), ...state.facts.filter((f) => f.source !== 'whisper' || true).map((f) => ({ id: f.id, text: f.text, level: f.level }))];
  for (const f of facts) {
    journal.append(h('div', { class: 'msg', 'data-fact': f.id }, h('span', { class: 'badge', text: f.level }), ' ', f.text, ' ',
      state.heard_by.length ? h('button', { class: 'chip', text: 'Поделиться', onclick: () => { shareFor = f.id; render(); } }) : null));
  }
  if (!facts.length) journal.append(h('div', { class: 'muted', text: 'Журнал пуст.' }));
  out.push(h('div', { class: 'card stack' }, h('h3', { text: 'Журнал знаний' }), journal,
    h('div', { class: 'muted small', text: 'Поделиться можно только с теми, кто в вашей зоне.' })));
  if (shareFor) out.push(h('div', { class: 'card recognized stack', id: 'share-box' }, h('b', { text: 'С кем поделиться?' }),
    ...state.heard_by.map((x) => h('button', { text: x.name, onclick: () => { send('fact.share', { fact_id: shareFor, recipients: [x.hero_id] }); shareFor = null; render(); } })),
    h('button', { class: 'ghost', text: 'Отмена', onclick: () => { shareFor = null; render(); } })));
  return out;
}

function silhouette(wounds) {
  const hurt = (part, side) => wounds.some((w) => w.body_part === part && (!side || !w.side || w.side === side));
  const cls = (part, side) => `part${hurt(part, side) ? ' hurt' : ''}`;
  return s('svg', { class: 'silhouette', viewBox: '0 0 150 300', role: 'img', 'aria-label': 'Силуэт героя' },
    s('circle', { class: cls('head'), cx: 75, cy: 32, r: 24, 'data-part': 'head' }),
    s('rect', { class: cls('torso'), x: 48, y: 62, width: 54, height: 100, rx: 10, 'data-part': 'torso' }),
    s('rect', { class: cls('arm', 'left'), x: 20, y: 66, width: 22, height: 90, rx: 9, 'data-part': 'arm-left' }),
    s('rect', { class: cls('arm', 'right'), x: 108, y: 66, width: 22, height: 90, rx: 9, 'data-part': 'arm-right' }),
    s('rect', { class: cls('leg'), x: 50, y: 168, width: 22, height: 120, rx: 9, 'data-part': 'leg-left' }),
    s('rect', { class: cls('leg'), x: 78, y: 168, width: 22, height: 120, rx: 9, 'data-part': 'leg-right' }));
}

function viewBody() {
  const hero = state.hero;
  const list = hero.wounds.length
    ? hero.wounds.map((w) => h('div', { class: 'msg private', text: `${BODY[w.body_part]}: ${SEV[w.severity]}${w.bleeding ? ', кровоточит' : ''}` }))
    : [h('div', { class: 'chip ok', text: 'Ранений нет. Вы здоровы.' })];
  return [h('div', { class: 'card stack' }, h('h3', { text: 'Тело' }), silhouette(hero.wounds),
    h('div', { class: 'row' }, h('span', { class: 'muted', text: 'Хп' }), hpBar(hero.hp, hero.hp_max)),
    hero.bleeding ? h('div', { class: 'chip bad', text: `Кровотечение: −${hero.bleeding} хп за действие, пока рану не перевяжут` }) : null, ...list,
    hero.downed ? h('div', { class: 'chip bad', text: 'Вы погибли. Союзник рядом может вас воскресить.' }) : null)];
}

initCover();
boot();


// Экранная клавиатура на iOS/Android: док и вкладки поднимаются над клавиатурой.
// Пишем в стили только при изменении и не чаще раза за кадр: на Android visualViewport сыплет scroll/resize
// при каждом скролле (адресная строка), а лишний пересчёт стилей перезапрашивал фон body.cover.
if (window.visualViewport) {
  let lastKb = -1, scheduled = false;
  const apply = () => {
    scheduled = false;
    const vv = window.visualViewport;
    const kb = Math.round(Math.max(0, window.innerHeight - vv.height - vv.offsetTop));
    if (kb === lastKb) return;
    lastKb = kb;
    document.documentElement.style.setProperty('--kb', `${kb}px`);
    document.documentElement.classList.toggle('kb-open', kb > 80);
  };
  const fit = () => { if (!scheduled) { scheduled = true; requestAnimationFrame(apply); } };
  window.visualViewport.addEventListener('resize', fit);
  window.visualViewport.addEventListener('scroll', fit);
  apply();
}
