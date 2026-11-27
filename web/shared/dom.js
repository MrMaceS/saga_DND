// Мини-помощники для DOM без зависимостей.
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return el;
}
export const svgNS = 'http://www.w3.org/2000/svg';
export function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(svgNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, v);
  for (const c of children.flat()) if (c) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}
export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
export function toast(message, kind = 'error', ms = 4500) {
  let zone = document.querySelector('.toast-zone');
  if (!zone) { zone = h('div', { class: 'toast-zone', role: 'status', 'aria-live': 'polite' }); document.body.append(zone); }
  const t = h('div', { class: `toast ${kind === 'error' ? '' : 'info'}`, text: message });
  zone.append(t);
  setTimeout(() => t.remove(), ms);
}
// Полоска хп врага: только доля, без чисел (числа хп врага игрокам не показываются).
export function hpPct(pct) {
  const v = Math.max(0, Math.min(100, Number(pct) || 0));
  return h('span', { class: 'hpbar enemy-hp', title: 'Здоровье врага', 'data-pct': v }, h('span', { class: 'hpfill', style: `width:${v}%` }));
}

// Полоска хп героя: заполнена на долю hp/max, число рядом.
export function hpBar(hp, max) {
  const pct = max > 0 ? Math.max(0, Math.min(100, Math.round((hp / max) * 100))) : 0;
  return h('span', { class: 'hpbar', title: `Хп ${hp} из ${max}` },
    h('span', { class: 'hpfill', style: `width:${pct}%` }), h('span', { class: 'hpnum', text: String(hp) }));
}
export const STAT_NAMES = { strength: 'Сила', agility: 'Ловкость', wits: 'Разум', spirit: 'Дух' };
export const OUTCOMES = {
  critical_fail: 'Критический провал', fail: 'Провал', quarter: '¼ ответа', half: '½ ответа',
  three_quarters: '¾ ответа', full: 'Полный ответ',
  // устаревшие исходы боя и лечения (до шага 3)
  fail_with_consequence: 'Провал с последствием', minimal_success: 'Минимальный успех', success: 'Успех',
  great_success: 'Большой успех',
};
export const MODE_LABELS = { advantage: 'с преимуществом', disadvantage: 'с помехой' };

// Итог броска одной строкой: у проверок по шкале это сумма и доля ответа, у боя пока «против сложности».
export function rollSummary(r) {
  const out = OUTCOMES[r.outcome] || r.outcome || '';
  if (r.dc == null) return `${r.total}${r.mode ? ` (${MODE_LABELS[r.mode]})` : ''}: ${out}`;
  return `${r.natural} ${r.modifier >= 0 ? '+' : '−'} ${Math.abs(r.modifier)} против ${r.dc}: ${out}`;
}

export function askConfirm(message, { yes = 'Да', no = 'Отмена', danger = true } = {}) {
  return new Promise((resolve) => {
    const close = (value) => { box.remove(); resolve(value); };
    const box = h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true' },
      h('div', { class: 'card stack' }, h('div', { text: message }),
        h('div', { class: 'row' },
          h('button', { class: danger ? 'primary' : '', id: 'modal-yes', text: yes, onclick: () => close(true) }),
          h('button', { class: 'ghost', id: 'modal-no', text: no, onclick: () => close(false) }))));
    document.body.append(box);
    box.querySelector('#modal-no').focus();
  });
}
