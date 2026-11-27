// Своя стартовая картинка assets/ui/cover.webp необязательна. Раньше CSS просил её всегда, и при её отсутствии браузер
// слал 404 на каждый пересчёт стилей (на Android до 15–20 раз за экран). Теперь наличие файла проверяется один раз
// по манифесту ассетов, а CSS без файла ссылается только на существующий кадр пролога.
export async function initCover() {
  try {
    const r = await fetch('/api/assets/manifest');
    if (!r.ok) return;
    const { files = [] } = await r.json();
    if (files.includes('ui/cover.webp')) document.documentElement.style.setProperty('--cover-custom', "url('/assets/ui/cover.webp')");
  } catch { /* без сети остаётся кадр пролога */ }
}
