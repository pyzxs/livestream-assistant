/* 画面捕捉（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉，下面包括全屏（第2张图设置），
 * 窗口（第3张图），截屏（截取屏幕某个区域）」）。
 *
 * 这一个模块是「抓屏幕」的唯一出口，画布预览（MtCanvasStage）、绿幕窗口
 * （wall_page/media-source.js）和两个设置弹窗都走它，别在各自的地方再拼一套：
 *   全屏 / 窗口  真流，getDisplayMedia 开；Electron 里先告诉主进程「要哪一路」
 *                （capture-pick），主进程的 setDisplayMediaRequestHandler 才会把那个源给它——
 *                浏览器没有这个接口，退化成系统选择器（主播自己选一块屏幕 / 一个窗口）。
 *   截屏         一张静态图：Electron 由主进程用 desktopCapturer 拍一张（capture-screenshot），
 *                浏览器里退化成 getDisplayMedia 取一帧。框完区域当图片素材上传（MtSnipDialog）。
 *
 * 诚实边界：
 *   · 显示器列表来自 Electron 的 screen.getAllDisplays()。浏览器里只能拿到「当前这块屏」
 *     （window.screen），列不出多屏——界面上如实写。
 *   · 窗口列表来自 desktopCapturer（Electron）。浏览器没有枚举窗口的接口，只能交给系统选择器。
 *   · 「显示鼠标 / 3D 游戏兼容性 / 兼容性捕获」是 Windows 采集器（直播伴侣 / OBS）的开关，
 *     Chromium 的屏幕采集没有对应接口，弹窗里这三项置灰并注明（不摆假开关）。
 *   · 绿幕窗口是另一个渲染进程，拿不到主界面的 MediaStream，所以它按图层里的
 *     captureMode / captureId / captureDisplay 自己再开一路（同一套 pick）。
 */
import { captureKeyOf } from './canvas.js';

/* 有没有主进程那套采集接口（Electron 外壳里才有） */
export function isDesktopCapture() {
  return typeof window !== 'undefined' && !!(window.electronAPI && window.electronAPI.capture);
}

function capApi() {
  return isDesktopCapture() ? window.electronAPI.capture : null;
}

/* 现在在哪个渲染进程里要流：绿幕窗口（/wall）和主界面（/）各开各的，
   主进程按这个分发 capture-pick，两边同时要流时不会串源。 */
export function captureTarget() {
  try {
    const p = String((typeof location !== 'undefined' && location.pathname) || '');
    return p === '/wall' || p.indexOf('/wall?') === 0 ? 'wall' : 'app';
  } catch (err) {
    return 'app';
  }
}

/* 显示器列表：[{ id, label, width, height, scaleFactor, primary }]。
 * 浏览器兜底只给一条「当前屏幕」，宽高按 devicePixelRatio 折成物理像素
 * （window.screen 给的是 CSS 像素，截图是物理像素，两者差着缩放比）。 */
export async function listDisplays() {
  const api = capApi();
  if (api && typeof api.displays === 'function') {
    try {
      const list = await api.displays();
      if (Array.isArray(list) && list.length) {
        return list.map((d) => ({
          id: Math.round(Number(d && d.id) || 0),
          label: String((d && d.label) || ''),
          width: Math.max(1, Math.round(Number(d && d.width) || 0)),
          height: Math.max(1, Math.round(Number(d && d.height) || 0)),
          scaleFactor: Number((d && d.scaleFactor) || 1) || 1,
          primary: !!(d && d.primary),
        }));
      }
    } catch (err) {
      /* 拿不到就按浏览器兜底，别让弹窗打不开 */
    }
  }
  const s = (typeof window !== 'undefined' && window.screen) || {};
  const dpr = (typeof window !== 'undefined' && Number(window.devicePixelRatio)) || 1;
  return [{
    id: 0,
    label: '',
    width: Math.max(1, Math.round((Number(s.width) || 1920) * dpr)),
    height: Math.max(1, Math.round((Number(s.height) || 1080) * dpr)),
    scaleFactor: dpr,
    primary: true,
  }];
}

/* 开着的窗口：[{ id, name }]。浏览器里恒为空（没有枚举窗口的接口）。 */
export async function listWindows() {
  const api = capApi();
  if (!api || typeof api.windows !== 'function') return [];
  try {
    const list = await api.windows();
    return (Array.isArray(list) ? list : [])
      .map((w) => ({ id: String((w && w.id) || ''), name: String((w && w.name) || '').trim() }))
      .filter((w) => w.id && w.name)
      .slice(0, 80);
  } catch (err) {
    return [];
  }
}

/* 显示器的显示名（弹窗里那一行「显示器1 3840×2160」的左边一半） */
export function displayLabelOf(display, index) {
  const d = display || {};
  const nm = String(d.label || '').trim();
  const n = (Number(index) || 0) + 1;
  return nm && nm !== 'Display 1' ? '显示器' + n + '（' + nm + '）' : '显示器' + n;
}

/* 告诉主进程「下一次 getDisplayMedia 要哪一路」。浏览器里是空操作。
 * pick 形状：{ mode:'screen'|'window', displayId, id, name, target:'app'|'wall' }。 */
export async function pickCaptureSource(layer) {
  const api = capApi();
  if (!api || typeof api.pick !== 'function') return false;
  const l = layer || {};
  const mode = l.captureMode === 'window' ? 'window'
    : (l.captureMode === 'screen' || l.captureMode === 'region' ? 'screen' : '');
  if (!mode) return false;
  try {
    return await api.pick({
      mode,
      displayId: Math.round(Number(l.captureDisplay) || 0),
      id: String(l.captureId || ''),
      name: String(l.captureName || ''),
      target: captureTarget(),
    });
  } catch (err) {
    return false;
  }
}

/* 区域捕捉：图层上的选区（0~1 相对坐标），脏值返回 null（= 整块屏） */
export function regionOf(layer) {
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
 * 做法：<video> 接整屏流 → 每帧把选区画进 canvas → canvas.captureStream() 当这一层的流。
 * 不用 track.cropTo：它只对「自捕捉 / 标签页」稳，显示器采集在 Electron 上不一定有；
 * canvas 这条路 Chromium 一定有，代价是每帧一次 drawImage（区域一般不大，够用）。
 * 源结束（主播在系统里停止共享）时把裁好的流也停掉，别留一个冻住的画面。 */
export function cropRegionStream(stream, layer) {
  const rect = regionOf(layer);
  if (!rect || !stream) return stream;
  const track = stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
  if (!track) return stream;
  const doc = typeof document !== 'undefined' ? document : null;
  if (!doc || !doc.createElement) return stream;
  const canvas = doc.createElement('canvas');
  const ctx = canvas.getContext ? canvas.getContext('2d') : null;
  if (!ctx) return stream;
  const video = doc.createElement('video');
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

/* 开一路屏幕 / 窗口的流（画面捕捉图层的真流，画布预览与绿幕窗口共用这一段）。
 * 老「投屏」图层（没有 captureMode）不 pick，主进程退回系统选择器 / 主屏；
 * 区域捕捉（region）抓的是整块显示器，再按选区裁流。 */
export async function openCaptureStream(layer) {
  const md = typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
  if (!md || typeof md.getDisplayMedia !== 'function') {
    throw new Error('当前环境不支持屏幕捕捉（需要桌面客户端，浏览器里要 https 或本机地址）');
  }
  await pickCaptureSource(layer);
  const stream = await md.getDisplayMedia({ video: true, audio: false });
  return cropRegionStream(stream, layer);
}

/* 屏幕快照（截屏用）：返回 { dataUrl, width, height }，宽高是物理像素。
 * Electron 走主进程的 desktopCapturer（不用授权、不弹选择器）；浏览器里取一帧屏幕流。 */
export async function snapshotDisplay(display) {
  const api = capApi();
  const d = display || {};
  const wantW = Math.max(1, Math.round(Number(d.width) || 0));
  const wantH = Math.max(1, Math.round(Number(d.height) || 0));
  if (api && typeof api.screenshot === 'function') {
    const shot = await api.screenshot({
      displayId: Math.round(Number(d.id) || 0),
      width: wantW,
      height: wantH,
      target: captureTarget(),
    });
    if (shot && shot.dataUrl) {
      return {
        dataUrl: String(shot.dataUrl),
        width: Math.max(1, Math.round(Number(shot.width) || wantW || 1)),
        height: Math.max(1, Math.round(Number(shot.height) || wantH || 1)),
      };
    }
    throw new Error('没拍到画面：可能是采集被系统拦住了');
  }
  /* 浏览器：借用一路屏幕流抓第一帧（会弹一次系统选择器） */
  const stream = await openCaptureStream({ captureMode: 'screen', captureDisplay: Number(d.id) || 0 });
  try {
    const v = document.createElement('video');
    v.muted = true;
    v.playsInline = true;
    v.srcObject = stream;
    if (v.play) await v.play();
    /* 等首帧：刚挂上 srcObject 时 videoWidth 还是 0 */
    for (let i = 0; i < 20; i += 1) {
      if (Number(v.videoWidth) > 0 && Number(v.videoHeight) > 0) break;
      await new Promise((r) => setTimeout(r, 50));
    }
    const w = Math.max(1, Math.round(Number(v.videoWidth) || wantW || 1));
    const h = Math.max(1, Math.round(Number(v.videoHeight) || wantH || 1));
    const c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    const ctx = c.getContext('2d');
    if (!ctx) throw new Error('浏览器没有 canvas 2d 上下文，截不了屏');
    ctx.drawImage(v, 0, 0, w, h);
    return { dataUrl: c.toDataURL('image/png'), width: w, height: h };
  } finally {
    try { stream.getTracks().forEach((t) => t.stop()); } catch (err) { /* 已经停了 */ }
  }
}

/* dataURL → Blob（不依赖 canvas.toBlob：jsdom 里没有它，老 Electron 也可能缺） */
function blobFromDataUrl(url) {
  const m = /^data:([^;,]*)(;base64)?,([\s\S]*)$/.exec(String(url || ''));
  if (!m) throw new Error('截图数据不对（不是 dataURL）');
  let bin = '';
  try {
    bin = m[2] ? atob(m[3]) : decodeURIComponent(m[3]);
  } catch (err) {
    throw new Error('截图数据坏了：' + (err && err.message ? err.message : err));
  }
  const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) buf[i] = bin.charCodeAt(i);
  return new Blob([buf], { type: m[1] || 'image/png' });
}

/* ───────── 屏幕区域选择（桌面外壳的覆盖层，2026-12 用户：「不是截图，是截住这块屏幕」）─────────
 * 主进程先把本程序的窗口藏起来，再盖一层**全透明**的窗口，主播框一块屏幕；
 * 点「完成」后返回这块显示器的相对坐标（0~1）和 displayId，调用方据此加一层
 * captureMode='region' 的 screen 图层（实时抓这块屏幕，不是静态图）。
 * 取消（Esc / 右键）返回 null；打不开抛错。浏览器里没有这套接口，canNativeSnip() 为假，
 * 调用方退回 MtSnipDialog（浏览器只能做静态截图）。 */
export function canNativeSnip() {
  return typeof window !== 'undefined'
    && !!(window.electronAPI && window.electronAPI.snip && typeof window.electronAPI.snip.start === 'function');
}

export async function snipWithOverlay(opts) {
  if (!canNativeSnip()) return null;
  const o = opts && typeof opts === 'object' ? opts : {};
  const res = await window.electronAPI.snip.start({ displayId: Math.round(Number(o.displayId) || 0) });
  const r = res && typeof res === 'object' ? res : {};
  if (r.ok === true && r.rect) {
    return {
      displayId: Math.round(Number(r.displayId) || 0),
      rect: r.rect,
      /* 选区压到直播窗口上时主进程会把它挪开（wallMoved），挪不开就报 wallOverlap 让主播自己挪 */
      wallMoved: !!r.wallMoved,
      wallOverlap: !!r.wallOverlap,
    };
  }
  if (r.ok === false && !r.canceled && r.error) throw new Error(String(r.error));
  return null;
}

/* 截屏文件名：截屏-20261212-154501.png（不带路径，上传接口只收名字） */
export function snipFileName(date) {
  const d = date instanceof Date ? date : new Date();
  const p = (n) => String(n).padStart(2, '0');
  return '截屏-' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '-' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds()) + '.png';
}

/* 按选区裁图：rect 是**素材像素**（和 shot.width/height 同一坐标系），返回可直接上传的 File。
 * 选区夹在画面内、至少 2×2（拖一下手抖也不至于得到一个 0 宽的文件）。 */
export async function cropToFile(shot, rect, name) {
  const s = shot || {};
  const dataUrl = String(s.dataUrl || '');
  if (!dataUrl) throw new Error('还没有截到画面');
  const W = Math.max(1, Math.round(Number(s.width) || 0));
  const H = Math.max(1, Math.round(Number(s.height) || 0));
  const r = rect || {};
  const x = Math.max(0, Math.min(W - 2, Math.round(Number(r.x) || 0)));
  const y = Math.max(0, Math.min(H - 2, Math.round(Number(r.y) || 0)));
  const w = Math.max(2, Math.min(W - x, Math.round(Number(r.w) || W)));
  const h = Math.max(2, Math.min(H - y, Math.round(Number(r.h) || H)));
  const img = await loadImage(dataUrl);
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const ctx = c.getContext('2d');
  if (!ctx) throw new Error('浏览器没有 canvas 2d 上下文，截不了屏');
  ctx.drawImage(img, x, y, w, h, 0, 0, w, h);
  const blob = blobFromDataUrl(c.toDataURL('image/png'));
  return new File([blob], String(name || snipFileName()), { type: 'image/png' });
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('截图打不开（数据坏了）'));
    img.src = src;
  });
}

/* 采集指纹（测试与调用方直接看这一步，口径在 canvas.js 的 captureKeyOf） */
export { captureKeyOf };
