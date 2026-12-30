/* 摄像头 / 投屏：绿幕窗口自己开流（2026-12 用户：「素材」「摄像头 / 投屏素材在直播窗口不上播」）。

为什么流要缓存在这里，而不是每建一个 <video> 就 getUserMedia 一次：
绿幕窗口的 renderScene 会因为**任何**图层变化整块重建 DOM（拖一下素材就算），
每重建一次就申请一次设备，Windows 上第二次经常直接打不开（驱动独占），
最后表现出来就是「编排的时候好好的，一切场景摄像头就黑了」。
所以按「采集参数」缓存 MediaStream：DOM 重建只换 srcObject，设备只开一次。

为什么摄像头由窗口自己开、而不是主界面转发：窗口和主界面是两个渲染进程，共享一路
MediaStream 需要走 WebRTC / 本地 HTTP 转发；直连是零依赖的做法，代价是个别独占驱动
（虚拟摄像头、部分采集卡）会抢不过主界面——打不开时框里给出提示，不当成崩溃。
投屏（screen）在 Electron 里必须有主进程的 setDisplayMediaRequestHandler（main.cjs），
浏览器里则是系统选择器，两边都不用改这里。
 */

export const LIVE_TYPES = ['camera', 'screen'];

/* key = 采集参数指纹：参数没变就复用同一条流（换分辨率 / 换设备才重新申请） */
const streams = new Map();
const pending = new Map();
const failures = new Map();

export function isLiveLayer(layer) {
  return !!layer && LIVE_TYPES.includes(String(layer.type || ''));
}

/* 画面捕捉（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉」）：
 * 全屏 / 窗口要抓哪一路由图层上的 captureMode / captureId / captureDisplay 决定，
 * 指纹必须带上它们，否则主播从「显示器1」换到「显示器2」时窗口还挂着旧那一路。
 * 口径与主界面 lib/canvas.js 的 captureKeyOf 一致（两边各写一份，改的时候一起改）。 */
function screenKeyOf(l) {
  const mode = l.captureMode === 'window' ? 'window'
    : (l.captureMode === 'screen' ? 'screen' : (l.captureMode === 'region' ? 'region' : ''));
  if (!mode) return 'screen';   /* 老「投屏」图层：系统选择器，只有一条 */
  if (mode === 'window') return 'screen|window|' + String(l.captureId || '') + '|' + String(l.captureName || '');
  if (mode === 'region') {
    /* 实时区域捕捉：选区变了就要重开一路（和 lib/canvas.js 的 captureKeyOf 同一份口径）；
       标注也进指纹——换 key 才会重新 attach，新画的一笔立刻能看到 */
    const r = l.captureRect && typeof l.captureRect === 'object' ? l.captureRect : {};
    const q = (v) => String(Math.round(Number(v || 0) * 1000));
    return 'screen|region|' + String(Math.round(Number(l.captureDisplay) || 0))
      + '|' + q(r.x) + ',' + q(r.y) + ',' + q(r.w) + ',' + q(r.h);
  }
  return 'screen|screen|' + String(Math.round(Number(l.captureDisplay) || 0));
}

export function captureKey(layer) {
  const l = layer || {};
  if (String(l.type || '') === 'screen') return screenKeyOf(l);
  const parts = [
    'camera',
    String(l.device || ''),
    Math.max(0, Math.round(Number(l.resW) || 0)),
    Math.max(0, Math.round(Number(l.resH) || 0)),
    Math.max(0, Math.round(Number(l.fps) || 0)),
  ];
  return parts.join('|');
}

/* 图层 → getUserMedia 约束。口径与主界面 canvas.js 的 cameraConstraintsOf 一致：
   全是 ideal 约束，设备不支持就自己协商到最接近的一档，不会打不开。 */
export function constraintsOf(layer) {
  const l = layer || {};
  const video = {};
  if (typeof l.device === 'string' && l.device) video.deviceId = { ideal: l.device };
  const w = Math.round(Number(l.resW) || 0);
  const h = Math.round(Number(l.resH) || 0);
  if (w > 0 && h > 0) {
    video.width = { ideal: w };
    video.height = { ideal: h };
  }
  const fps = Math.round(Number(l.fps) || 0);
  if (fps > 0) video.frameRate = { ideal: fps };
  return video;
}

function devicesOf() {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices) return null;
  return navigator.mediaDevices;
}

/* 区域捕捉：图层上的选区（0~1 相对坐标），脏值返回 null（= 整块屏） */
function regionOf(layer) {
  const l = layer || {};
  if (l.captureMode !== 'region') return null;
  const r = l.captureRect && typeof l.captureRect === 'object' ? l.captureRect : null;
  if (!r) return null;
  const num = (v, d) => (Number.isFinite(Number(v)) ? Number(v) : d);
  const x = Math.min(1, Math.max(0, num(r.x, 0)));
  const y = Math.min(1, Math.max(0, num(r.y, 0)));
  const w = Math.min(1 - x, Math.max(0.005, num(r.w, 0)));
  const h = Math.min(1 - y, Math.max(0.005, num(r.h, 0)));
  if (!(w > 0) || !(h > 0)) return null;
  return { x, y, w, h };
}

/* 把整屏流裁成「只留选区那一块」（2026-12 用户：「不是截图，是截住这块屏幕」）。
 * 口径与主界面 lib/screenCapture.js 的 cropRegionStream 一致（两边各写一份，改的时候一起改）：
 * <video> 接整屏流 → 每帧把选区画进 canvas → canvas.captureStream() 当这一层的流。 */
function cropRegionStream(stream, layer) {
  const rect = regionOf(layer);
  if (!rect || !stream) return stream;
  const track = stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
  if (!track) return stream;
  if (typeof document === 'undefined' || !document.createElement) return stream;
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext ? canvas.getContext('2d') : null;
  if (!ctx) return stream;
  const video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  video.autoplay = true;
  video.srcObject = stream;
  let raf = 0;
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    if (raf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(raf);
    try { video.srcObject = null; } catch (err) { /* 已经清掉 */ }
    try { track.stop(); } catch (err) { /* 已经停了 */ }
  };
  const frame = () => {
    if (stopped) return;
    const vw = Number(video.videoWidth) || 0;
    const vh = Number(video.videoHeight) || 0;
    if (vw > 0 && vh > 0) {
      const sx = Math.round(rect.x * vw);
      const sy = Math.round(rect.y * vh);
      const sw = Math.max(1, Math.round(rect.w * vw));
      const sh = Math.max(1, Math.round(rect.h * vh));
      if (canvas.width !== sw || canvas.height !== sh) {
        canvas.width = sw;
        canvas.height = sh;
      }
      ctx.drawImage(video, sx, sy, sw, sh, 0, 0, sw, sh);
    }
    raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(frame) : 0;
  };
  try {
    const p = video.play ? video.play() : null;
    if (p && p.catch) p.catch(() => {});
  } catch (err) { /* 自动播放被拦：等系统给帧 */ }
  frame();
  const out = canvas.captureStream ? canvas.captureStream(30) : stream;
  const outTrack = out.getVideoTracks ? out.getVideoTracks()[0] : null;
  if (outTrack && outTrack.addEventListener) outTrack.addEventListener('ended', stop);
  if (track.addEventListener) track.addEventListener('ended', stop);
  return out;
}

/* 全屏 / 窗口 / 区域：先告诉主进程「要哪一路」（capture-pick，和主界面同一个 IPC），
 * 紧接着的 getDisplayMedia 才会拿到那个显示器 / 窗口；老「投屏」图层不 pick，走系统选择器。 */
async function openScreen(layer) {
  const l = layer || {};
  const api = (typeof window !== 'undefined' && window.electronAPI && window.electronAPI.capture) || null;
  const mode = l.captureMode === 'window' ? 'window'
    : (l.captureMode === 'screen' || l.captureMode === 'region' ? 'screen' : '');
  if (api && typeof api.pick === 'function' && mode) {
    try {
      await api.pick({
        mode,
        displayId: Math.round(Number(l.captureDisplay) || 0),
        id: String(l.captureId || ''),
        name: String(l.captureName || ''),
        target: 'wall',
      });
    } catch (err) {
      /* 老外壳没有这个口 / IPC 失败：退回系统选择器，别让整层打不开 */
    }
  }
  const md = devicesOf();
  const stream = await md.getDisplayMedia({ video: true, audio: false });
  return cropRegionStream(stream, layer);
}

/* 画面捕捉 / 投屏的人话名字（框里那条失败提示用） */
function whoOf(layer) {
  const l = layer || {};
  if (String(l.type || '') !== 'screen') return '摄像头';
  if (l.captureMode === 'window') return '窗口捕捉';
  if (l.captureMode === 'region') return '区域捕捉';
  if (l.captureMode === 'screen') return '全屏捕捉';
  return '投屏';
}

function labelOf(layer, err) {
  const who = whoOf(layer);
  const name = err && (err.name === 'NotAllowedError' ? '没有授权' : err.name === 'NotFoundError'
    ? '没找到设备' : err.name === 'NotReadableError' ? '设备被其它程序占用'
      : (err.message || String(err)));
  return who + '打不开：' + name;
}

/* 拿一条可用的流（缓存优先）。失败返回 null，并把原因记在 failures 里。 */
export function acquire(layer) {
  const key = captureKey(layer);
  if (streams.has(key)) return Promise.resolve(streams.get(key));
  if (pending.has(key)) return pending.get(key);
  const md = devicesOf();
  if (!md) {
    failures.set(key, '当前环境不支持摄像头 / 投屏（需要桌面客户端）');
    return Promise.resolve(null);
  }
  const want = String((layer || {}).type || '') === 'screen'
    ? openScreen(layer)
    : md.getUserMedia({ video: constraintsOf(layer), audio: false });
  const job = Promise.resolve(want).then((stream) => {
    pending.delete(key);
    /* 设备中途被拔掉 / 投屏被关掉：把缓存清掉，下一轮重建时会重新申请 */
    const track = stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
    if (track && track.addEventListener) {
      track.addEventListener('ended', () => {
        streams.delete(key);
        failures.set(key, whoOf(layer) + '已断开');
      });
    }
    streams.set(key, stream);
    failures.delete(key);
    return stream;
  }).catch((err) => {
    pending.delete(key);
    const msg = labelOf(layer, err);
    failures.set(key, msg);
    if (typeof console !== 'undefined' && console.warn) console.warn('[wall] ' + msg);
    return null;
  });
  pending.set(key, job);
  return job;
}

/* 把流挂到 <video> 上。现在拿不到就等 Promise——DOM 已经建好了，流到了直接换 srcObject，不用重建。 */
export function attach(videoEl, layer, onError) {
  if (!videoEl) return Promise.resolve(null);
  const key = captureKey(layer);
  videoEl.dataset.liveKey = key;
  return acquire(layer).then((stream) => {
    if (!stream) {
      if (typeof onError === 'function') onError(failures.get(key) || '设备打不开');
      return null;
    }
    /* 这一层已经被下一次重建换掉了：别把流挂到废弃的节点上 */
    if (videoEl.dataset.liveKey !== key) return stream;
    try {
      videoEl.srcObject = stream;
      const p = videoEl.play ? videoEl.play() : null;
      if (p && p.catch) p.catch(() => {});
    } catch (err) {
      if (typeof onError === 'function') onError('画面挂不上去：' + (err && err.message ? err.message : err));
      return stream;
    }
    return stream;
  });
}

export function lastError(layer) {
  return failures.get(captureKey(layer)) || '';
}

/* 释放某条流（图层被删掉时；不用它也行——窗口关掉进程就没了） */
export function release(layer) {
  const key = captureKey(layer);
  const stream = streams.get(key);
  if (!stream) return false;
  try {
    (stream.getTracks ? stream.getTracks() : []).forEach((t) => t.stop());
  } catch (err) { /* 已经停了 */ }
  streams.delete(key);
  return true;
}

/* 释放「这一轮已经不需要」的流：图层被删掉 / 换了设备 / 换了场景都会走到这里。
 * 以前只在注释里写着「不用它也行」——于是摄像头指示灯一直亮、投屏一直在编码，
 * 主播把素材删了设备也停不下来。pending 里还在申请的不动（它 resolve 之后落进
 * streams，下一轮 releaseStale 会顺手收掉）。 */
export function releaseStale(keepKeys) {
  const keep = new Set(keepKeys || []);
  let stopped = 0;
  streams.forEach((stream, key) => {
    if (keep.has(key)) return;
    try {
      (stream.getTracks ? stream.getTracks() : []).forEach((t) => t.stop());
    } catch (err) { /* 已经停了 */ }
    streams.delete(key);
    stopped += 1;
  });
  return stopped;
}

export function releaseAll() {
  streams.forEach((stream) => {
    try {
      (stream.getTracks ? stream.getTracks() : []).forEach((t) => t.stop());
    } catch (err) { /* 已经停了 */ }
  });
  streams.clear();
  pending.clear();
}
