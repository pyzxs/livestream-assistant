/* 直播窗口数字人的 PCM 音频播放（从 wall.js 拆出；2026-12）。
   MJPEG 只有画面没有音轨，声音走 /api/digital-human/stream.pcm 的 16k/16bit 单声道 PCM；
   用 WebAudio 按时间轴排程，并用 localStorage 抢占全机唯一出声权（双声护栏）。 */
export function createDhAudio(deps) {
  var PREVIEW = !!deps.preview;
  var PREVIEW_SOUND = !!deps.previewSound;
  var DH_LAYER = !!deps.layer;
  var ONLY_DH = !!deps.only;
  var DH_MUTE = !!deps.dhMute;
  var dhStreamProvider = deps.provider;
  var wallLog = deps.log;

  /* ── 谁可以出声：全机只有一个页面（2026-12-12 双声现场）────────────────────
     MJPEG 的音频是独立 PCM 流，不像 WebRTC 那样天然只有一条。而 wall.js 里
     PREVIEW_SOUND 这条老规则对**任何 iframe** 都为真（window.parent !== window，
     当年是为了让数字人管理的预览 iframe 能听见），于是直播间画布里的取景框 iframe
     也去放 PCM，和绿幕窗口 / 数字人管理预览叠在一起 → 用户听到「双声」。
     两条护栏：
       1. 画布那一层（layer=1）和 only=dh 的构图页**永远不出声**——它们只负责画像素；
       2. 其余页面用 localStorage 抢一个「出声权」，同一时刻只有一个页面在放，
          优先级：绿幕窗口(3) > 数字人管理预览 sound=1(2) > 其它(1)；
          持有者每 2 秒续一次，超过 6 秒没续就当作它没了。 */
  var DH_AUDIO = { ctx: null, next: 0, ctrl: null, on: false, bytes: 0, fail: 0, beat: null };
  var DH_AUDIO_ID = 'a' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  var DH_AUDIO_LEASE = 'livestream.dh.audio.owner';
  var DH_AUDIO_LEASE_MS = 6000;

  function dhAudioPrio() {
    if (!PREVIEW) return 3;                                  /* 绿幕窗口：上播的声音 */
    if (PREVIEW_SOUND && !DH_LAYER && !ONLY_DH) return 2;     /* 数字人管理「试一句」 */
    return 0;                                                /* 其余预览/取景框：不出声 */
  }

  function dhAudioClaim() {
    var prio = dhAudioPrio();
    if (prio <= 0) return false;
    var now = Date.now();
    var cur = null;
    try { cur = JSON.parse(window.localStorage.getItem(DH_AUDIO_LEASE) || 'null'); } catch (e) { cur = null; }
    if (cur && cur.id === DH_AUDIO_ID) {
      try { window.localStorage.setItem(DH_AUDIO_LEASE, JSON.stringify({ id: DH_AUDIO_ID, prio: prio, ts: now })); } catch (e) {}
      return true;
    }
    var stale = !cur || !cur.id || (now - Number(cur.ts || 0)) > DH_AUDIO_LEASE_MS;
    if (stale || Number(cur.prio || 0) < prio) {
      try { window.localStorage.setItem(DH_AUDIO_LEASE, JSON.stringify({ id: DH_AUDIO_ID, prio: prio, ts: now })); } catch (e) {}
      return true;
    }
    return false;
  }

  function dhAudioRelease() {
    try {
      var cur = JSON.parse(window.localStorage.getItem(DH_AUDIO_LEASE) || 'null');
      if (cur && cur.id === DH_AUDIO_ID) window.localStorage.removeItem(DH_AUDIO_LEASE);
    } catch (e) {}
  }

  function dhAudioWanted() {
    if (!deps.mjpeg()) return false;
    if (DH_LAYER || ONLY_DH) return false;      /* 画布取景框只画像素，不出声 */
    if (DH_MUTE || deps.hudMuted() || deps.wallHidden()) return false;
    if (dhAudioPrio() <= 0) return false;
    return typeof window.AudioContext !== 'undefined' || typeof window.webkitAudioContext !== 'undefined';
  }

  function dhAudioStop() {
    DH_AUDIO.on = false;
    if (DH_AUDIO.beat) { clearInterval(DH_AUDIO.beat); DH_AUDIO.beat = null; }
    if (DH_AUDIO.ctrl) { try { DH_AUDIO.ctrl.abort(); } catch (e) {} DH_AUDIO.ctrl = null; }
  }

  function dhAudioStart() {
    if (DH_AUDIO.on || !dhAudioWanted()) return;
    /* 全机只允许一个页面出声：抢不到就不放（见上面 dhAudioClaim 的说明） */
    if (!dhAudioClaim()) return;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!DH_AUDIO.ctx) {
      try { DH_AUDIO.ctx = new Ctx({ sampleRate: 16000 }); } catch (e) { try { DH_AUDIO.ctx = new Ctx(); } catch (e2) { return; } }
    }
    var ctx = DH_AUDIO.ctx;
    if (ctx.state === 'suspended') { var p = ctx.resume(); if (p && p.catch) p.catch(function () {}); }
    DH_AUDIO.on = true;
    DH_AUDIO.next = 0;
    var ctrl = new AbortController();
    DH_AUDIO.ctrl = ctrl;

    fetch('/api/digital-human/stream.pcm?provider=' + encodeURIComponent(dhStreamProvider()),
          { signal: ctrl.signal, cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) throw new Error('pcm ' + res.status);
        var reader = res.body.getReader();
        var carry = new Uint8Array(0);
        function pump() {
          return reader.read().then(function (r) {
            if (r.done) return;
            var chunk = r.value;
            var buf = new Uint8Array(carry.length + chunk.length);
            buf.set(carry); buf.set(chunk, carry.length);
            var even = buf.length & ~1;
            carry = buf.slice(even);
            if (even > 0) {
              DH_AUDIO.bytes += even;
              var samples = even >> 1;
              var view = new DataView(buf.buffer, buf.byteOffset, even);
              var f32 = new Float32Array(samples);
              for (var i = 0; i < samples; i++) f32[i] = view.getInt16(i * 2, true) / 32768;
              var ab = ctx.createBuffer(1, samples, 16000);
              ab.copyToChannel(f32, 0);
              var src = ctx.createBufferSource();
              src.buffer = ab;
              src.connect(ctx.destination);
              var now = ctx.currentTime;
              /* 抖动缓冲：落后太多就重新对齐，别让延迟越积越大 */
              if (DH_AUDIO.next < now + 0.12) DH_AUDIO.next = now + 0.25;
              src.start(DH_AUDIO.next);
              DH_AUDIO.next += samples / 16000;
            }
            return pump();
          });
        }
        return pump();
      })
      .catch(function (e) {
        if (String(e && e.name) === 'AbortError') return;
        DH_AUDIO.fail += 1;
        DH_AUDIO.on = false;
        /* 引擎在预热 / 刚重启：2 秒后重试，别把页面拖死 */
        setTimeout(function () { if (dhAudioWanted()) dhAudioStart(); }, 2000);
      });
  }

  function syncDhAudio() {
    if (dhAudioWanted()) {
      dhAudioStart();
      /* 心跳：每 2 秒续一次出声权；被更高优先级抢走（或它先开了）就立刻停 */
      if (DH_AUDIO.on && !DH_AUDIO.beat) {
        DH_AUDIO.beat = setInterval(function () {
          if (!dhAudioWanted()) { dhAudioStop(); dhAudioRelease(); return; }
          if (!dhAudioClaim()) { dhAudioStop(); }
        }, 2000);
      }
      return;
    }
    dhAudioStop();
    dhAudioRelease();
  }

  /* 别的页面抢了出声权 / 让出来：立刻跟着停或起（跨窗口共用 localStorage） */
  try {
    window.addEventListener('storage', function (e) {
      if (e && e.key === DH_AUDIO_LEASE) syncDhAudio();
    });
  } catch (e) {}
  /* 关页面时把出声权让出来，别让下一个页面等 6 秒 */
  window.addEventListener('pagehide', function () { dhAudioStop(); dhAudioRelease(); });
  window.addEventListener('beforeunload', function () { dhAudioStop(); dhAudioRelease(); });

  return {
    state: DH_AUDIO,
    prio: dhAudioPrio,
    wanted: dhAudioWanted,
    stop: dhAudioStop,
    release: dhAudioRelease,
    start: dhAudioStart,
    sync: syncDhAudio
  };
}
