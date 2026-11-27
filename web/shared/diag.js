// Диагностика на устройстве: ошибки и «тихие» падения вкладки уходят в консоль сервера (/api/client-log),
// а вместо пустого экрана игрок видит плашку с кнопкой «Обновить».
const ALIVE_KEY = 'saga.alive';

function diagPost(payload) {
  try {
    const body = JSON.stringify(payload);
    if (navigator.sendBeacon && navigator.sendBeacon('/api/client-log', new Blob([body], { type: 'application/json' }))) return;
    fetch('/api/client-log', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, keepalive: true }).catch(() => {});
  } catch { /* журнал не должен ломать игру */ }
}

export function installDiagnostics(tag) {
  const base = () => ({ tag, ua: navigator.userAgent, url: location.pathname + location.search.replace(/token=[^&]*/, 'token=…') });
  const report = (kind, message, extra = {}) => diagPost({ ...base(), kind, message: String(message || '').slice(0, 400), ...extra });
  let shown = 0;
  const fatal = (message) => {
    if (Date.now() - shown < 5000 || typeof document === 'undefined' || !document.body) return;
    shown = Date.now();
    const old = document.getElementById('fatal'); if (old) old.remove();
    const box = document.createElement('div');
    box.id = 'fatal'; box.setAttribute('role', 'alert');
    box.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:200;padding:1em;background:#5a1d1d;color:#fff;font:16px/1.4 system-ui;text-align:center';
    const text = document.createElement('div'); text.textContent = 'Что-то пошло не так на этом экране. ' + String(message || '').slice(0, 120);
    const btn = document.createElement('button'); btn.textContent = 'Обновить'; btn.style.cssText = 'margin-top:.6em;min-height:48px;padding:0 1.4em;font-size:16px';
    btn.addEventListener('click', () => location.reload());
    box.append(text, btn); document.body.append(box);
  };

  // Прошлая страница не выгрузилась штатно (pagehide не сработал): вкладку убили или она упала.
  let prev = null; try { prev = sessionStorage.getItem(ALIVE_KEY); } catch { /* приватный режим */ }
  const nav = (typeof performance !== 'undefined' && performance.getEntriesByType && performance.getEntriesByType('navigation')[0]) || {};
  const mem = typeof navigator.deviceMemory === 'number' ? navigator.deviceMemory : null;
  report(prev === '1' ? 'prev-crash' : 'boot', prev === '1' ? 'прошлая страница оборвалась без pagehide' : 'страница открыта', {
    nav: nav.type || '?', discarded: typeof document !== 'undefined' && document.wasDiscarded === true,
    secure: typeof window !== 'undefined' && window.isSecureContext === true, mem, w: innerWidth, h: innerHeight,
  });
  try { sessionStorage.setItem(ALIVE_KEY, '1'); } catch { /* ничего */ }
  // Android часто не шлёт pagehide, когда вкладку сворачивают и выгружают: это не сбой, поэтому «живость» ведём ещё и по видимости.
  const mark = (v) => { try { sessionStorage.setItem(ALIVE_KEY, v); } catch { /* ничего */ } };
  window.addEventListener('pagehide', () => mark('0'));
  document.addEventListener('visibilitychange', () => mark(document.visibilityState === 'hidden' ? '0' : '1'));

  window.addEventListener('error', (e) => {
    if (!e.error && !e.message) return;                     // ошибки загрузки картинок не считаем
    report('error', e.message, { src: e.filename, line: e.lineno, stack: e.error && e.error.stack });
    fatal(e.message);
  });
  window.addEventListener('unhandledrejection', (e) => {
    const r = e.reason; report('rejection', (r && r.message) || r, { stack: r && r.stack });
  });
  return { report, fatal };
}
