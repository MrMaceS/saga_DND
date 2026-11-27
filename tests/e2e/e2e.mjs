// Сквозная проверка фронтенда в jsdom против живого сервера: Стол и два телефона проходят вечер Free-Flow до второго такта (без кнопки «Закончить ход»).
import { JSDOM, VirtualConsole } from 'jsdom';
import { bundle } from './bundle.mjs';

const BASE = process.env.BASE || 'http://127.0.0.1:8765';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const failures = [];
const check = (cond, msg) => { if (!cond) { failures.push(msg); console.log('  ✗', msg); } else console.log('  ✓', msg); };

async function open(page, query = '') {
  const url = `${BASE}/web/${page}/${query}`;
  const html = await (await fetch(url)).text();
  const errors = [];
  const vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(String(e.stack || e)));
  vc.on('error', (m) => errors.push(String(m)));
  const dom = new JSDOM(html, { url, runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: vc });
  const w = dom.window;
  w.fetch = (u, o) => fetch(new URL(u, url), o);
  w.addEventListener('error', (e) => errors.push(String(e.message)));
  w.addEventListener('unhandledrejection', (e) => errors.push('promise: ' + String(e.reason)));
  // jsdom не умеет проигрывать звук и видео: имитируем и записываем, что и когда играло
  w.__audio = { active: 0, max: 0, played: [] };
  const proto = w.HTMLMediaElement.prototype;
  proto.play = function () {
    const audio = this.tagName === 'AUDIO' && /\/audio\/cutscenes\//.test(this.src);   // считаем только голос кат-сцен, музыка и эмбиент играют параллельно
    this.__on = true;
    if (audio) { w.__audio.active++; w.__audio.max = Math.max(w.__audio.max, w.__audio.active); w.__audio.played.push(this.src); }
    setTimeout(() => this.dispatchEvent(new w.Event('playing')), 20);
    if (audio) setTimeout(() => { if (this.__on) { this.__on = false; w.__audio.active--; this.dispatchEvent(new w.Event('ended')); } }, 400);
    return Promise.resolve();
  };
  proto.pause = function () { if (this.__on && this.tagName === 'AUDIO') { this.__on = false; w.__audio.active--; } this.__on = false; };
  w.eval(bundle(page));
  w.__titles = [];
  if (page === 'table') {
    new w.MutationObserver(() => {
      const t = w.document.querySelector('#overlay[data-kind="cutscene"] .fg .muted');
      const title = t && t.textContent;
      if (title && w.__titles[w.__titles.length - 1] !== title) w.__titles.push(title);
    }).observe(w.document.getElementById('overlay'), { childList: true, subtree: true, attributes: true });
  }
  return { w, d: w.document, errors, q: (s) => w.document.querySelector(s), qa: (s) => [...w.document.querySelectorAll(s)] };
}
async function waitFor(fn, what, ms = 8000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { try { const v = fn(); if (v) return v; } catch { /* ждём */ } await sleep(60); }
  throw new Error('не дождались: ' + what);
}
const type = (w, el, value) => { el.value = value; el.dispatchEvent(new w.Event('input', { bubbles: true })); };
const text = (el) => (el ? el.textContent.replace(/\s+/g, ' ').trim() : '');

async function main() {
  console.log('Стол: создание саги');
  const T = await open('table');
  await waitFor(() => T.q('#btn-new'), 'кнопка «Новая сага»');
  T.q('#btn-new').click();
  await waitFor(() => T.q('#btn-create'), 'форма создания');
  check(T.qa('.story').length === 5, 'на экране 5 историй');
  check(T.qa('.story.off').length === 4, 'недоступные истории отключены, а не подсунуты');
  type(T.w, T.q('#saga-name'), 'Ночь у Хладмарка');
  T.q('#btn-create').click();
  const code = await waitFor(() => text(T.q('#join-code')).length === 8 && text(T.q('#join-code')), 'код приглашения');
  check(/^[A-Z2-9]{8}$/.test(code), `код приглашения из 8 символов: ${code}`);
  check(text(T.q('#join-url')).includes(`/web/hand/?code=${code}`), 'адрес для телефонов показан');

  console.log('Телефоны: вход и выбор героя');
  const A = await open('hand', `?code=${code}`);
  const E = await open('hand', `?code=${code}`);
  for (const [P, name] of [[A, 'Анна'], [E, 'Борис']]) {
    await waitFor(() => P.q('#btn-join'), 'форма входа');
    check(P.q('#code').value === code, `код подставлен из ссылки (${name})`);
    type(P.w, P.q('#player-name'), name);
    P.q('#btn-join').click();
  }
  await waitFor(() => A.qa('.hero-pick').length === 11, 'каталог из 11 героев (GET /api/heroes)');
  check(A.qa('.hero-pick').length === 11, 'у игрока 11 карточек героев из API');
  check(text(A.q('[data-hero="eirik"]')).includes('Кузнец'), 'Эйрик показан кузнецом (данные с сервера, не хардкод)');
  A.q('[data-pick="astrid"]').click();
  await waitFor(() => A.q('#oath'), 'экран клятвы у Анны');
  await waitFor(() => E.q('[data-hero="astrid"] button[disabled]'), 'у Бориса герой Астрид занят');
  check(text(E.q('[data-hero="astrid"] button')).includes('Анна'), 'занятый герой подписан именем игрока');
  E.q('[data-pick="eirik"]').click();
  await waitFor(() => E.q('#oath'), 'экран клятвы у Бориса');
  check(A.q('#btn-ready').disabled, '«Готов» заблокирован до клятвы');

  console.log('Выход из лобби: герой освобождается');
  const V = await open('hand', `?code=${code}`);
  await waitFor(() => V.q('#btn-join'), 'вход третьего игрока');
  type(V.w, V.q('#player-name'), 'Вера');
  V.q('#btn-join').click();
  await waitFor(() => V.q('[data-pick="sigrid"]'), 'выбор героя у Веры');
  V.q('[data-pick="sigrid"]').click();
  await waitFor(() => V.q('#btn-leave'), 'у Веры есть кнопка «Выйти из игры»');
  const lobby = async () => (await (await fetch(`${BASE}/api/sessions/${code}`)).json()).lobby;
  await waitFor(async () => false || (await lobby()).taken_heroes.sigrid === 'Вера', 'Сигрид занята Верой').catch(() => {});
  check((await lobby()).taken_heroes.sigrid === 'Вера', 'сервер видит, что Сигрид занята Верой');
  V.q('#btn-leave').click();
  await waitFor(() => V.q('#modal-yes'), 'подтверждение выхода');
  V.q('#modal-yes').click();
  await waitFor(() => V.q('#btn-join'), 'Вера вернулась на экран входа');
  check(V.w.localStorage.getItem('saga.hand') === null, 'после выхода токен на устройстве очищен');
  await sleep(300);
  const after = await lobby();
  check(!('sigrid' in after.taken_heroes) && after.players.length === 2, 'после выхода Веры герой Сигрид свободен, игроков снова двое');
  V.w.close();

  console.log('Клятва стола (удержание 3 секунды)');
  for (const P of [A, E]) P.q('#oath').dispatchEvent(new P.w.Event('pointerdown', { bubbles: true, cancelable: true }));
  await sleep(1200);
  for (const P of [A, E]) P.q('#oath').dispatchEvent(new P.w.Event('pointerup', { bubbles: true }));
  check(!text(A.q('#oath')).includes('✔'), 'если отпустить раньше 3 секунд, клятва не скрепляется');
  for (const P of [A, E]) P.q('#oath').dispatchEvent(new P.w.Event('pointerdown', { bubbles: true, cancelable: true }));
  await waitFor(() => text(A.q('#oath')).includes('✔') && text(E.q('#oath')).includes('✔'), 'клятва скреплена', 6000);
  check(true, 'клятва скреплена после удержания');
  A.q('#btn-ready').click(); E.q('#btn-ready').click();
  await waitFor(() => !T.q('#btn-start').disabled, 'Стол разрешил старт');
  check(T.qa('.player').length >= 2 && text(T.q('.players')).includes('Астрид'), 'на Столе видны игроки и их герои');

  console.log('Игра: карта, часы, бросок без барьера');
  // Кубики сервера подменяем (DEV=1), иначе 5% «натуральных единиц» делали проверку «нет ранений» случайной
  await fetch(`${BASE}/api/dev/dice`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values: Array(30).fill(15) }) });
  T.q('#btn-start').click();
  await waitFor(() => T.q('#focus-map svg .zone'), 'карта на Столе');
  await waitFor(() => T.qa('#clocks .clock').length === 3, 'три безымянных часа на Столе');
  const names = T.qa('.zone.known text').map((x) => text(x));
  check(names.length === 1 && names[0] === 'Пирс', `на карте имя только у посещённой зоны: ${names}`);
  check(T.qa('.zone.unknown text').every((x) => text(x) === '?'), 'неизвестные зоны нарисованы как «?»');
  check(T.qa('#clocks .clock .name').every((x) => !/Якорь|Третий|Тени/.test(text(x))), 'угрозы без разведки не названы');
  check(!/\d\/\d/.test(text(T.q('#clocks'))), 'у неразведанных часов нет цифр');
  await waitFor(() => A.q('#view-card') && A.q('#action-input'), 'экран игры у Анны');
  check(A.qa('.tabs button').length === 4, 'четыре вкладки телефона');
  check(A.qa('#chips button').length >= 2, 'подсказки под вводом есть');
  check(!A.qa('#chips button').some((b) => /каюта|мачта|трюм/i.test(text(b)) && /Проверить трюм/.test(text(b))), 'нет подсказок-кнопок с названиями зон');
  check(text(A.q('#tasks')).includes('В трюме кто-то есть'), 'известная задача появилась из рассказа диктора');
  const mapZones = A.qa('svg.map .zone');
  check(mapZones.length >= 2, 'личная карта нарисована по данным сервера');

  type(A.w, A.q('#action-input'), 'Осматриваю палубу в поисках ценного');
  A.q('#btn-send').click();
  await waitFor(() => A.q('#btn-confirm'), 'карточка «Я понял так»');
  check(/Разум|Сила|Ловкость|Дух|d20|преимуществ|помех/.test(text(A.q('#recognized'))), 'в карточке видна проверка и её режим');
  A.q('#btn-confirm').click();
  await waitFor(() => A.q('#recognized .chip.ok'), 'заявка подтверждена');
  check(!A.q('#btn-end') && !text(A.q('body')).includes('Закончить ход'), 'кнопки «Закончить ход» нет');
  await waitFor(() => A.q('#wait-info'), 'у Анны «Заявка принята» и ожидание остальных');
  check(text(A.q('#wait-info')).includes('Эйрик'), 'Анне сказано, что ход ждёт Эйрика');
  check(text(T.q('.player[data-hero="astrid"]')).includes('написал действие'), 'Стол показывает «написал действие» у Астрид');
  check(!A.q('#btn-roll'), 'кубики не бросают, пока не заявились все');
  check(T.q('.btn-skip[data-hero="eirik"]') && !T.q('.btn-skip[data-hero="astrid"]'), 'хост может пропустить только молчащего Эйрика');
  type(E.w, E.q('#action-input'), 'Готовлю похлёбку из ремня');
  E.q('#btn-send').click();
  await waitFor(() => E.q('#btn-confirm'), 'карточка у Бориса');
  E.q('#btn-confirm').click();
  await waitFor(() => A.q('#btn-roll'), 'кнопка «БРОСИТЬ 1d20» после заявок всех');
  check(/БРОСИТЬ 1d20/.test(text(A.q('#btn-roll'))), 'на кнопке написано «БРОСИТЬ 1d20»');
  check(text(T.q('.player[data-hero="astrid"]')).includes('бросает кубик'), 'Стол показывает «бросает кубик» у Астрид');
  check(T.q('#round') && text(T.q('#round')) === 'Ход 1', 'пока не бросили все, ход не закрыт');
  A.q('#btn-roll').click();
  await waitFor(() => E.q('#btn-roll'), 'кнопка броска у Бориса');
  check(text(T.q('#round')) === 'Ход 1', 'Анна бросила, Борис ещё нет: исходов нет');
  E.q('#btn-roll').click();
  await waitFor(() => text(T.q('#round')) === 'Ход 2', 'второй ход на Столе после бросков обоих', 12000);
  await waitFor(() => text(A.q('.header')).includes('Ход 2'), 'второй ход у игрока');
  check(T.q('#overlay').dataset.kind !== undefined, 'оверлей кат-сцены/кубика отрабатывает');
  await waitFor(() => T.qa('.zone.known').length >= 2, 'на карте появилась зона «Палуба»', 6000);
  check(T.qa('.zone.known text').map(text).includes('Палуба'), 'Палуба получила имя после посещения');
  check(!E.qa('svg.map .zone.known text').map(text).includes('Палуба'), 'у Бориса личная карта не раскрыла «Палуба»');
  check(text(T.q('#narration')).length > 10, 'на Столе есть рассказ диктора');
  await waitFor(() => T.qa('#clocks .clock').length === 3, 'часы остались на Столе');
  A.q('[data-tab="bag"]').click();
  check(A.qa('#gear .slot').length >= 1 && A.q('#finds') && /топор \(атака 20\)/.test(text(A.q('#gear'))) && !/4 слота/.test(text(A.q('body'))), 'рюкзак из двух частей: снаряжение с числом атаки и находки, без лимита слотов');
  A.q('[data-tab="saga"]').click();
  check(text(A.q('[data-secret="Тайна судьбы"]')).includes('Запечатано'), 'сюжетная тайна запечатана');
  A.q('[data-tab="body"]').click();
  check(text(A.q('.card')).includes('Ранений нет'), 'на старте у героя нет ранений');
  E.q('[data-tab="bag"]').click();
  check(!text(E.q('#clues')).includes('Не открывайте'), 'находки Астрид не видны Борису');

  console.log('Кат-сцены идут по очереди');
  await waitFor(() => T.w.__titles.length >= 2, 'две кат-сцены подряд', 90000);
  check(T.w.__titles[0] === 'Пролог' && T.w.__titles[1] === 'Корабль у пирса', `порядок: ${T.w.__titles.slice(0, 3).join(' → ')}`);
  check(T.w.__audio.max <= 1, `звук никогда не накладывается (одновременно играло: ${T.w.__audio.max})`);

  console.log('Выход посреди игры');
  A.q('#btn-leave-top').click();
  await waitFor(() => A.q('#modal-yes'), 'подтверждение выхода в игре');
  check(text(A.q('.modal')).includes('диктор'), 'в предупреждении сказано, что героя поведёт диктор');
  A.q('#modal-yes').click();
  await waitFor(() => A.q('#btn-join'), 'Анна вернулась на экран входа');
  await waitFor(() => /ушёл/.test(text(T.q('.player[data-hero="astrid"]'))), 'Стол показывает, что героя ведёт диктор');
  E.q('[data-tab="loc"]').click();
  await waitFor(() => E.q('#action-input'), 'у Бориса снова вкладка «Локация»');
  type(E.w, E.q('#action-input'), 'Готовлю похлёбку из ремня');
  E.q('#btn-send').click();
  await waitFor(() => E.q('#btn-confirm'), 'карточка у Бориса');
  E.q('#btn-confirm').click();
  await waitFor(() => E.q('#btn-roll'), 'кнопка броска у Бориса');
  E.q('#btn-roll').click();
  await waitFor(() => text(T.q('#round')) === 'Ход 3', 'ход идёт дальше без ушедшего игрока', 12000);
  const other = await (await fetch(`${BASE}/api/sessions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Другая партия', story_id: 'ship_without_crew', player_count: 3 }) })).json();
  type(A.w, A.q('#code'), other.join_code); type(A.w, A.q('#player-name'), 'Анна');
  A.q('#btn-join').click();
  await waitFor(() => A.qa('.hero-pick').length === 11, 'Анна присоединилась к другой партии');
  check(true, 'после выхода игрок присоединяется к другой партии');
  A.w.close();

  console.log('Хост отменяет сагу');
  const T2 = await open('table');
  await waitFor(() => T2.q('#btn-new'), 'второй Стол');
  T2.q('#btn-new').click();
  await waitFor(() => T2.q('#btn-create'), 'форма второго Стола');
  T2.q('#btn-create').click();
  const code2 = await waitFor(() => text(T2.q('#join-code')).length === 8 && text(T2.q('#join-code')), 'код второй саги');
  const H = await open('hand', `?code=${code2}`);
  await waitFor(() => H.q('#btn-join'), 'вход на вторую сагу');
  type(H.w, H.q('#player-name'), 'Гость'); H.q('#btn-join').click();
  await waitFor(() => H.qa('.hero-pick').length === 11, 'гость в лобби второй саги');
  T2.q('#btn-cancel-saga').click();
  await waitFor(() => T2.q('#modal-yes'), 'подтверждение удаления');
  T2.q('#modal-yes').click();
  await waitFor(() => T2.q('#btn-new'), 'Стол вернулся в меню');
  await waitFor(() => H.q('#btn-join'), 'телефон гостя вернулся на экран входа');
  check((await fetch(`${BASE}/api/sessions/${code2}`)).status === 404, 'закрытая сага удалена из базы');
  T2.w.close(); H.w.close();

  for (const [name, P] of [['Стол', T], ['Анна', A], ['Борис', E]]) {
    check(P.errors.length === 0, `нет ошибок JavaScript у «${name}»` + (P.errors.length ? ': ' + P.errors[0].slice(0, 300) : ''));
  }
  for (const P of [T, A, E]) P.w.close();
}

main().then(() => { console.log(failures.length ? `\nПровалено проверок: ${failures.length}` : '\nВсе проверки фронтенда пройдены'); process.exit(failures.length ? 1 : 0); })
  .catch((e) => { console.error('\nСбой сценария:', e.message); process.exit(2); });
