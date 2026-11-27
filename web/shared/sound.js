// Звук Стола: фоновая музыка (спокойная/боевая), эмбиент и ЕДИНЫЙ голос кат-сцены.
// - одновременно звучит только один голос: новый останавливает предыдущий;
// - во время голоса музыка и эмбиент приглушаются (duck) и возвращаются (unduck) плавно;
// - браузеры запрещают автозвук: всё стартует после первого касания/клика (unlock).
const FADE_MS = 60;
const STEP = 0.06;
const DUCK_FACTOR = 0.22;

class Track {
  constructor(url, loop = true) {
    this.url = url; this.loop = loop; this.audio = null; this.level = 0; this.target = 0;
  }
  ensure() {
    if (!this.audio && typeof Audio !== 'undefined' && this.url) {
      this.audio = new Audio(this.url);
      this.audio.loop = this.loop; this.audio.preload = 'auto'; this.audio.volume = 0;
    }
    return this.audio;
  }
  setTarget(v) { this.target = Math.max(0, Math.min(1, v)); }
  tick() {
    const a = this.audio;
    if (!a) return;
    if (this.level < this.target) this.level = Math.min(this.target, this.level + STEP);
    else if (this.level > this.target) this.level = Math.max(this.target, this.level - STEP);
    try { a.volume = this.level; } catch { /* громкость недоступна */ }
    if (this.level === 0 && this.target === 0 && !a.paused) { try { a.pause(); } catch { /* уже остановлен */ } }
  }
  start() {
    const a = this.ensure();
    if (a && a.paused) { try { const p = a.play(); if (p && p.catch) p.catch(() => { this.blocked = true; }); } catch { this.blocked = true; } }
  }
}

export const sound = (() => {
  let enabled = true, unlocked = false, ducked = false, voice = null, music = null;
  const tracks = new Map();           // url -> Track
  let want = { calm: null, battle: null, ambience: null, volume: 0.22, mode: 'calm' };
  let timer = null;

  const track = (url) => { if (!url) return null; if (!tracks.has(url)) tracks.set(url, new Track(url)); return tracks.get(url); };
  const factor = () => (ducked ? DUCK_FACTOR : 1);

  function apply() {
    const wanted = new Map();
    if (enabled) {
      const main = want.mode === 'battle' ? want.battle : want.calm;
      if (main) wanted.set(main, want.volume * factor());
      if (want.ambience) wanted.set(want.ambience, want.volume * 0.7 * factor());
    }
    for (const [url, t] of tracks) {
      t.setTarget(wanted.get(url) || 0);
    }
    for (const [url, vol] of wanted) {
      const t = track(url);
      t.setTarget(vol);
      if (unlocked) t.start();
    }
    if (!timer) {
      timer = setInterval(() => { tracks.forEach((t) => t.tick()); }, FADE_MS);
      if (timer && typeof timer.unref === 'function') timer.unref();   // в Node (тесты) таймер не держит процесс
    }
  }

  function unlock() {
    if (unlocked) return;
    unlocked = true;
    apply();
  }
  if (typeof document !== 'undefined') {
    for (const ev of ['pointerdown', 'keydown', 'touchstart']) document.addEventListener(ev, unlock, { once: false, passive: true });
  }

  return {
    /** state.music со Стола: { mode, calm, battle, ambience_url, volume } */
    setMusic(m) {
      if (!m) return;
      music = m;
      want = { calm: m.calm, battle: m.battle, ambience: m.ambience_url, volume: m.volume ?? 0.22, mode: m.mode || 'calm' };
      apply();
    },
    setEnabled(on) { enabled = !!on; if (!enabled) this.stopVoice(); apply(); },
    duck() { ducked = true; apply(); },
    unduck() { ducked = false; apply(); },
    /** Голос кат-сцены: предыдущий гарантированно останавливается. Возвращает Audio. */
    playVoice(url) {
      this.stopVoice();
      if (!enabled || typeof Audio === 'undefined') return null;
      voice = new Audio(url);
      this.duck();
      return voice;
    },
    stopVoice() {
      if (voice) { try { voice.pause(); voice.src = ''; } catch { /* уже остановлен */ } voice = null; }
    },
    get state() { return { enabled, unlocked, ducked, mode: want.mode, hasVoice: !!voice, music }; },
  };
})();
