import assert from 'node:assert/strict';
const made = [];
globalThis.Audio = class { constructor(url) { this.url = url; this.paused = true; this.volume = 1; made.push(this); }
  play() { this.paused = false; return Promise.resolve(); } pause() { this.paused = true; } };
const handlers = {};
globalThis.document = { addEventListener: (ev, fn) => { handlers[ev] = fn; } };
const { sound } = await import('../../web/shared/sound.js');

// 1. до первого касания музыка не стартует (политика автозвука)
sound.setMusic({ mode: 'calm', calm: '/c.ogg', battle: '/b.ogg', ambience_url: '/a.ogg', volume: 0.2 });
assert.equal(made.filter((a) => !a.paused).length, 0);
handlers.pointerdown();                                   // касание разблокирует звук
const playing = () => made.filter((a) => !a.paused && /\/(c|b|a)\.ogg/.test(a.url)).map((a) => a.url).sort();
assert.deepEqual(playing(), ['/a.ogg', '/c.ogg']);

// 2. смена режима на боевой: играет battle, calm затухает
sound.setMusic({ mode: 'battle', calm: '/c.ogg', battle: '/b.ogg', ambience_url: '/a.ogg', volume: 0.2 });
assert.ok(playing().includes('/b.ogg'));

// 3. одновременно один голос: новый останавливает предыдущий; музыка приглушается
const v1 = sound.playVoice('/v1.mp3'); v1.play();
const v2 = sound.playVoice('/v2.mp3'); v2.play();
assert.equal(v1.paused, true, 'прежний голос должен быть остановлен');
assert.equal(v2.paused, false);
assert.equal(sound.state.ducked, true);

// 4. после кат-сцены музыка возвращается
sound.stopVoice(); sound.unduck();
assert.equal(sound.state.ducked, false);
assert.equal(sound.state.hasVoice, false);

// 5. выключенный звук не играет голос
sound.setEnabled(false);
assert.equal(sound.playVoice('/v3.mp3'), null);
console.log('SOUND_OK');
