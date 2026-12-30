/* 绿幕画面窗口（Electron 子窗口 /wall）的共享状态。
 *
 * 顶栏和「中控台 › 播报操作」各有一个「视频播报 / 停止视频播报」按钮，两边必须看同一份状态，
 * 否则一边写「停止视频播报」另一边还写「视频播报」，主播会以为按钮没生效。
 *
 * 隐藏用 videoWall.set({ visible: false })（= 窗口 hide()）而不是 close()：窗口一销毁，
 * 直播伴侣里那个「窗口捕获」源就掉了，主播回来还得重新选一遍。重新点「视频播报」调
 * open({ focus: false }) 就是把同一个窗口再 show 出来（showInactive，不抢焦点）。
 * 浏览器里没有外壳，退化成 window.open('/wall')，藏不了，按钮就一直是「视频播报」。 */
import { computed, ref } from 'vue';
import { state, toast } from './store.js';
import { api } from './http.js';

/* 画面窗口的开 / 关记一笔到当前直播场次（系统设置 › 直播场次 › 记录）。
 * 没有进行中的场次时后端直接忽略，失败也不打扰主播。 */
function noteSession(action) {
  api('POST', '/sessions/note', { action }).catch(() => {});
}

const wallApi = (typeof window !== 'undefined' && window.electronAPI && window.electronAPI.videoWall) || null;

/* 浏览器源码版：直播窗口是 window.open 出来的弹窗，被别的窗口完全挡住时 Chromium 会把页面标成
 * hidden 并暂停绘制，直播伴侣窗口捕获到的就是旧帧（2026-12-23 用户：「所有素材在直播间显示都有
 * 延迟」）。wall.js 发现被挡住后用 postMessage 报给打开它的主界面，这里提醒主播把窗口露出来。
 * Electron 桌面版没有 window.opener，收不到这条消息；那边靠主进程关掉后台/遮挡节流。
 * 转发 / 发 toast 不参与业务：壁纸窗口状态对象、按钮状态都不改，免得隐藏时把队列误停。 */
let wallCoveredByOther = false;
/* 纯逻辑单独导出（Node 测试直接调）：同源 + 类型对 + 只在 true/false 真的变化时动 */
export function applyWallVisibilityMessage(origin, data, expectedOrigin) {
  const want = String(expectedOrigin || '');
  if (!want || String(origin || '') !== want) return false;
  const d = data || {};
  if (!d || d.type !== 'wall-visibility') return false;
  const hidden = d.hidden === true;
  if (hidden === wallCoveredByOther) return false;
  wallCoveredByOther = hidden;
  if (hidden) {
    toast('直播窗口被其它窗口挡住了：浏览器会暂停被挡窗口的画面刷新，直播伴侣拍到的会是旧画面。把直播窗口露出来（或改用桌面客户端）。', 'warn');
  }
  return true;
}
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  try {
    window.addEventListener('message', (ev) => {
      if (!ev) return;
      applyWallVisibilityMessage(ev.origin, ev.data, window.location.origin);
    });
  } catch (err) { /* 老浏览器不支持 message 监听 */ }
}

/* 用户点过「停止视频播报」就记一笔：不然下一段视频开播时 App.vue 的自动开窗逻辑又把窗口叫回来，
 * 主播点了隐藏却自己弹回来，会以为按钮坏了。窗口真的关掉（Esc / 双击）就清掉这笔。 */
const HIDDEN_FLAG = 'livestream.wallHidden';

/* 外壳回报的窗口状态；「数字人 › 播放器」也读这份（徽标 + 置顶勾选） */
export const wall = ref({ open: false, visible: false, alwaysOnTop: false });
let popup = null;
let timer = 0;
/* 有几个组件在轮询：顶栏常驻 + 中控台进场。谁先卸载都不能把别人的定时器停掉 */
let readers = 0;
let hbTimer = 0;
let hbMisses = 0;
let hbWarned = false;

export const wallShown = computed(() => !!(wall.value.open && wall.value.visible));
/* 视频队列是否真的在跑：窗口开着但视频队列没启动时，按钮仍应写「开始视频播报」 */
export const videoQueueOn = computed(() => !!(state.light && state.light.broadcasting
  && state.light.broadcastMode === 'video'));

function wallFlagSet(on) {
  try { if (on) localStorage.setItem(HIDDEN_FLAG, '1'); else localStorage.removeItem(HIDDEN_FLAG); } catch (err) { /* 隐私模式忽略 */ }
}

async function refreshWall() {
  if (wallApi) {
    try { wall.value = (await wallApi.status()) || wall.value; } catch (err) { /* 外壳没在跑 */ }
    if (!wall.value.open) wallFlagSet(false);
    return;
  }
  wall.value = { ...wall.value, open: !!(popup && !popup.closed && popup.document), visible: !!(popup && !popup.closed) };
  if (!wall.value.open) wallFlagSet(false);
}

/* 窗口尺寸来自配置（cfg.video_sync.window_width / window_height），开窗时一起交给外壳；
 * 主播在「播放器 › 画面宽高」里改完调 applyWallSize() 立刻按新尺寸重设，不用关窗再开。 */
const SIZE_MIN = 240;
const SIZE_MAX = 3840;
function sizeOf(width) {
  const key = width ? 'window_width' : 'window_height';
  /* 数字人开着就用它自己的尺寸（竖屏 720×1280）：同一块钱幕窗口既是视频播放器又是数字人画面，
   * 数字人要竖屏构图，跟着播放器的 720×480 会把人生生压扁。 */
  const dh = (state && state.cfg && state.cfg.digital_human) || {};
  if (dh.enabled) {
    const rawDh = Number(dh[key]);
    if (Number.isFinite(rawDh) && rawDh >= SIZE_MIN) return Math.min(SIZE_MAX, Math.round(rawDh));
  }
  const box = state && state.cfg && state.cfg.video_sync ? state.cfg.video_sync : {};
  const raw = Number(box[key]);
  const fallback = width ? 720 : 480;
  if (!Number.isFinite(raw) || raw < SIZE_MIN) return fallback;
  return Math.min(SIZE_MAX, Math.round(raw));
}
export function wallSize() {
  return { width: sizeOf(true), height: sizeOf(false) };
}

/* 注：数字人管理页右栏那块「数字人画面」预览不再走这里——2026-12 用户要求「右侧数字人用竖屏
 * 显示」，它的 720×1280 直接写死在 DhChannelsView.vue 的 PREVIEW_W / PREVIEW_H 里。 */

/* 浏览器里（没有外壳）没有 setSize 接口，只能 window.open 时带尺寸 / 事后 resizeTo。
 * 注意：Chrome 只允许对「脚本自己开的、且没有多标签」的窗口 resizeTo；被拒就只记下尺寸，
 * 下次开窗口时按这个值开。Electron 版走 video-wall-set → setSize()，是严格按像素的。 */
function popupFeatures(size) {
  const s = size || wallSize();
  return 'width=' + s.width + ',height=' + s.height + ',menubar=no,toolbar=no,location=no,status=no,scrollbars=no,resizable=yes';
}

export async function applyWallSize() {
  const size = wallSize();
  if (wallApi) {
    if (!wall.value.open) return false;
    wall.value = (await wallApi.set(size)) || wall.value;
    return true;
  }
  if (popup && !popup.closed) {
    try { popup.resizeTo(size.width, size.height); } catch (err) { return false; }
    return true;
  }
  return false;
}

/* 打开画面窗口（顶栏「视频播报」、直播间右栏、断线自动开窗都走它）：
 * open 顺手清掉「隐藏」标记，等于主播手动解除隐藏。 */
export async function openWallWindow(opts = {}) {
  wallFlagSet(false);
  if (wallApi) {
    wall.value = (await wallApi.open({ ...wallSize(), ...opts })) || wall.value;
    return true;
  }
  if (popup && !popup.closed) {
    const size = wallSize();
    try { popup.resizeTo(size.width, size.height); } catch (err) { /* 被浏览器拒绝就只聚焦 */ }
    popup.focus();
    return true;
  }
  popup = window.open('/wall', 'livestream-video-wall', popupFeatures());
  await refreshWall();
  if (popup) noteSession('打开视频播报');
  return !!popup;
}

/* 隐藏画面窗口（主播手动收起，2026-12「直播平台」页的「隐藏窗口」按钮用）：
 * hide 而不是 close —— 窗口一销毁，直播伴侣里的「窗口捕获」源就掉了；顺带记一笔 HIDDEN_FLAG，
 * 让自动开窗逻辑知道这是主播手动收起（刷新 / 重启别自己弹回来）。2026-12-25 用户：
 * 窗口的显示 / 隐藏只是显示 / 隐藏，和视频播报状态无关，也不停播报。 */
export async function hideWallWindow() {
  wallFlagSet(true);
  if (wallApi) {
    if (wall.value.open) {
      try { await wallApi.set({ visible: false }); } catch (err) { /* 老外壳没有 set */ }
    }
    try { wall.value = (await wallApi.status()) || wall.value; } catch (err) { /* 忽略 */ }
    return true;
  }
  /* 浏览器里没有 hide，只能把弹窗关掉（下次「显示窗口」重新 open） */
  if (popup && !popup.closed) {
    try { popup.close(); } catch (err) { /* 忽略 */ }
    popup = null;
    await refreshWall();
    return true;
  }
  return false;
}

/* 数字人是 WebRTC 实时流：窗口打开之后才建会话，首帧要等 1~3 秒（图片 / 视频是本地文件，打开就有）。
 * 「直播间」页一进来就把窗口在后台建好（visible:false，不显示），主播点「直播窗口」时直接 show，
 * 看上去就是「一开就有画面」。只在 Electron 外壳里做（浏览器藏不了弹窗）；
 * 正在直播时不做——开播中窗口由主播的「显示窗口 / 隐藏窗口」控制，别偷偷再建一扇隐藏窗。 */
let prewarmTried = false;
export async function prewarmWall() {
  if (!wallApi || prewarmTried) return false;
  /* 数字人没启用 / 正在直播都不预热，但别把「试过一次」钉死：
     用户可能后面才去数字人管理里启用，切回直播间时再试一次。 */
  const dh = (state && state.cfg && state.cfg.digital_human) || {};
  if (dh.enabled !== true) return false;
  if (state.light && state.light.broadcasting) return false;
  prewarmTried = true;
  try {
    const st = await wallApi.status();
    if (st && st.open) return false;
    wall.value = (await wallApi.open({ ...wallSize(), focus: false, visible: false })) || wall.value;
    return true;
  } catch (err) {
    return false;
  }
}

/* P1（2026-12）：数字人预览 / 取景框不再自己建 WebRTC 会话，画面由「直播窗口」推镜像。
 * 进数字人管理点检测 / 启用 / 试一句前调它，保证这个隐藏的 hub 窗口已经开着
 * （DigitalHumanView 的 prewarmWall 只在直播间页触发，没进过直播间时窗口可能还没开）。 */
export async function ensureWallHub() {
  if (!wallApi) return false;
  try {
    const st = await wallApi.status();
    if (st && st.open) { wall.value = st; return true; }
    if (state.light && state.light.broadcasting) return false;
    wall.value = (await wallApi.open({ ...wallSize(), focus: false, visible: false })) || wall.value;
    return !!wall.value.open;
  } catch (err) {
    return false;
  }
}

/* 开音频前调用：视频队列停掉、绿幕窗口藏起来（即使窗口只是手动打开的，也一并收掉） */
export async function stopVideoForAudio() {
  if (videoQueueOn.value) {
    try { await api('POST', '/broadcast/stop'); } catch (err) { /* 已经停了 */ }
  }
  wallFlagSet(true);
  if (wallApi) {
    if (wallShown.value) {
      try { await wallApi.set({ visible: false }); } catch (err) { /* 老外壳 */ }
      try { wall.value = (await wallApi.status()) || wall.value; } catch (err) { /* 忽略 */ }
    }
    return;
  }
  if (popup && !popup.closed) {
    try { popup.close(); } catch (err) { /* 忽略 */ }
    popup = null;
    await refreshWall();
  }
}

/* 画面要不要等一条本机会话：只有本机 WebRTC（一个窗口一条 PeerConnection）是「窗口连上才有
 * session」；MJPEG 由引擎自己渲染一条、云端（Vidu）自己出画面，都不必等。
 * 2026-12-12 用户加了「传输类型」下拉框：同一家服务商可能是 mjpeg 也可能是 webrtc，
 * 所以不能再按 provider 名字硬判（live_talking 也能被选成 MJPEG，直播数字人也能选回 WebRTC）。 */
export function needDigitalSession(st) {
  if (!st || !st.provider) return false;
  if (st.rtc) return false;                                   /* 云端：本地没有会话可等 */
  return String(st.stream || 'webrtc') === 'webrtc';
}

/* 开视频队列前等 LiveTalking 会话：绿幕窗口 WebRTC 连上后后端才会拿到 session。
 * 2026-12 「开始直播」也要用它：勾了启用视频直播且数字人已启用时，先等会话再按视频模式启动。 */
export async function waitDigitalSession(timeoutMs = 12000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await api('GET', '/digital-human');
      const st = (r && r.status) || {};
      if (!needDigitalSession(st)) return true;
      if (st.session) return true;
    } catch (err) { /* 继续等 */ }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}

/* 「开始直播」用：一次查询判断数字人现在能不能出画。ready=能直接按视频起；
 * online=false 表示数字人服务本身没连上（LiveTalking 没启动），等也等不到，别白等 12 秒。 */
export async function digitalSessionState() {
  try {
    const r = await api('GET', '/digital-human');
    const st = (r && r.status) || {};
    if (!needDigitalSession(st)) return { ready: true, online: true };
    return { ready: !!st.session, online: !!st.online };
  } catch (err) {
    return { ready: false, online: false };
  }
}

/* 视频播报期间每 5 秒问一次后端：LiveTalking 会话还在不在。
   会话丢了只提示一次、绝不停播：后端播报队列对缺失会话已经有降级——本机扬声器出声，
   且 20 秒内不再重复等会话（见 broadcast_service._deliver_one 的 DIGITAL_SESSION_RETRY），
   所以前端停播既省不了等待，又会在视频播到一半时把整场队列停掉（2026-12 用户现场：
   关键词连播视频时直播自己停了）。 */
async function heartbeatVideoSession() {
  if (!videoQueueOn.value) {
    hbMisses = 0;
    hbWarned = false;
    return;
  }
  try {
    const r = await api('GET', '/digital-human/heartbeat');
    /* alive === false 才是「会话确实没了」；alive 为 null 是查询超时 / 引擎忙（流式模型
       出画面时很常见），更不能拿它停播（2026-11-29 用户现场） */
    if (!r || r.alive !== false) {
      hbMisses = 0;
      hbWarned = false;
      return;
    }
    hbMisses += 1;
    if (hbMisses >= 2 && !hbWarned) {
      hbWarned = true;
      toast('数字人心跳断开：' + ((r && r.error) || '会话已失效') + '，已改由本机扬声器继续播报', 'warn');
    }
  } catch (err) {
    /* 后端旧版本没有心跳接口 / 临时网络错误：不要因此停真正的播报 */
  }
}

export function startWallPoll() {
  readers += 1;
  if (timer) return;
  refreshWall();
  /* 窗口可能被 Esc / 双击关掉，轮询一下让按钮的文字说实话。
   * 走的是外壳 IPC（不是 HTTP），但也没必要 2 秒一次：3 秒看不出差别，一并省点开销。 */
  timer = window.setInterval(refreshWall, 3000);
  hbTimer = window.setInterval(heartbeatVideoSession, 5000);
}

export function stopWallPoll() {
  readers = Math.max(0, readers - 1);
  if (readers > 0 || !timer) return;
  window.clearInterval(timer);
  timer = 0;
  if (hbTimer) window.clearInterval(hbTimer);
  hbTimer = 0;
  hbMisses = 0;
  hbWarned = false;
}
