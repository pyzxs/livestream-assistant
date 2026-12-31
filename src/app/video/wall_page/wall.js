/* 画布 / 挂件 / 编辑器预览共用的显隐判定（stage-model.js）：ES module 直接引，
   不再有「先加载全局变量」的时序问题。 */
import { avatarView, fillAlphaHoles, idleView, keySolid } from '/wall-static/stage-model.js';
/* 素材效果（滤镜 / 画质 / 美颜 / 蒙版 / 入场转场）的表和算法与主界面预览共用同一份：
   以前窗口和预览各写一套，预览里能看到的滤镜、蒙版到了窗口就没了（用户报「和右侧不一致」）。 */
import { filterCssOf as fxFilter, maskStyleOf as fxMask } from '/wall-static/fx-model.js';
import {
  attach as attachLive, isLiveLayer, captureKey as liveKeyOf,
  releaseStale as releaseStaleLive, releaseAll as releaseAllLive,
} from '/wall-static/media-source.js';
/* 浏览器里的窗口比例锁（纯数学）：Chrome 会把
   1080x1920 的弹窗高度夹到屏幕可用高，舞台 contain 之后两侧就露底色——见 relockViewport()。 */
import { lockViewport } from '/wall-static/viewport-fit.js';
/* 悬浮工具栏的纯逻辑（第几场 / 上一场是谁 / 标签写什么） */
import { sceneList, activeIndex, stepIndex, sceneLabel } from '/wall-static/hud-model.js';
/* 悬浮工具栏「显示比率」滑条（窗口大小按基准尺寸等比缩放） */
import { DISPLAY_RATIOS, DISPLAY_DEFAULT, displaySize, ratioIndexOf, displayLabel } from '/wall-static/hud-display.js';
import { createWallHud } from '/wall-static/wall-hud.js';
import { createStreamOverlay } from '/wall-static/stream-overlay.js';
import { createDhAudio } from '/wall-static/dh-audio.js';
import { clampPlayVolume, videoGainOf } from '/wall-static/play-volume.js';
import { createCueTimeline } from '/wall-static/cue-timeline.js';
import { swapSlotMedia, animateSlotIn, mediaKey } from '/wall-static/slot-transitions.js';

(function () {
  'use strict';
  /* ── 中控台「音频效果控制 › 播放音量」总管视频声音 ─────────────────────────
     队列视频 / 画布视频素材都按 wall_state.playVolume（audio.effects.volume，0~2.0）缩放；
     数字人自己的口播 / 缓存片不在这里（见 apply 里的 dhClip / dhVideo 两处例外）。
     <video>.volume 上限是 1，1.1 这种倍率直接写 volume 会被截平：超过 1 时改走
     WebAudio GainNode（元素音量固定为 1，增益节点再乘倍率）。一个页面只建一个
     AudioContext；每条视频元素只建一次 MediaElementSource（重复 create 会抛异常）。 */
  var playVolume = 1;
  var playCtx = null;
  function playAudioCtx() {
    if (playCtx) return playCtx;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    try { playCtx = new Ctx(); } catch (e) { playCtx = null; return null; }
    if (playCtx.state === 'suspended') {
      /* 浏览器里没有用户手势时 AudioContext 起不来。这时绝对不能把 <video> 接进 GainNode：
         MediaElementSource 一旦建上，元素的声音就只走这条挂起的通道，等于整段静音。
         先只写 element.volume（≤1），等上下文真 running 了再补上增益（见 applyPendingVideoGains）。 */
      try { var p = playCtx.resume(); if (p && p.catch) p.catch(function () {}); } catch (e) {}
      try {
        playCtx.addEventListener('statechange', function () {
          if (playCtx && playCtx.state === 'running') applyPendingVideoGains();
        });
      } catch (e2) {}
    }
    return playCtx;
  }
  function resumePlayAudio() {
    if (playCtx && playCtx.state === 'suspended') {
      try { var p = playCtx.resume(); if (p && p.catch) p.catch(function () {}); } catch (e) {}
    }
  }
  /* 上下文被用户手势唤醒后，把因为「还没 running」先按 ≤1 放的视频补成真正的倍率 */
  function applyPendingVideoGains() {
    if (!playCtx || playCtx.state !== 'running') return;
    var list = wallVideos();
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (!el || typeof el.__livestreamPendingGain !== 'number') continue;
      setVideoGain(el, el.__livestreamPendingGain);
    }
  }
  function setVideoGain(el, gain) {
    if (!el) return;
    var want = Number(gain);
    if (!isFinite(want)) want = 1;
    want = Math.max(0, Math.min(2, want));
    var graph = el.__livestreamGain;
    /* 没建过音频图且不超过 1：直接写 element.volume，最稳（不依赖 AudioContext 状态） */
    if (!graph && want <= 1) {
      el.__livestreamPendingGain = null;
      try { el.volume = want; } catch (e) {}
      return;
    }
    if (!graph) {
      var ctx = playAudioCtx();
      if (!ctx || ctx.state !== 'running') {
        /* 上下文还没醒来：先保底按 ≤1 放，别把它接成静音源；醒来后由 statechange 补增益 */
        try { el.volume = Math.min(1, want); } catch (e2) {}
        el.__livestreamPendingGain = want;
        return;
      }
      try {
        var src = ctx.createMediaElementSource(el);
        var node = ctx.createGain();
        src.connect(node);
        node.connect(ctx.destination);
        graph = el.__livestreamGain = { ctx: ctx, src: src, gain: node };
      } catch (e3) {
        try { el.volume = Math.min(1, want); } catch (e4) {}
        return;
      }
    }
    el.__livestreamPendingGain = null;
    try { el.volume = 1; } catch (e5) {}
    try { graph.gain.gain.value = want; } catch (e6) {}
    if (graph.ctx.state === 'suspended') resumePlayAudio();
  }
  try {
    /* 浏览器直接打开 /wall 时，点一下窗口（任何按键 / 鼠标）就把 AudioContext 唤醒 */
    document.addEventListener('pointerdown', resumePlayAudio, true);
    document.addEventListener('keydown', resumePlayAudio, true);
  } catch (e) {}
  /* 2026-11-28 用户：直播挂件窗口只能开一个——第二个打不开（自己开标签页也不许）。
     用 localStorage 心跳识别「还有没有别人在跑」：活着就只显示一句提示、不再播放，
     关掉前一个之后刷新即可接管。预览 iframe（?preview=1）不参与占位。 */
  (function wallSingleton() {
    if (/[?&]preview=1/.test(location.search)) return;
    var KEY = 'livestream.wall.owner';
    var me = Math.random().toString(36).slice(2);
    var other = null;
    try { other = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { other = null; }
    var alive = !!(other && other.id && other.id !== me && (Date.now() - (other.ts || 0)) < 6000);
    if (alive) {
      document.body.innerHTML =
        '<div style="position:fixed;inset:0;display:flex;align-items:center;justify-content:center;' +
        'flex-direction:column;gap:10px;background:#111;color:#eee;font:15px/1.7 system-ui;text-align:center;padding:24px">' +
        '<div style="font-size:18px;font-weight:600">直播挂件窗口只能开一个</div>' +
        '<div style="color:#aaa">已经有一个挂件窗口在运行，请关掉那个再刷新本页。</div></div>';
      throw new Error('wall-already-open');
    }
    function beat() {
      try { localStorage.setItem(KEY, JSON.stringify({ id: me, ts: Date.now() })); } catch (e) {}
    }
    beat();
    setInterval(beat, 2000);
    window.addEventListener('beforeunload', function () {
      try { localStorage.removeItem(KEY); } catch (e) {}
    });
  })();

  /* 2026-12 视频背景：静音循环铺满窗口，只在 backgroundMode = video 时显示 */
  var bgVideoEl = document.getElementById('bgv');
  var bgVideoCur = '';
  /* 2026-12 用户：「背景是视频的话，展示中要静音，不要和初始视频或数字人的声音冲突」。
     声音只有两路：视频素材的 <video>（#v）和数字人的 <video>（#dh），背景视频永远不出声。
     除了 muted 属性，这里把 volume 也钉死成 0，并监听一次 volumechange——
     万一手势 / 别的代码把它抬起来，立刻按回去。 */
  if (bgVideoEl) {
    bgVideoEl.muted = true;
    bgVideoEl.defaultMuted = true;
    bgVideoEl.volume = 0;
    bgVideoEl.addEventListener('volumechange', function () {
      if (!bgVideoEl.muted) bgVideoEl.muted = true;
      if (bgVideoEl.volume !== 0) bgVideoEl.volume = 0;
    });
  }
  var idleVideo = document.getElementById('idle');
  var idleCanvas = document.getElementById('idlec');
  var idleCtx = idleCanvas ? idleCanvas.getContext('2d', { alpha: true, willReadFrequently: true }) : null;
  var idleUrl = '';
  var video = document.getElementById('v');
  var dhVideo = document.getElementById('dh');
  /* 方案 B：数字人画面也可能是一条 MJPEG（<img>），见下方 DH_MJPEG / startMjpeg。 */
  var dhImg = document.getElementById('dhimg');
  var DH_MJPEG = false;
  var DH_MJPEG_RETRY = 0;
  var DH_MODE_READY = false;   /* 通道探测回来之前别急着建 WebRTC */
  /* 传输类型（MJPEG / WebRTC）在「系统设置 › 数字人管理」里被改过：通道是页面启动时定的
     （<img> 还是 PeerConnection），没法热切，只重开一次页面按新通道重连。 */
  var DH_STREAM_RELOAD = false;
  var dhCanvas = document.getElementById('dhc');
  var dhCtx = dhCanvas ? dhCanvas.getContext('2d', { alpha: true, willReadFrequently: true }) : null;
  var vCanvas = document.getElementById('vc');
  var vCtx = vCanvas ? vCanvas.getContext('2d', { alpha: true, willReadFrequently: true }) : null;
  /* 上一条队列视频的最后一帧：只在入场转场期间显示，垫在 #vc 下面、盖住底图。 */
  var vCanvasPrev = document.getElementById('vcp');
  var videoKeyed = false;   /* 视频素材一律抠绿（apply() 里置 true） */
  /* 2026-11-28 主播反馈「初始视频循环时人物一会大一会小」：
     有些解码器在循环接缝/首帧那一两帧会把 videoWidth 报成 0，原来的 `|| cw` 兜底
     就会把整帧按画布尺寸硬拉，人物瞬间变大。这里缓存上一次真实分辨率，拿不到就跳过这一帧。 */
  var idleSize = { w: 0, h: 0 };
  var videoSize = { w: 0, h: 0 };
  var videoFit = 'contain';
  /* 视频素材层怎么摆（wall_state.videoFrame，2026-12-04 用户定案「铺满 + 盖住 + 静音底层」）：
     full    = 铺满整个窗口、cover 裁切、压在画布素材之上；
     contain = 也铺满整个窗口（同样压在画布素材之上），但完整显示、不裁不拉伸，比例不一致就留边
               （2026-12-05 用户：「关键词和礼品播放视频时候直播窗口自动变了宽高」——素材视频
               比例和窗口对不上时 cover 会把人裁掉，这一档让整段视频都在）；
     avatar  = 老行为（落在数字人那个框里）。
     叠加层期间底层统一静音；2026-12-25 用户追加「直播间里的视频要让位，来了关键词 / 礼物视频
     就停掉」：底层初始 / 画布 / 背景视频在插播期间真的暂停（见 pauseBaseVideos），播完再接着放。 */
  var videoFrame = 'full';
  /* 这条队列视频自己的显示方式 / 入场转场（2026-12-26 用户）
     queueVideoFrame = 覆盖全局后的实际档位；queueVideoTrans = 入场转场 key（none = 直接切）。
     后端在 wall_state 里给 queueVideoFrame / queueVideoTrans，不播时为空 / none；
     两条视频之间保留上一帧时（holdForNextVideo）这两个值保持上一段。 */
  var queueVideoFrame = 'full';
  var queueVideoTrans = 'none';
  var queueTransPending = 'none';
  var queueTransSeq = -1;
  var queueTransClass = '';
  var queueTransTimer = 0;
  var queueTransToken = 0;
  var personBlur = false;   /* 「人物周边模糊」：抠像 alpha 羽化 */
  var last = { seq: -1, url: '' };
  /* 最近一次 apply 拿到的整份窗口状态：窗口重新露出来 / 播放被拦时用它强制重放。
     apply() 有「签名没变就跳过」的优化（每 3 秒一次心跳，不变就别重排 DOM），
     可播放这件事不能跟着一起跳过——2026-12-23 现场：队列视频起播后一直不播，
     界面停在「视频播报中」，180 秒才超时，日志里一条错都没有。 */
  var LAST_STATE = null;
  var QUEUE_PLAY_ERR = '';   /* 上一次队列视频播放被拒的错误名：同一原因只写一条日志 */
  var QUEUE_FORCE_MUTED = false;   /* 队列视频被浏览器拦过「带声音自动播放」：先静音放，点窗口恢复声音 */
  var ws = null;
  /* 预览 iframe 也认（有些外壳/路由会丢掉 query）；真正上播窗口是顶层页面，不会出现编辑框 */
  var QS = new URLSearchParams(location.search);
  /* ?only=dh：「直播间」画布上的「数字人」素材（2026-12 用户：「添加素材弹窗，增加一个数字人」）——
     只显示数字人那一层：背景 / 初始视频 / 队列视频 / 画布素材 / 挂件全都不画（apply/renderScene 里 JS 直接短路），
     它被当成画布上那一层的取景预览用（和 solo 一样按预览处理：不上报会话、不抢播报声音）。
     没有数字人画面时留一块空矩形（?layer=1 时底色全透明，不铺棋盘格 / 深色底）。 */
  var ONLY_DH = QS.get('only') === 'dh';
  /* ?layer=1：「直播间」画布上那一层数字人素材的取景框（iframe 视口 = 那一层的框）。
     没有数字人画面时它必须是一块**空矩形**：不铺深色底、不铺棋盘格、也不画任何画布素材。
     和 embed=1 的区别：embed 是直播窗口里被切成的格子（同样透明，但那是「上播」的一路）。 */
  var DH_LAYER = QS.get('layer') === '1';
  var DH_FIT = QS.get('fit') === 'cover' ? 'cover' : 'contain';
  /* 多路同屏（2026-12 用户：「增加一个启用的数字人列表，列表也是复选，能通过多个数字人通道
     播放」）：直播窗口里数字人这一层要同时露几路时，主通道那一格仍然是原生 #dh（带声音、
     带抠像、带旋转镜像），其余每一路各嵌一个 /wall?only=dh&embed=1&provider=… 的小 iframe。
       · embed=1：我是被直播窗口当格子嵌进来的那一路——视觉上按预览画（透明底、不建画布素材），
         但 offer 照常按「上播」发（preview:false → 后端记到 channel:<provider> 槽），这样播报时
         后端投音频能投到这一路的会话上，嘴才会跟着动。
       · mute=1：这一格不出声（声音只从主通道出，几路一起出声会糊成一片）。 */
  var EMBED = QS.get('embed') === '1';
  var DH_MUTE = QS.get('mute') === '1';
  /* solo=1（数字人管理 › 数字人画面）：只画数字人本人——不叠挂件、不铺背景、不放初始视频，
     用来确认「数字人服务连没连上」。它同样按预览处理，绝不能上报会话 id / 抢播报声音。 */
  var SOLO = QS.get('solo') === '1';
  /* ?nohuman=1：「直播间管理」的构图预览——只显示初始视频 / 背景 / 挂件，不连数字人 */
  var PREVIEW_NO_HUMAN = QS.get('nohuman') === '1'
  var PREVIEW = QS.get('preview') === '1' || SOLO || ONLY_DH
  /* ?sound=1：预览也要出声（数字人管理页的「试一句」靠它，音从预览里的 WebRTC 出） */
  var PREVIEW_SOUND = QS.get('sound') === '1'
    || (window.parent && window.parent !== window);
  var PREVIEW_LIVE = SOLO || ONLY_DH;  /* 数字人页点了「检测」/ solo / 画布数字人素材预览：只显示数字人实时流 */
  /* 2026-12 用户：「数字人点击检测时，连接上数字人，右侧预览中就要有数字人」。
     solo 预览（数字人管理 › 数字人画面）的 iframe 带 ?provider=：点「检测」连上就要出人，
     不再等「启用服务商」。以前 syncDigital 只认全局 digitalEnabled，没启用的服务商
     检测通过后预览照样是黑的。只对 solo 生效——画布的 only=dh 素材预览要按播报状态显示，别在这里连。 */
  /* only=dh 也认 ?provider=（画布那一层 / 直播窗口的每一格都指定了要看哪一家），
     不指定就跟着后端当前那家走。 */
  var PREVIEW_PROVIDER = (SOLO || ONLY_DH) ? String(QS.get('provider') || '').trim().toLowerCase() : '';
  /* 2026-12 用户：「数字人管理中，点击检查后，右侧显示数字人，要占满预览区域」——
     这块 solo 预览要看的是「这个人连上了、长什么样」，不是直播间里的合成位置。
     带 ?fit=1 时一律不叠「视频位置」的位移缩放、也不叠画布数字人素材那层的框，
     画面直接按 object-fit: contain 铺满整个 iframe（父页面再按真实分辨率定比例，见 dh-natural）。 */
  var PREVIEW_FIT = SOLO && QS.get('fit') === '1';
  /* 2026-12 用户：「在数字人管理界面，预览数字人是原始的数字人，没经过任何处理的，直播间数字人
     预览的才是经过设置后的，这个要区分」——?raw=1 只给「数字人管理 › 数字人画面」用：
     这块是服务商直出的原画，抠像 / 背景 / 挂件 / 位移缩放一样都不叠，连「明显的绿」也不抠
     （见 avatarKeyMode 的 off 分支）。处理后的效果去「直播间」的预览画布看。 */
  var DH_RAW = SOLO && QS.get('raw') === '1';
  var DH_TEST_PENDING = false;    /* 正在等这次 WebRTC 连接结果，连上/失败要回报父页面 */

  /* P1（2026-12）：WebRTC 会话只由「上播角色」建立——直播窗口（含多路格子）原生连 WebRTC，
     数字人管理预览 / 画布取景框只拉直播窗口推来的低帧率镜像（/api/digital-human/mirror.mjpg），
     不再自己 /offer。MJPEG 那条完全不动（所有页面照旧拉 stream.mjpg + PCM）。 */
  /* 镜像方案依赖「上播窗口」这个 hub 常驻：只有 Electron 外壳才保证能后台开一个隐藏直播窗口
     （prewarmWall / ensureWallHub）。直接在浏览器里用（window.electronAPI 不存在）时没有 hub，
     预览 / 取景框仍按老办法各自直连 WebRTC，否则会一直等不到镜像画面（2026-12-21 现场）。 */
  function dhHasShell() {
    try {
      if (window.electronAPI) return true;
      if (window.parent && window.parent !== window && window.parent.electronAPI) return true;
    } catch (e) {}
    return false;
  }
  var DH_HAS_SHELL = dhHasShell();
  var DH_MIRROR = false;
  var MIRROR_OK = (SOLO || ONLY_DH) && !EMBED && !PREVIEW_NO_HUMAN && DH_HAS_SHELL;
  var MIRROR_PROVIDER = '';
  var MIRROR_ID = 'm' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  var MIRROR_TIMER = null;
  var MIRROR_RETRY = 0;
  var MIRROR_WATCHING = '';
  var MIRROR_WATCHED = false;     /* 有人在看镜像：上播窗口据此决定要不要上报帧 */
  /* 镜像兜底（2026-12-23）：预览（数字人管理 / 画布取景框）在 Electron 里默认等直播窗口推镜像，
     可直播窗口没连上 / 隐藏窗口没解码 / 推帧断了时镜像一直没画面，预览就永远白/空着
     （用户现场：数字人管理右栏能看原画、直播间取景框和数字人设置里的预览却没有）。
     镜像 2.5 秒还没送来第一帧就放弃镜像、退回自己直连（LiveTalking 允许多条会话），
     这样预览不再被「必须先有直播窗口」绑死。 */
  var MIRROR_FALLBACK_TIMER = 0;
  var MIRROR_FALLBACK_MS = 2500;
  var PREVIEW_WANT = '';          /* 心跳里的「预览想看哪一家」 */
  var wallPlaying = false;
  var dhPeerProvider = '';        /* 当前这条 WebRTC 连的是哪家（offer 实际发出去的 provider） */
  var dhSessionProvider = '';
  var HUB_WATCH_WANT = false;

  function postDhTest(ok, error) {
    if (!PREVIEW) return;
    DH_TEST_PENDING = false;
    try {
      window.parent.postMessage({ type: 'dh-test-result', ok: !!ok, error: String(error || '') }, window.location.origin);
    } catch (e) {}
  }
  /* 预览是嵌在数字人页里的 iframe：不能让它整块可拖（Electron 里拖一下主窗口就跟着跑） */
  if (PREVIEW) {
    document.body.style.webkitAppRegion = 'no-drag';
    document.body.classList.add('preview');
    /* 背景默认就是透明：先挂棋盘格，等 apply() 拿到状态再按 backgroundMode 纠正，
       免得首帧之前预览是一整块白（2026-12 用户截图）。
       画布那一层的取景框例外：棋盘格会被当成「这里有内容」，它要的是一块纯透明空矩形。 */
    if (!DH_LAYER) document.body.classList.add('preview-transparent');
  }
  if (SOLO) document.body.classList.add('solo');
  if (ONLY_DH) {
    document.body.classList.add('only-dh');
    if (DH_LAYER) document.body.classList.add('dh-layer');
    /* 格子模式：背景必须透明，否则每格一块深色底，几格拼起来像贴了膏药 */
    if (EMBED) document.body.classList.add('embed');
    /* 铺满方式跟着画布那一层的「铺满方式」走（和编辑弹窗里的下拉一致） */
    if (dhVideo) dhVideo.style.objectFit = DH_FIT;
    if (dhCanvas) dhCanvas.style.objectFit = DH_FIT;
    /* 嵌在画布 / 直播窗口格子里的取景框：<html> 的深色底也要去掉（wall.css 里的
       html.dh-embed）。只挂 body 不够——抠像把人物四周抠透明以后，露出来的是 <html>。 */
    document.documentElement.classList.add('dh-embed');
  }
  /* 取景框（only=dh）和数字人预览（solo）**必须真透明**：CSS 万一没加载 / 被旧缓存挡住 /
     被别的规则盖掉，<html>/<body> 的默认白底就会从抠像后的留白里透出来（用户现场：
     「绿屏数字人在直播间变成白屏」）。这里在 JS 启动时用内联 !important 再钉一遍，
     和 CSS 双保险；真窗口 / 绿幕窗口不受影响（没进这个分支）。 */
  if (ONLY_DH || SOLO) {
    try {
      document.documentElement.style.setProperty('background', 'transparent', 'important');
      document.body.style.setProperty('background', 'transparent', 'important');
      if (dhVideo) dhVideo.style.setProperty('background', 'transparent', 'important');
      if (dhCanvas) dhCanvas.style.setProperty('background', 'transparent', 'important');
    } catch (e) {}
  }

  /* 预览（?only=dh 画布取景框 / ?solo=1 数字人管理右栏）把画面的真实分辨率回报给父页面。
     父页面拿不到实时流的 videoWidth（画面在这个 iframe 里），只能靠这一条消息：
     · 画布据此把素材框改成视频的形状，四角手柄才贴着视频的边；
     · 数字人管理右栏据此把舞台比例改成真实分辨率，人正好占满、不留黑边
       （2026-12 用户：「点击检查后，右侧显示数字人，要占满预览区域」）。
     以前只给 ONLY_DH 发，solo 那块永远按 720×1280 占位——4:5 的流就被框成一小块。
     分辨率没变就不重复发，免得父页面反复重算。 */
  var DH_NATURAL = { w: 0, h: 0 };
  function postDhNatural() {
    if (!(ONLY_DH || SOLO) || !dhVideo) return;
    var size = dhFrameSize();
    var w = Number(size.w) || 0;
    var h = Number(size.h) || 0;
    if (w < 16 || h < 16) return;
    if (w === DH_NATURAL.w && h === DH_NATURAL.h) return;
    DH_NATURAL = { w: w, h: h };
    try {
      window.parent.postMessage({ type: 'dh-natural', w: w, h: h }, window.location.origin);
    } catch (e) {}
  }

  /* ── 数字人在画布里的位置 / 缩放（/api/digital-human/view）──────────────
     两端都用同一份：绿幕窗口只画，预览还能拖 / 四角缩放（改完写回配置）。 */
  var VIEW = { x: 0, y: 0, scale: 1 };
  var EDIT = null;
  var LAST_EDIT_AT = 0;      /* 最近一次拖动的时间：POST 落盘前不要让轮询把框弹回去 */
  var SAVE_TIMER = 0;        /* 拖动过程中节流自动保存 */

  /* 画布上的「数字人」素材（2026-12 用户：「添加素材弹窗，增加一个数字人」）：
     有它的时候数字人的位置 / 大小 / 铺满 / 旋转 / 镜像 / 不透明度都听画布的（画布是唯一真源，
     绿幕窗口里拖「视频位置」那套就停用）；画布上没有数字人素材时，还是老办法。 */
  var AVATAR_LAYER = null;

  /* 画布上的数字人图层（z 最大的那个；画布只允许一个）。
     取景框（?only=dh）不建 DOM，但**必须**认出来：syncDh 靠它判断「这一层该不该露」，
     认不出来（null）时 avatarView 直接返回不可见，取景框就永远黑着。 */
  function pickAvatarLayer(layers) {
    var picked = null;
    (layers || []).forEach(function (l) {
      if (l && l.type === 'avatar' && (!picked || Number(l.z || 1) >= Number(picked.z || 1))) picked = l;
    });
    return picked;
  }

  /* 数字人在窗口里该占的那块：画布坐标（百分比）× 舞台（按画面比率 contain 居中）→ 窗口像素 */
  function avatarBox() {
    if (!AVATAR_LAYER) return null;
    var box = stageBox();
    var w = clamp(Number(AVATAR_LAYER.w) || 10, 1, 200);
    var h = clamp(Number(AVATAR_LAYER.h) || 10, 1, 200);
    return {
      x: box.left + (Number(AVATAR_LAYER.x) || 0) / 100 * box.width,
      y: box.top + (Number(AVATAR_LAYER.y) || 0) / 100 * box.height,
      w: Math.max(1, w / 100 * box.width),
      h: Math.max(1, h / 100 * box.height),
    };
  }

  /* 数字人两块画面（video + 抠像 canvas）都是「整窗 + object-fit: contain」，
     所以按 contain 后的真实画面大小算比例，再缩放 / 平移 / 旋转到画布那一层的框里。
     转 90°/270° 时视觉宽高已经换过来，比例要按「框的高 × 框的宽」算（和 applyMediaTransform 同口径）。 */
  function avatarTransform() {
    var b = avatarBox();
    if (!b) return { tf: '', box: null };
    var W = window.innerWidth || 720;
    var H = window.innerHeight || 1280;
    var vw = dhVideo.videoWidth || 720;
    var vh = dhVideo.videoHeight || 1280;
    var fit0 = Math.min(W / vw, H / vh);
    var uw = Math.max(1, vw * fit0), uh = Math.max(1, vh * fit0);
    var rot = scnRotation(AVATAR_LAYER);
    var swap = (rot === 90 || rot === 270);
    var tw = swap ? uh : uw, th = swap ? uw : uh;
    var k = AVATAR_LAYER.fit === 'cover'
      ? Math.max(b.w / tw, b.h / th)
      : Math.min(b.w / tw, b.h / th);
    if (!(k > 0) || !isFinite(k)) k = 1;
    var tx = (b.x + b.w / 2 - W / 2) / W * 100;
    var ty = (b.y + b.h / 2 - H / 2) / H * 100;
    var fx = AVATAR_LAYER.flipX ? -1 : 1;
    var fy = AVATAR_LAYER.flipY ? -1 : 1;
    var parts = ['translate(' + tx.toFixed(3) + '%, ' + ty.toFixed(3) + '%)',
      'scale(' + (k * fx).toFixed(5) + ', ' + (k * fy).toFixed(5) + ')'];
    if (rot) parts.push('rotate(' + rot + 'deg)');
    return { tf: parts.join(' '), box: b };
  }

  function clamp(n, lo, hi) { return Math.max(lo, Math.min(hi, n)); }

  /* 数字人这一层的滤镜 / 画质（2026-12 用户：「数字人设置要参考摄像头设置」）：
     画布预览是父页面给 iframe 套 filter（MtCanvasStage 的 mediaFxStyle），所以取景框（ONLY_DH）
     与「纯画面」预览（PREVIEW_FIT）不能在这里再套一次，否则同一档滤镜会叠两层；
     真窗口里 #dh / #dhc（多路时整层 #dh-grid）按这一层的 filterCssOf 套一份，
     口径和画布素材 / 摄像头完全一致（同一份 fx-model.js）。 */
  function applyAvatarFilter() {
    var css = (!ONLY_DH && !PREVIEW_FIT && AVATAR_LAYER) ? (fxFilter(AVATAR_LAYER, {}) || '') : '';
    if (GRID && !PREVIEW) {
      GRID.style.filter = css;
      [dhVideo, dhCanvas].forEach(function (el) { if (el) el.style.filter = ''; });
      return;
    }
    [dhVideo, dhCanvas].forEach(function (el) { if (el) el.style.filter = css; });
  }

  function applyView() {
    /* 滤镜要跟着每一次布局刷新走：换层 / 改滤镜后下一轮 3 秒轮询就落在这上面 */
    applyAvatarFilter();
    /* 画布上的 only=dh 取景框（「直播间」里那一层数字人素材）：这个 iframe 的视口本身就是
       那一层的框，画布这一层只负责「视频按 object-fit 铺满视口」+ 回报真实分辨率。 */
    if (ONLY_DH) {
      /* 这个 iframe 的视口**就是**那一层的框：画布的 x/y/w/h、缩放、位移一个都不能再作用一次。
         以前这里还按 AVATAR_LAYER 摆了一次，人在框里被二次缩小——用户截图里视频只占框中间
         一小块、四角手柄落在空框上，就是这一处叠出来的（2026-12：「四角焦点和边框要在数字人
         视频边上」）。旋转 / 镜像也由画布那一层的容器（MtCanvasStage 的 mediaStyle）自己转，
         这里只负责「画面占满视口、按 object-fit 铺」，不再叠第二层。 */
      [dhVideo, dhCanvas].forEach(function (el) {
        if (!el) return;
        el.style.left = '0';
        el.style.top = '0';
        el.style.width = '100%';
        el.style.height = '100%';
        el.style.maxWidth = 'none';
        el.style.maxHeight = 'none';
        el.style.transform = 'none';
      });
      positionHandles();
      postDhNatural();
      return;
    }
    if (PREVIEW_FIT) {
      /* 只铺满，不摆位：父页面（数字人管理 › 数字人画面）把这块当「纯画面」在用 */
      [dhVideo, dhCanvas, idleVideo, idleCanvas].forEach(function (el) {
        if (!el) return;
        el.style.left = '0';
        el.style.top = '0';
        el.style.width = '100%';
        el.style.height = '100%';
        el.style.maxWidth = 'none';
        el.style.maxHeight = 'none';
        el.style.transform = 'none';
      });
      positionHandles();
      postDhNatural();
      return;
    }
    /* 多路同屏：这一层被切成几格时，原生 #dh 只占第一格，按像素直接摆（见 layoutDhGrid） */
    if (gridOn()) {
      layoutDhGrid();
      positionHandles();
      return;
    }
    /* 刚退出多路同屏：把格子模式下写死的内联几何清掉，回到「整窗 contain + 变换」那套 */
    if (GRID_APPLIED) {
      GRID_APPLIED = false;
      [dhVideo, dhCanvas].forEach(function (el) {
        if (!el) return;
        el.style.left = '';
        el.style.top = '';
        el.style.width = '';
        el.style.height = '';
        el.style.maxWidth = '';
        el.style.maxHeight = '';
        el.style.objectFit = '';
      });
    }
    var sc = clamp(Number(VIEW.scale) || 1, 0.2, 3);
    var tf = 'translate(' + (Number(VIEW.x) || 0) + '%, ' + (Number(VIEW.y) || 0) + '%) scale(' + sc + ')';
    /* 视频素材 / 初始视频 / 数字人共用同一个框：预览里拖四角，三块都跟着变。
       这样没接数字人、只放初始视频时，拖拽也是真的在编辑画面，而不是只动一个空框。 */
    /* 画布上有「数字人」素材时：数字人按画布那一层的框摆（画布是唯一真源）。
       队列视频的 canvas / 画面元素也一起归到这个框，不然礼物视频会跑到人物以外的地方。 */
    var av = avatarTransform();
    if (av.box) {
      video.style.transform = av.tf;
      /* 抠像 canvas 是按窗口像素画的，框的坐标已经算成窗口像素了，这里不能再叠加一次变换 */
      if (vCanvas) vCanvas.style.transform = '';
      if (idleVideo) idleVideo.style.transform = av.tf;
      if (idleCanvas) idleCanvas.style.transform = av.tf;
      /* 数字人不再用 translate/scale 把「整窗画面」搬进框（2026-12 用户：「数字人素材的蒙版，
         直播窗口上没有效果」）：直接按框给 left/top/width/height，clip-path 的百分比才是
         相对「这一层的框」，和画布预览同一套坐标；旋转 / 镜像单独作用在元素上。
         以前蒙版作用在整窗大小的元素上、再被 transform 缩放，形状和位置都对不上框。 */
      var avRot = scnRotation(AVATAR_LAYER);
      var avFx = AVATAR_LAYER.flipX ? -1 : 1;
      var avFy = AVATAR_LAYER.flipY ? -1 : 1;
      var avParts = [];
      if (avRot) avParts.push('rotate(' + avRot + 'deg)');
      if (avFx !== 1 || avFy !== 1) avParts.push('scale(' + avFx + ',' + avFy + ')');
      /* 蒙版（2026-12 用户：「直播间设置了数字人蒙版，在直播窗口未做蒙版处理」）：
         数字人这一层现在是按「框」摆的（left/top/width/height = 那一层的框），
         所以 clip-path 的百分比正好相对这一层的框，和画布预览走同一份 maskStyleOf；
         羽化（> 0）另挂一条 -webkit-mask-image。box 必须传，不然圆按 1:1 算会变成椭圆。 */
      var avMask = fxMask(AVATAR_LAYER, { w: av.box.w, h: av.box.h }) || { clip: '', mask: '' };
      var avClip = avMask.clip || '';
      var avMaskCss = avMask.mask || '';
      [dhVideo, dhCanvas].forEach(function (el) {
        if (!el) return;
        el.style.left = av.box.x + 'px';
        el.style.top = av.box.y + 'px';
        el.style.width = av.box.w + 'px';
        el.style.height = av.box.h + 'px';
        el.style.maxWidth = 'none';
        el.style.maxHeight = 'none';
        el.style.objectFit = AVATAR_LAYER.fit === 'cover' ? 'cover' : 'contain';
        el.style.transform = avParts.join(' ');
        el.style.clipPath = avClip;
        el.style.setProperty('-webkit-mask-image', avMaskCss);
        el.style.setProperty('mask-image', avMaskCss);
      });
    } else {
      /* 没摆数字人素材：清掉按框摆的内联几何 / 蒙版，回到「整窗 contain + 变换」那套 */
      [dhVideo, dhCanvas].forEach(function (el) {
        if (!el) return;
        el.style.left = '';
        el.style.top = '';
        el.style.width = '';
        el.style.height = '';
        el.style.maxWidth = '';
        el.style.maxHeight = '';
        el.style.objectFit = '';
        el.style.clipPath = '';
        el.style.setProperty('-webkit-mask-image', '');
        el.style.setProperty('mask-image', '');
      });
      video.style.transform = tf;
      /* 覆盖层（queueVideoFrame=full）必须正好铺满窗口：不跟「视频位置」的位移 / 缩放走，
         否则主播以前拖过的取景框会把礼物视频整体缩小、挪偏，「铺满」就名不副实了。 */
      if (vCanvas) vCanvas.style.transform = queueVideoFrame === 'avatar' ? tf : '';
      if (idleVideo) idleVideo.style.transform = tf;
      if (idleCanvas) idleCanvas.style.transform = tf;
      dhVideo.style.transform = tf;
      if (dhCanvas) dhCanvas.style.transform = tf;
    }
    positionHandles();
  }

  /* ── 多路同屏：直播窗口里把数字人这一层切成几格 ────────────────────────────
     格子数 / 第一格是谁，都跟画布那一层的「数字人通道」勾选（或已启用的全部通道）一致：
     第一格 = 主通道（原生 #dh / #dhc，出声、抠像、旋转镜像照旧），其余每格一个静音 iframe。
     没勾多路（只有一家）时这一整套完全不介入，走原来的单路布局。 */
  var DH_CHANNELS = [];     /* /api/video/wall/state 下发的通道清单（key/label/current/live） */
  var GRID = null;          /* #dh-grid 容器（只有多路时才有） */
  var GRID_KEYS = [];       /* 每格对应的服务商，第 0 格 = 主通道（原生 #dh 摆上去） */
  var GRID_MAIN = '';       /* 主通道是哪一家：原生 #dh 的 offer 带这个 provider */
  var GRID_SIG = '';        /* 通道清单 + 铺满方式；没变就别重建 iframe（重建 = 重连会话） */

  function dhChannelKeys() {
    var picked = (AVATAR_LAYER && AVATAR_LAYER.dhChannels) || [];
    var keys = (picked && picked.length) ? picked.slice()
      : (DH_CHANNELS || []).map(function (c) { return c && c.key; });
    /* 云端 / 离线渲染的服务商不走 WebRTC，嵌 iframe 也连不上：只有清单里有 live 的才筛 */
    var liveKeys = (DH_CHANNELS || []).filter(function (c) { return c && c.live; })
      .map(function (c) { return String(c.key || '').trim().toLowerCase(); });
    var out = [];
    keys.forEach(function (k) {
      var key = String(k || '').trim().toLowerCase();
      if (!key || out.indexOf(key) >= 0) return;
      if (liveKeys.length && liveKeys.indexOf(key) < 0) return;
      out.push(key);
    });
    /* LiveTalking 最多 5 个会话，留一个给预览 iframe，所以这里最多 4 路 */
    return out.slice(0, 4);
  }

  function dhMainKey(keys) {
    for (var i = 0; i < (DH_CHANNELS || []).length; i++) {
      var c = DH_CHANNELS[i] || {};
      var key = String(c.key || '').trim().toLowerCase();
      if (c.current && keys.indexOf(key) >= 0) return key;
    }
    return keys[0] || '';
  }

  /* 多路只在「真的上播的那块窗口」里画：预览 iframe / 画布格子自己那一层都是单路 */
  function gridOn() {
    /* 画布上没有数字人素材就没有多路同屏：否则空画布也会嵌出 several 个 /offer iframe */
    return !PREVIEW && !PREVIEW_NO_HUMAN && !!AVATAR_LAYER && dhChannelKeys().length > 1;
  }

  /* 每格该多大：2 路并排，3～4 路 2×2，再多 3 列——和画布上 .mt-layer-avatar-grid 一个口径 */
  function gridShape(n) {
    var cols = n <= 1 ? 1 : (n <= 4 ? 2 : 3);
    return { cols: cols, rows: Math.max(1, Math.ceil(n / cols)) };
  }

  function layoutDhGrid() {
    var b = avatarBox();
    if (!b || !GRID) return;
    var n = Math.max(2, GRID_KEYS.length);
    var shape = gridShape(n);
    var cw = b.w / shape.cols, ch = b.h / shape.rows;
    GRID.style.left = b.x + 'px';
    GRID.style.top = b.y + 'px';
    GRID.style.width = b.w + 'px';
    GRID.style.height = b.h + 'px';
    /* 容器里装的是第 2 格起的 iframe（第 1 格是原生 #dh，不在容器里） */
    var idx = 0;
    Array.prototype.forEach.call(GRID.children, function (f) {
      idx += 1;
      var col = idx % shape.cols, row = Math.floor(idx / shape.cols);
      f.style.left = (col * cw) + 'px';
      f.style.top = (row * ch) + 'px';
      f.style.width = cw + 'px';
      f.style.height = ch + 'px';
    });
    GRID_APPLIED = true;
    var rot = scnRotation(AVATAR_LAYER || {});
    var flip = 'scale(' + ((AVATAR_LAYER && AVATAR_LAYER.flipX) ? -1 : 1) + ', '
      + ((AVATAR_LAYER && AVATAR_LAYER.flipY) ? -1 : 1) + ')';
    [dhVideo, dhCanvas].forEach(function (el) {
      if (!el) return;
      el.style.left = b.x + 'px';
      el.style.top = b.y + 'px';
      el.style.width = cw + 'px';
      el.style.height = ch + 'px';
      el.style.maxWidth = 'none';
      el.style.maxHeight = 'none';
      el.style.objectFit = DH_FIT;
      el.style.transform = flip + (rot ? ' rotate(' + rot + 'deg)' : '');
      /* 进格子之后 #dh / #dhc 只是「第 1 格」，蒙版按整层裁在 #dh-grid 上（见下）：
         这里必须清掉单路那套按框算的 clip-path，否则切到多路时第 1 格还挂着上一种布局的圆。 */
      el.style.clipPath = '';
      el.style.setProperty('-webkit-mask-image', '');
      el.style.setProperty('mask-image', '');
    });
    /* 多路时蒙版按「整层」裁：容器覆盖那一层的框，原生第 1 格在容器外，只能各裁各的（少用） */
    var gfx = (AVATAR_LAYER && fxMask(AVATAR_LAYER, { w: b.w, h: b.h })) || { clip: '', mask: '' };
    if (GRID) {
      GRID.style.clipPath = gfx.clip || '';
      GRID.style.setProperty('-webkit-mask-image', gfx.mask || '');
      GRID.style.setProperty('mask-image', gfx.mask || '');
    }
  }

  var GRID_APPLIED = false;  /* 原生 #dh 现在是不是被摆进了某一格（离开格子时要把内联几何清掉） */

  function gridSync() {
    var keys = gridOn() ? dhChannelKeys() : [];
    if (!keys.length) {
      GRID_SIG = '';
      GRID_KEYS = [];
      GRID_MAIN = '';
      if (GRID && GRID.parentNode) GRID.parentNode.removeChild(GRID);
      GRID = null;
      return;
    }
    var main = dhMainKey(keys);
    var order = [main].concat(keys.filter(function (k) { return k !== main; }));
    var sig = order.join(',') + '|' + DH_FIT;
    GRID_MAIN = main;
    if (sig === GRID_SIG) return;
    GRID_SIG = sig;
    GRID_KEYS = order;
    if (!GRID) {
      GRID = document.createElement('div');
      GRID.id = 'dh-grid';
      GRID.style.display = 'none';
      document.body.appendChild(GRID);
    }
    while (GRID.firstChild) GRID.removeChild(GRID.firstChild);
    order.slice(1).forEach(function (key) {
      var f = document.createElement('iframe');
      f.className = 'dh-grid-cell';
      f.setAttribute('scrolling', 'no');
      f.setAttribute('title', '数字人通道：' + key);
      f.src = '/wall?preview=1&only=dh&embed=1&mute=1&fit=' + DH_FIT
        + '&provider=' + encodeURIComponent(key);
      GRID.appendChild(f);
    });
    applyView();
  }

  function saveView() {
    fetch('/api/digital-human/view', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(VIEW)
    }).catch(function () {});
  }

  /* 拖动 / 缩放完成后自动保存（用户 2026-12：移动完成后要自动保存）：
     移动过程中每 400ms 节流存一次（防止拖到一半松手在框外、pointerup 丢失），松手再存一次。 */
  function autoSaveView() {
    LAST_EDIT_AT = Date.now();
    if (SAVE_TIMER) return;
    SAVE_TIMER = setTimeout(function () {
      SAVE_TIMER = 0;
      saveView();
    }, 400);
  }

  /* 数字人实际占的那块（视频等比缩放到底后，再乘上缩放、加上位移） */
  /* 当前该框哪一路画面：数字人 > 初始视频 > 视频素材。没接数字人时拖框也在编辑真实视频。 */
  function viewVideo() {
    if (busy && video.videoWidth) return video;
    if (dhReady && !busy) return dhVideo;
    if (idleVideo && idleVideo.classList.contains('on') && idleVideo.videoWidth) return idleVideo;
    if (video.videoWidth) return video;
    return dhVideo;
  }

  function dhBox() {
    /* 画布上有数字人素材：人物这块就是那一层的框 */
    var av = avatarBox();
    if (av) return { x: av.x, y: av.y, w: av.w, h: av.h };
    var W = window.innerWidth, H = window.innerHeight;
    var src = viewVideo();
    var vw = src.videoWidth || 720, vh = src.videoHeight || 1280;
    var fit = Math.min(W / vw, H / vh);
    var sc = clamp(Number(VIEW.scale) || 1, 0.2, 3);
    var w = vw * fit * sc, h = vh * fit * sc;
    var x = (W - w) / 2 + (Number(VIEW.x) || 0) / 100 * W;
    var y = (H - h) / 2 + (Number(VIEW.y) || 0) / 100 * H;
    return { x: x, y: y, w: w, h: h };
  }

  function positionHandles() {
    if (!EDIT) return;
    /* 数字人位置由画布上那一层决定时，这里没有可拖的框（去画布上摆，拖了也不算数） */
    if (AVATAR_LAYER) { EDIT.classList.remove('on'); return; }
    var b = dhBox();
    EDIT.style.left = b.x + 'px';
    EDIT.style.top = b.y + 'px';
    EDIT.style.width = b.w + 'px';
    EDIT.style.height = b.h + 'px';
  }

  function setupEditor() {
    if (!PREVIEW || EDIT) return;
    EDIT = document.createElement('div');
    EDIT.id = 'dh-edit';
    EDIT.innerHTML = '<span class="dh-h" data-c="nw"></span><span class="dh-h" data-c="ne"></span>'
      + '<span class="dh-h" data-c="sw"></span><span class="dh-h" data-c="se"></span>'
      + '<span class="dh-h dh-move" data-c="move"></span>'
      + '<span class="dh-edit-tip">视频位置</span>';
    document.body.appendChild(EDIT);
    EDIT.classList.toggle('on', ACTIVE_EDIT === 'video' && !AVATAR_LAYER);

    var mode = '';
    var start = null;

    function center() { return { x: window.innerWidth / 2, y: window.innerHeight / 2 }; }

    EDIT.addEventListener('pointerdown', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      mode = ev.target && ev.target.getAttribute ? (ev.target.getAttribute('data-c') || 'move') : 'move';
      start = {
        px: ev.clientX, py: ev.clientY, x: VIEW.x, y: VIEW.y, scale: VIEW.scale,
        dist: Math.max(1, Math.hypot(ev.clientX - center().x, ev.clientY - center().y)),
        cap: (ev.target && ev.target.setPointerCapture) ? ev.target : EDIT
      };
      try { start.cap.setPointerCapture(ev.pointerId); } catch (e) {}
    });

    EDIT.addEventListener('pointermove', function (ev) {
      if (!start) return;
      var c = center();
      if (mode === 'move') {
        VIEW.x = clamp(start.x + (ev.clientX - start.px) / window.innerWidth * 100, -100, 100);
        VIEW.y = clamp(start.y + (ev.clientY - start.py) / window.innerHeight * 100, -100, 100);
      } else {
        var dist = Math.max(1, Math.hypot(ev.clientX - c.x, ev.clientY - c.y));
        VIEW.scale = clamp(start.scale * (dist / start.dist), 0.2, 3);
      }
      applyView();
      autoSaveView();
    });

    function end(ev) {
      if (!start) return;
      var cap = start.cap;
      start = null;
      try { cap.releasePointerCapture(ev.pointerId); } catch (e) {}
      saveView();
    }
    EDIT.addEventListener('pointerup', end);
    EDIT.addEventListener('pointercancel', end);
    /* 拖编辑框时不要把点击透到下面（点击会触发播放 / 关闭窗口） */
    EDIT.addEventListener('click', function (ev) { ev.stopPropagation(); });
    EDIT.addEventListener('dblclick', function (ev) { ev.stopPropagation(); });
  }
  var dhReady = false;   /* WebRTC 拉到画面了没 */
  /* 最后一帧黑屏抑制：断流时 AliRTC 会把画面刷成黑帧（抠像后就是一整窗黑）。
     dhFrozen = 停止往画布画（保住最后一帧好画面）；dhSnap = 最近一张不是黑帧的人像。 */
  var dhFrozen = false;
  var dhSnap = null;
  var dhProbe = null;
  var dhSampleTick = 0;
  var busy = false;      /* 正在播视频素材（关键词 / 礼物视频）：那一刻让视频露出来、数字人先让位 */
  var dhSpeaking = false; /* 数字人正在口播：这时藏初始视频、露数字人；念完切回初始视频 */
  /* 这一条播报属于哪一类（script = 实时话术 / reply = 回复 / 空 = 没在播）：图层的
     「直播播报 / 回复播报」两个开关按它决定这一刻渲不渲染数字人（2026-12-03 用户）。 */
  var dhKind = '';

  /* 当前画面源的实际像素尺寸：MJPEG 用 <img>.naturalWidth，WebRTC 用 <video>.videoWidth。 */
  function dhFrameSize() {
    if (DH_MJPEG || DH_MIRROR) {
      return { w: (dhImg && dhImg.naturalWidth) || 0, h: (dhImg && dhImg.naturalHeight) || 0 };
    }
    return { w: (dhVideo && dhVideo.videoWidth) || 0, h: (dhVideo && dhVideo.videoHeight) || 0 };
  }

  /* 方案 B：向本机后端要一条 MJPEG（后端自己去跟 LiveTalking 要会话）。
     <img> 天然支持 multipart/x-mixed-replace，没有自动播放策略、没有 ICE、没有会话竞争。 */
  function startMjpeg() {
    if (!dhImg) return;
    if (dhImg.getAttribute('src')) return;
    dhImg.onload = function () {
      dhReady = true;
      DH_MJPEG_RETRY = 0;
      syncDhAudio();
      syncDh();
      syncIdle(!!(last && last.url));
      applyView();
      postDhNatural();
      if (PREVIEW) {
        try {
          window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin);
          window.parent.postMessage({ type: 'dh-preview-error', error: '' }, window.location.origin);
        } catch (e) {}
      }
    };
    dhImg.onerror = function () {
      dhReady = false;
      syncDh();
      DH_MJPEG_RETRY += 1;
      var wait = Math.min(15000, 1000 * DH_MJPEG_RETRY);
      if (PREVIEW) {
        /* 引擎没启动 / 端口不对时，这里只报「没连上 + 重试」，绝不再回退去调 /offer
           （mjpeg 服务商调 offer 后端会直接 400，2026-12-12 现场）。 */
        previewUnavailable('数字人引擎没连上（' + (dhStreamProvider() || '当前服务商') + '），'
          + Math.round(wait / 1000) + ' 秒后重试');
      }
      dhImg.removeAttribute('src');
      dhImg.setAttribute('src', '');
      setTimeout(startMjpeg, wait);
    };
    /* 双档：上播窗口要清晰（main），预览 / 取景框要省（preview）。 */
    var profile = PREVIEW ? 'preview' : 'main';
    dhImg.setAttribute('src', '/api/digital-human/stream.mjpg?profile=' + profile
      + '&provider=' + encodeURIComponent(dhStreamProvider()) + '&t=' + Date.now());
  }

  /* 这一页看的是哪一家服务商：only=dh / solo 用 ?provider=，多路同屏用主通道，都没有就让后端用当前这家。 */
  function dhStreamProvider() {
    var name = (SOLO || ONLY_DH)
      ? PREVIEW_PROVIDER
      : String(QS.get('provider') || GRID_MAIN || '').trim().toLowerCase();
    return name || '';
  }

  /* 先问后端「画面走哪条通道」：能开 MJPEG 会话就用 <img>，否则退回老的 WebRTC。 */
  function detectStreamMode(cb) {
    fetch('/api/digital-human/stream/status?provider=' + encodeURIComponent(dhStreamProvider()), { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        DH_MJPEG = !!(d && d.mode === 'mjpeg');
        if (!DH_MJPEG && MIRROR_OK) DH_MIRROR = true;
        cb();
      })
      .catch(function () { DH_MJPEG = false; if (MIRROR_OK) DH_MIRROR = true; cb(); });
  }

  /* ── P1 镜像：非上播位只「看」直播窗口推来的画面 ──────────────────────
     WebRTC 一条连接就是一个 LiveTalking 会话，预览 / 取景框各建一条会把引擎的 5 个名额
     和推理线程互相拖死（见上方 2026-12-12 诊断）。上播窗口（含多路格子）原生连 WebRTC，
     每 250ms 把一帧缩宽 JPEG 上报到后端；这里只拉 /mirror.mjpg 并登记「谁在看」。 */
  function mirrorProviderOf(want) { return String(want || '').trim().toLowerCase(); }

  function mirrorWatchPost(provider, release) {
    var body = JSON.stringify({ provider: provider, id: MIRROR_ID, release: !!release });
    try {
      if (release && navigator.sendBeacon) {
        navigator.sendBeacon('/api/digital-human/mirror/watch', new Blob([body], { type: 'application/json' }));
        return;
      }
      fetch('/api/digital-human/mirror/watch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: body,
        keepalive: !!release
      }).catch(function () {});
    } catch (e) {}
  }

  function mirrorWatchTick() {
    if (!DH_MIRROR || !MIRROR_PROVIDER) return;
    if (!pageVisible()) {
      if (MIRROR_WATCHING) {
        var old = MIRROR_WATCHING;
        MIRROR_WATCHING = '';
        mirrorWatchPost(old, true);
      }
      return;
    }
    MIRROR_WATCHING = MIRROR_PROVIDER;
    mirrorWatchPost(MIRROR_PROVIDER, false);
  }

  function mirrorReleaseWatch() {
    if (!MIRROR_WATCHING) return;
    var old = MIRROR_WATCHING;
    MIRROR_WATCHING = '';
    mirrorWatchPost(old, true);
  }

  function mirrorSetSrc(prov) {
    if (!dhImg || !prov) return;
    try {
      dhImg.setAttribute('src', '/api/digital-human/mirror.mjpg?provider='
        + encodeURIComponent(prov) + '&t=' + Date.now());
    } catch (e) {}
    mirrorFallbackArm(prov);
  }

  /* ── 镜像兜底：等不到第一帧就直连（见上面 MIRROR_FALLBACK_MS 的注释）── */
  function mirrorCanFallback() {
    return (SOLO || ONLY_DH) && !EMBED && !PREVIEW_NO_HUMAN;
  }

  function mirrorClearFallback() {
    if (MIRROR_FALLBACK_TIMER) {
      clearTimeout(MIRROR_FALLBACK_TIMER);
      MIRROR_FALLBACK_TIMER = 0;
    }
  }

  function mirrorFallbackArm(prov) {
    if (!DH_MIRROR || DH_MJPEG || dhReady || !mirrorCanFallback()) return;
    if (String(prov || '') === 'vidu') return;
    if (MIRROR_FALLBACK_TIMER) return;
    var want = String(prov || '');
    MIRROR_FALLBACK_TIMER = setTimeout(function () {
      MIRROR_FALLBACK_TIMER = 0;
      if (!DH_MIRROR || dhReady) return;
      if (MIRROR_PROVIDER && want && MIRROR_PROVIDER !== want) return;
      /* 直播窗口没把镜像送过来：这块预览自己建一条 WebRTC（引擎支持多条会话），
         别让「直播窗口在不在 / 连没连上」把预览永远卡成空白。 */
      wallLog('镜像等不到画面，预览改直连（' + (want || '当前服务商') + '）');
      DH_MIRROR = false;
      try { mirrorReleaseWatch(); } catch (e) {}
      try {
        dhImg.onload = null;
        dhImg.onerror = null;
        dhImg.removeAttribute('src');
      } catch (e) {}
      MIRROR_PROVIDER = '';
      MIRROR_RETRY = 0;
      dhReady = false;
      syncDh();
      syncIdle(!!(last && last.url));
      if (PREVIEW) previewUnavailable('镜像没有画面，正在直连数字人…');
      dhProvider = want || dhProvider;
      connectDh();
    }, MIRROR_FALLBACK_MS);
  }

  function mirrorImgLoad() {
    mirrorClearFallback();
    dhReady = true;
    MIRROR_RETRY = 0;
    syncDh();
    syncIdle(!!(last && last.url));
    applyView();
    postDhNatural();
    if (PREVIEW) {
      try {
        window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin);
        window.parent.postMessage({ type: 'dh-preview-error', error: '' }, window.location.origin);
      } catch (e) {}
    }
    if (DH_TEST_PENDING) postDhTest(true, '');
  }

  function mirrorImgError() {
    dhReady = false;
    syncDh();
    MIRROR_RETRY += 1;
    var wait = Math.min(15000, 1000 * MIRROR_RETRY);
    var prov = MIRROR_PROVIDER;
    if (PREVIEW) previewUnavailable('等待直播窗口的数字人画面（' + (prov || '当前服务商') + '）…');
    mirrorFallbackArm(prov);
    try {
      /* 只 removeAttribute：以前 remove 后又 setAttribute('src','')，浏览器会立刻再触发一次 error，
         onerror 里又清一次 → 递归刷屏（2026-12-21 现场日志 1ms 内几百条）。 */
      dhImg.onerror = null;
      dhImg.removeAttribute('src');
      dhImg.onerror = mirrorImgError;
    } catch (e) {}
    setTimeout(function () {
      if (!DH_MIRROR || MIRROR_PROVIDER !== prov || dhReady) return;
      mirrorSetSrc(prov);
    }, wait);
  }

  function syncMirror(want, force) {
    var prov = mirrorProviderOf(want);
    if (!prov || !dhImg) return;
    if (MIRROR_WATCHING && MIRROR_WATCHING !== prov) {
      var old = MIRROR_WATCHING;
      MIRROR_WATCHING = '';
      mirrorWatchPost(old, true);
    }
    if (prov !== MIRROR_PROVIDER) {
      if (MIRROR_PROVIDER) mirrorWatchPost(MIRROR_PROVIDER, true);
      MIRROR_PROVIDER = prov;
      MIRROR_RETRY = 0;
      force = true;
      dhReady = false;
      dhImg.onload = mirrorImgLoad;
      dhImg.onerror = mirrorImgError;
      try {
        dhImg.onerror = null;
        dhImg.removeAttribute('src');
        dhImg.onerror = mirrorImgError;
      } catch (e) {}
      syncDh();
    } else if (!dhImg.getAttribute('src')) {
      force = true;
    }
    if (!MIRROR_TIMER) MIRROR_TIMER = setInterval(mirrorWatchTick, 4000);
    mirrorWatchTick();
    if (force) mirrorSetSrc(prov);
    if (!dhReady) mirrorFallbackArm(prov);
  }

  function mirrorWaitFresh(ms, done) {
    var prov = MIRROR_PROVIDER || '';
    var deadline = Date.now() + Math.max(1000, Number(ms) || 8000);
    var finished = false;
    function finish(ok, err) {
      if (finished) return;
      finished = true;
      done(ok, err || '');
    }
    function tick() {
      if (finished) return;
      if (!DH_MIRROR || (prov && MIRROR_PROVIDER !== prov)) {
        finish(false, '数字人画面通道已切换，再点一次试试');
        return;
      }
      fetch('/api/digital-human/mirror/status?provider=' + encodeURIComponent(prov), { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.ok && d.hasFrame) { finish(true, ''); return; }
          if (Date.now() >= deadline) {
            finish(false, '直播窗口还没有把数字人画面送过来：确认直播窗口已打开，等数字人连上再试');
            return;
          }
          setTimeout(tick, 400);
        })
        .catch(function () {
          if (Date.now() >= deadline) {
            finish(false, '直播窗口还没有把数字人画面送过来：确认直播窗口已打开，等数字人连上再试');
            return;
          }
          setTimeout(tick, 400);
        });
    }
    tick();
  }

  /* 上播窗口（hub）把原生 WebRTC 的画面缩宽上报给后端，给预览 / 取景框看。
     隐藏的直播窗口也照常发（main.cjs backgroundThrottling:false）：隐藏只是静音，流还在。 */
  var MIRROR_PUB_CANVAS = null;
  var MIRROR_PUB_BUSY = false;
  function mirrorPublishTick() {
    if (DH_MJPEG || DH_MIRROR) return;
    if (!MIRROR_WATCHED) return;
    if (!pc || !dhReady || !dhVideo || !dhVideo.videoWidth || !dhVideo.videoHeight) return;
    var prov = String(dhPeerProvider || '').trim().toLowerCase();
    if (!prov || prov === 'vidu') return;
    if (MIRROR_PUB_BUSY) return;
    var sw = dhVideo.videoWidth;
    var sh = dhVideo.videoHeight;
    var mw = Math.min(480, sw);
    var mh = Math.max(1, Math.round(sh * mw / sw));
    if (!MIRROR_PUB_CANVAS) MIRROR_PUB_CANVAS = document.createElement('canvas');
    if (MIRROR_PUB_CANVAS.width !== mw || MIRROR_PUB_CANVAS.height !== mh) {
      MIRROR_PUB_CANVAS.width = mw;
      MIRROR_PUB_CANVAS.height = mh;
    }
    var ctx = MIRROR_PUB_CANVAS.getContext('2d');
    try { ctx.drawImage(dhVideo, 0, 0, mw, mh); } catch (e) { return; }
    MIRROR_PUB_BUSY = true;
    try {
      MIRROR_PUB_CANVAS.toBlob(function (blob) {
        MIRROR_PUB_BUSY = false;
        if (!blob) return;
        fetch('/api/digital-human/mirror/frame?provider=' + encodeURIComponent(prov)
          + '&w=' + sw + '&h=' + sh, {
          method: 'POST',
          headers: { 'Content-Type': 'image/jpeg' },
          body: blob
        }).catch(function () {});
      }, 'image/jpeg', 0.7);
    } catch (e) {
      MIRROR_PUB_BUSY = false;
    }
  }

  function syncDh() {
    /* 静音 / 隐藏变化时，MJPEG 那条 PCM 也要跟着停/起（syncDh 是这些开关的汇合点） */
    if (DH_MJPEG && typeof syncDhAudio === 'function') syncDhAudio();
    /* 数字人这一层此刻该不该出现：和编辑器预览共用 stage-model.js 的同一份判定。
       优先级：hidden > 编排常显（forceVisible）> 画面就绪 > 视频让位。
       2026-12-03 「出现时机」整套下线后，就绪即出画；只有 solo / only=dh 取景框
       （PREVIEW_LIVE）强制常显。 */
    /* 多路同屏：看的是 #dh-grid 整层——主通道那一格还没连上时，别的格子可能已经出画面了 */
    var multi = gridOn();
    var hasPic = dhReady || (multi && !!GRID);
    var av = avatarView(AVATAR_LAYER, {
      avatarReady: hasPic,
      kind: dhKind,
      busy: busy,
      /* only=dh 是画布上那一层的取景框：它只管「一直出人脸」，不受预览开关影响 */
      forceVisible: ONLY_DH || PREVIEW_LIVE,
      idleUrl: idleUrl,
      multi: multi,
      previewLive: ONLY_DH || PREVIEW_LIVE,
      hideHuman: PREVIEW_NO_HUMAN
    });
    var show = av.visible && !PREVIEW_NO_HUMAN;
    /* 层级：画布上那一层的 z 就是数字人在窗口里的 z（2026-12 用户：「数字人已经设置置顶了，
       但直播窗口中还是在视频层下面」）。#scene 不再自成层叠上下文（见 wall.css），所以这里
       的 z-index 和素材盒子的 z-index 直接比大小；没有数字人素材时清掉，保持老的「垫在后面」。 */
    var zAv = AVATAR_LAYER ? Math.max(1, Math.min(999, Math.round(Number(AVATAR_LAYER.z) || 1))) : 0;
    [dhVideo, dhCanvas, GRID].forEach(function (el) {
      if (!el) return;
      if (zAv) el.style.zIndex = String(zAv);
      else if (el.style.zIndex) el.style.zIndex = '';
    });
    /* 编辑框上的「视频位置」提示：有画面就藏，没画面就显示 */
    if (EDIT) EDIT.classList.toggle('live', !!dhReady);
    var box = dhCtx ? dhCanvas : dhVideo;
    if (show) box.classList.add('live');
    else box.classList.remove('live');
    /* 不透明度听画布那一层（.live 只管 0/1，这里再用内联值压一次；没有数字人素材就清掉） */
    if (AVATAR_LAYER) {
      box.style.opacity = show ? String(av.opacity) : '';
    } else if (box.style.opacity) {
      box.style.opacity = '';
    }
    /* 多路同屏：整层（含额外的格子）和原生 #dh 一起显隐、一起压不透明度 */
    if (GRID && !PREVIEW) {
      GRID.style.display = show ? 'block' : 'none';
      var gop = AVATAR_LAYER ? clamp(Number(AVATAR_LAYER.opacity == null ? 1 : AVATAR_LAYER.opacity), 0.05, 1) : 1;
      GRID.style.opacity = show ? String(gop) : '';
    }
    positionHandles();
    /* 视频素材在播时把数字人静音：两份声音叠在一起会糊成一片。
       格子里的那几路（embed）本来就是静音的，别在这里把它们放开。 */
    /* 取景框（画布上那一层）永远不出声：声音要么从绿幕窗口出，要么从数字人管理的试听出，
       画布预览跟着响会变成两路重音。 */
    /* DH_FORCE_MUTED：浏览器拦过带声音自动播放，这里必须继续静音，改回 false 会再次被拒、画面又停 */
    dhVideo.muted = DH_FORCE_MUTED || DH_LAYER || busy || DH_MUTE || (PREVIEW && !PREVIEW_SOUND);
  }

  /* 把 alpha 通道做半径 r 的盒式模糊：边缘羽化，抠像毛边和背景过渡自然（「人物周边模糊」勾上才跑） */
  function featherAlpha(data, w, h, radius) {
    var r = Math.max(1, radius | 0);
    var span = r * 2 + 1;
    var size = w * h;
    var a = new Uint8ClampedArray(size);
    var tmp = new Uint8ClampedArray(size);
    var i, p;
    for (i = 0, p = 0; i < data.length; i += 4, p++) a[p] = data[i + 3];
    var x, y, sum, row;
    for (y = 0; y < h; y++) {
      row = y * w;
      sum = 0;
      for (x = -r; x <= r; x++) sum += a[row + Math.min(w - 1, Math.max(0, x))];
      for (x = 0; x < w; x++) {
        tmp[row + x] = sum / span;
        sum += a[row + Math.min(w - 1, x + r + 1)] - a[row + Math.max(0, x - r)];
      }
    }
    for (x = 0; x < w; x++) {
      sum = 0;
      for (y = -r; y <= r; y++) sum += tmp[Math.min(h - 1, Math.max(0, y)) * w + x];
      for (y = 0; y < h; y++) {
        a[y * w + x] = sum / span;
        sum += tmp[Math.min(h - 1, y + r + 1) * w + x] - tmp[Math.max(0, y - r) * w + x];
      }
    }
    for (i = 0, p = 0; i < data.length; i += 4, p++) data[i + 3] = a[p];
  }

  /* 统一的抠像像素处理（数字人和视频素材共用）：
     1) 绿色超出越多越透明——边缘是渐变 alpha，比一刀切的硬边毛边少；
     2) 绿边溢色压到 max(R,B)，不让人物边缘带一圈绿；
     3) 勾了「人物周边模糊」再把 alpha 羽化，和背景融合得更自然。 */
  function keyOutPixels(data, w, h, blur) {
    for (var i = 0; i < data.length; i += 4) {
      var r = data[i], g = data[i + 1], b = data[i + 2];
      var cap = Math.max(r, b);
      var excess = g - cap;
      if (g > 80 && excess > 6) {
        var t = Math.min(1, (excess - 6) / 30);
        data[i + 3] = Math.round(data[i + 3] * (1 - t));
        data[i + 1] = cap;
      } else if (g > cap) {
        data[i + 1] = cap;
      }
    }
    /* blur 给了就按它羽化（数字人这一层的「人物周边模糊」，见 avatarBlurRadius）；
       没给 = 老的全局口径（视频素材 / 初始视频仍然只认 video_sync.person_blur）。 */
    var radius = blur == null ? (personBlur ? 3 : 0) : blur;
    if (radius > 0) featherAlpha(data, w, h, radius);
  }

  /* 数字人这一层的「人物周边模糊」半径（2026-12 用户：「数字人设置要参考摄像头设置，
     能够对数字人处理，比如模糊周边」）：图层自己设了 edgeBlur 就听它（1~12px），
     没设过（0）才退回全局 video_sync.person_blur（3px）——老配置行为不变。
     视频素材 / 初始视频不读它，各自仍只认全局那一个开关。 */
  function avatarBlurRadius() {
    var n = AVATAR_LAYER ? Number(AVATAR_LAYER.edgeBlur) : 0;
    if (isFinite(n) && n > 0) return Math.max(1, Math.min(12, Math.round(n)));
    return personBlur ? 3 : 0;
  }

  /* 数字人这一层按什么抠像（2026-12 用户：「添加数字人素材也要像图2，增加绿屏抠图功能」）：
     · 摆了画布层（AVATAR_LAYER）：听这一层自己的「高级视频设置」——
       keyEnabled=false 就是原样显示（实景 / 透明底的服务商），否则用它的 7 个参数；
     · 没摆画布层（绿幕窗口里拖「视频位置」的老路径 / solo 试听）：保持老行为，一直抠「明显的绿」。 */
  function avatarKeyMode() {
    /* 原始画面（?raw=1）：就是服务商直出的人，任何抠像都不做——包括 legacy 那条「总是抠明显的绿」 */
    if (DH_RAW) return 'off';
    var l = AVATAR_LAYER;
    if (!l) return 'legacy';
    return l.keyEnabled === false ? 'off' : keyParams(l);
  }

  /* 把数字人视频按绿幕抠成透明，再叠到背景图/透明窗口上。
     不抠的话整块绿底会盖住背景图；关掉抠像（实景形象）时直接把原画留在 canvas 上。 */
  function keyGreen() {
    if (dhFrozen) { requestAnimationFrame(keyGreen); return; }
    if (!dhCtx || !dhReady || !dhCanvas.classList.contains('live')) { requestAnimationFrame(keyGreen); return; }
    var size = dhFrameSize();
    var w = size.w, h = size.h;
    if (!w || !h) { requestAnimationFrame(keyGreen); return; }
    if (dhCanvas.width !== w || dhCanvas.height !== h) {
      dhCanvas.width = w;
      dhCanvas.height = h;
    }
    dhCtx.clearRect(0, 0, w, h);
    /* MJPEG 时画 <img>，WebRTC 时画 <video>：后面的抠像 / 定位一行都不用改 */
    try { dhCtx.drawImage((DH_MJPEG || DH_MIRROR) ? dhImg : dhVideo, 0, 0, w, h); }
    catch (e) { requestAnimationFrame(keyGreen); return; }
    var mode = avatarKeyMode();
    if (mode === 'off') { dhSampleForSnapshot(); requestAnimationFrame(keyGreen); return; }
    var frame;
    try { frame = dhCtx.getImageData(0, 0, w, h); } catch (err) { requestAnimationFrame(keyGreen); return; }
    /* 顺序：先抠色（不羽化）→ 再把「人像内部的洞」填回去 → 最后羽化外轮廓。
       2026-12-12 用户：绿幕抠像把头发和黑衣服也抠透了、背景从人像里透出来；
       逐像素判色一定会抠穿人像内部的深色/半透明细节，靠「内部填充」补回来。
       填充只补被包住的洞（见 stage-model.js 的 fillAlphaHoles），背景边角、手臂空隙不受影响。 */
    if (mode === 'legacy') {
      keyOutPixels(frame.data, w, h, 0);
      fillAlphaHoles(frame.data, w, h);
      var legacyBlur = avatarBlurRadius();
      if (legacyBlur > 0) featherAlpha(frame.data, w, h, legacyBlur);
    } else {
      applyKeyPixels(frame.data, mode);
      fillAlphaHoles(frame.data, w, h);
      /* 「人物周边模糊」：参数化路径也保留羽化（这一层的 edgeBlur 优先，没设过退回全局 3px） */
      var blurR = avatarBlurRadius();
      if (blurR > 0) featherAlpha(frame.data, w, h, blurR);
    }
    dhCtx.putImageData(frame, 0, 0);
    /* 云端断流那一下会来一帧纯黑：立刻换成上一张人像，别让它闪出来（本机 WebRTC 不掺和，
       主播打光暗、画面真的偏黑时也不会被误判）。 */
    if (rtcEngine && dhIsBlack() && dhRestoreSnapshot()) {
      requestAnimationFrame(keyGreen);
      return;
    }
    dhSampleForSnapshot();
    requestAnimationFrame(keyGreen);
  }
  requestAnimationFrame(keyGreen);

  /* ── 最后一帧黑屏抑制（2026-12 用户：「能否把最后一帧黑屏抑制住」） ──
     云端会话一断，AliRTC 立刻把画面刷成黑帧，抠像后就是整屏黑再淡出，观感像「黑一下」。
     做法：每十来帧把「不是黑帧」的画面存一份；断流时先冻住画面（不再画黑帧），
     要是当前已经是黑的，就把存下来的最后一张人像贴回去，再按原来的 .15s 淡出到视频层。 */

  /* 当前画布是不是「一整帧黑」：只看不透明像素，透明背景（抠掉的绿）不算黑。 */
  function dhIsBlack() {
    if (!dhCtx || !dhCanvas) return false;
    var w = dhCanvas.width, h = dhCanvas.height;
    if (!w || !h) return false;
    try {
      if (!dhProbe) dhProbe = document.createElement('canvas');
      dhProbe.width = 16; dhProbe.height = 16;
      var pctx = dhProbe.getContext('2d', { willReadFrequently: true });
      pctx.clearRect(0, 0, 16, 16);
      pctx.drawImage(dhCanvas, 0, 0, 16, 16);
      var d = pctx.getImageData(0, 0, 16, 16).data;
      var dark = 0, opaque = 0, total = 16 * 16;
      for (var i = 0; i < d.length; i += 4) {
        if (d[i + 3] < 8) continue;            /* 透明像素：抠掉的底色，不算黑 */
        opaque++;
        if (d[i] < 16 && d[i + 1] < 16 && d[i + 2] < 16) dark++;
      }
      if (opaque < total * 0.05) return false; /* 几乎全透明：是「没人」，不是黑片 */
      return dark >= total * 0.5;              /* 一半以上是不透明纯黑 = 整帧没数据 */
    } catch (e) {
      return false;
    }
  }

  /* 每十来帧存一张好帧（约 160ms 一次，够跟上换表情/换姿势）。 */
  function dhSampleForSnapshot() {
    if (!dhCtx || !dhCanvas) return;
    if ((dhSampleTick = (dhSampleTick + 1) % 10) !== 0) return;
    if (dhIsBlack()) return;
    var w = dhCanvas.width, h = dhCanvas.height;
    if (!w || !h) return;
    try {
      if (!dhSnap) dhSnap = document.createElement('canvas');
      if (dhSnap.width !== w || dhSnap.height !== h) { dhSnap.width = w; dhSnap.height = h; }
      var sctx = dhSnap.getContext('2d');
      sctx.clearRect(0, 0, w, h);
      sctx.drawImage(dhCanvas, 0, 0);
    } catch (e) {}
  }

  /* 把存下来的好帧贴回画布；没有好帧就返回 false（调用方直接清掉，别淡出一片黑）。 */
  function dhRestoreSnapshot() {
    if (!dhCtx || !dhCanvas || !dhSnap) return false;
    var w = dhCanvas.width, h = dhCanvas.height;
    if (!w || !h) return false;
    try {
      dhCtx.clearRect(0, 0, w, h);
      dhCtx.drawImage(dhSnap, 0, 0, w, h);
      return true;
    } catch (e) {
      return false;
    }
  }

  /* 断流时调一次：冻住画面；已经是黑帧就换回最后一张人像。 */
  function freezeDhFrame() {
    if (dhFrozen) return;
    dhFrozen = true;
    if (!dhIsBlack()) return;            /* 最后一帧本来就是人，冻住就行，淡出很自然 */
    if (!dhRestoreSnapshot()) {
      /* 一场特别短、连一张好帧都没存到：别淡出一片黑，直接清掉让视频层立刻出来 */
      try { if (dhCtx) dhCtx.clearRect(0, 0, dhCanvas.width, dhCanvas.height); } catch (e) {}
    }
  }

  /* 队列视频（关键词 / 礼物）该落在哪块画面上：直播间画布里如果有一路「几乎铺满整个舞台」的视频素材
     （初始视频 / 主视频），覆盖层就跟它同一个画面框，而不是硬铺整窗。
     2026-12-25 用户第二次报「和直播间素材切换时总是闪动、位置变化」：素材视频是 5:9（480x864），
     在 100%×101.25% 的层里 contain 后显示 720×1296、上移 8px；关键词 / 礼物是 720×1280，
     覆盖层按整窗 cover 画 720×1280 —— 每次切换差 1.25% 高度 + 8px，看起来就是闪 / 跳。
     只认面积 ≥ 舞台 90% 的可见视频层；小窗 / 画中画 / 摄像头 / 投屏 / 旋转过的层不动，仍按整窗。 */
  var QUEUE_BASE_CACHE = { at: -1e9, box: null };
  function queueBaseBox() {
    if (PREVIEW || queueVideoFrame !== 'full' || !stageEl) return null;
    var now = Date.now();
    if (QUEUE_BASE_CACHE.at > 0 && now - QUEUE_BASE_CACHE.at < 200) return QUEUE_BASE_CACHE.box;
    QUEUE_BASE_CACHE.at = now;
    QUEUE_BASE_CACHE.box = null;
    var sr = stageEl.getBoundingClientRect();
    if (!(sr.width > 0 && sr.height > 0)) return null;
    var best = null, bestArea = 0;
    var vids = stageEl.querySelectorAll('video.scn-media');
    for (var i = 0; i < vids.length; i++) {
      var v = vids[i];
      if (!v || v.classList.contains('scn-live')) continue;
      var id = String((v.dataset && v.dataset.scnLayerId) || '');
      var layer = null;
      for (var j = 0; j < (lastCanvasLayers || []).length; j++) {
        if (lastCanvasLayers[j] && String(lastCanvasLayers[j].id || '') === id) {
          layer = lastCanvasLayers[j];
          break;
        }
      }
      /* 90/270 旋转会把宽高对调，AABB 里的 object-fit 框没法直接用；这种层退回整窗 */
      if (layer && (scnRotation(layer) === 90 || scnRotation(layer) === 270)) continue;
      var r = v.getBoundingClientRect();
      var area = r.width * r.height;
      if (area > bestArea) { bestArea = area; best = v; }
    }
    if (!best || bestArea < sr.width * sr.height * 0.9) return null;
    var cs = getComputedStyle(best);
    if (!cs) return null;
    var r2 = best.getBoundingClientRect();
    var vw = best.videoWidth || 0, vh = best.videoHeight || 0;
    if (vw > 0 && vh > 0) {
      var fit = String(cs.objectFit || 'contain');
      if (fit !== 'fill' && fit !== 'none') {
        var k = fit === 'cover' ? Math.max(r2.width / vw, r2.height / vh)
                                : Math.min(r2.width / vw, r2.height / vh);
        var dw = vw * k, dh = vh * k;
        r2 = { left: r2.left + (r2.width - dw) / 2, top: r2.top + (r2.height - dh) / 2,
               width: dw, height: dh };
      }
    }
    if (!(r2.width > 0 && r2.height > 0)) return null;
    QUEUE_BASE_CACHE.box = { x: r2.left, y: r2.top, w: r2.width, h: r2.height };
    return QUEUE_BASE_CACHE.box;
  }

  /* ── 队列视频的入场转场（2026-12-26 用户：「从前一个画面到这个视频的转场」）──
     旧帧先快照到 #vcp（垫在 #vc 下面，盖住底图）；新视频第一帧画出来后，给 #vc 挂上
     scn-tr-<转场>（复用素材入场那套 keyframes），动画结束把 #vcp 收掉。
     没有旧视频帧时（刚从底图切过来）就只播 #vc 的入场动画，底图自然留在下面。 */
  function hideQueuePrev() {
    if (!vCanvasPrev) return;
    vCanvasPrev.classList.remove('live');
    vCanvasPrev.style.opacity = '';
    vCanvasPrev.style.transform = '';
    vCanvasPrev.style.zIndex = '';
  }

  function stopQueueAnim() {
    if (queueTransTimer) { clearTimeout(queueTransTimer); queueTransTimer = 0; }
    queueTransToken += 1;
    if (vCanvas) {
      if (queueTransClass) vCanvas.classList.remove(queueTransClass);
      vCanvas.style.zIndex = '';
    }
    queueTransClass = '';
    hideQueuePrev();
  }

  function dropQueueTrans() {
    queueTransPending = 'none';
    queueTransSeq = -1;
    stopQueueAnim();
  }

  function snapshotQueuePrev() {
    var wasLive = !!(vCanvas && vCanvas.classList.contains('live')
      && vCanvas.width > 0 && vCanvas.height > 0);
    var oldTransform = wasLive ? (vCanvas.style.transform || '') : '';
    stopQueueAnim();
    if (!wasLive || !vCanvasPrev || !vCanvas) return;
    var c = vCanvasPrev.getContext('2d', { alpha: true });
    if (!c) return;
    vCanvasPrev.width = vCanvas.width;
    vCanvasPrev.height = vCanvas.height;
    c.clearRect(0, 0, vCanvasPrev.width, vCanvasPrev.height);
    c.drawImage(vCanvas, 0, 0);
    /* 旧帧保持它当时的画面位置（avatar 档的 transform 还在 vCanvas 的内联样式上） */
    vCanvasPrev.style.transform = oldTransform;
    vCanvasPrev.style.zIndex = '90000';
    vCanvasPrev.style.opacity = '1';
    vCanvasPrev.classList.add('live');
  }

  function maybeStartQueueTrans() {
    if (queueTransPending === 'none' || !vCanvas || !vCanvas.classList.contains('live')) return;
    if (last.seq !== queueTransSeq) return;
    startQueueTrans();
  }

  function startQueueTrans() {
    var tr = queueTransPending;
    queueTransPending = 'none';
    if (!vCanvas || !tr || tr === 'none') return;
    var cls = TRANS_CLASS[tr];
    if (!cls) return;
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      stopQueueAnim();
      return;
    }
    if (queueTransClass) vCanvas.classList.remove(queueTransClass);
    /* 有上一帧快照时把它垫在下面；#vc 临时抬 1 级，免得 avatar 档（没有 .cover）被旧帧压住 */
    if (vCanvasPrev && vCanvasPrev.classList.contains('live')) vCanvas.style.zIndex = '90001';
    queueTransClass = cls;
    void vCanvas.offsetWidth;   /* 同一个 class 连着来也重新触发动画 */
    vCanvas.classList.add(cls);
    var token = ++queueTransToken;
    if (queueTransTimer) clearTimeout(queueTransTimer);
    queueTransTimer = setTimeout(function () {
      if (token !== queueTransToken) return;
      stopQueueAnim();
    }, 900);
  }

  /* 视频素材画在「数字人那 4 个焦点框」里（用户 2026-12：礼物 / 关键词的视频也要落在这个框内）：
     框的位置和大小直接取 dhBox()（= 数字人的 view_x/view_y/view_scale），视频在框内按「画面显示」contain/cover/fill。
     视频素材一律抠绿（2026-11-28 主播要求：透明底窗口里不能露出绿块）。 */
  function drawVideoKeyed() {
    /* 换源 / load() 到新片首帧就绪之间没有可画的帧：直接返回，vCanvas 上保留上一帧。
       以前这里照常 clearRect + drawImage，画不出来时整块 canvas 被清空，底下场景就
       闪一下（两条队列视频之间尤其明显）。 */
    if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return;
    var W = window.innerWidth, H = window.innerHeight;
    var scale = Math.min(1, 900 / Math.max(W, H));   /* 半分辨率跑，够清楚又不卡 */
    var cw = Math.max(1, Math.round(W * scale));
    var ch = Math.max(1, Math.round(H * scale));
    if (vCanvas.width !== cw || vCanvas.height !== ch) {
      vCanvas.width = cw;
      vCanvas.height = ch;
    }
    /* 覆盖层铺满整窗；只有 avatar 模式（老行为）才落回数字人那个 4 手柄框。
       full = cover：窗口比例和视频不一样时居中裁切，不拉伸也不留边；
       contain = 同样铺满整窗，但按 contain 放：整段视频都在，比例不一致就居中留边（不裁）。 */
    var bx = 0, by = 0, bw = cw, bh = ch, fitMode = queueVideoFrame === 'contain' ? 'contain' : 'cover';
    if (queueVideoFrame === 'avatar') {
      var box = dhBox();
      var k = cw / Math.max(1, W);
      bx = box.x * k; by = box.y * k; bw = box.w * k; bh = box.h * k;
      fitMode = videoFit;
    } else if (queueVideoFrame === 'full') {
      /* 有整屏素材视频就对齐它的实际内容框；没有才整窗 cover（2026-12-25 用户报「切换时闪动」） */
      var baseBox = queueBaseBox();
      if (baseBox) {
        var kx = cw / Math.max(1, W), ky = ch / Math.max(1, H);
        bx = baseBox.x * kx; by = baseBox.y * ky;
        bw = baseBox.w * kx; bh = baseBox.h * ky;
      }
    }
    if (video.videoWidth > 0 && video.videoHeight > 0) {
      videoSize.w = video.videoWidth;
      videoSize.h = video.videoHeight;
    }
    var vw = videoSize.w, vh = videoSize.h;
    if (!vw || !vh) return;      /* 分辨率还没出来：这帧不画（否则会按画布硬拉，画面忽大忽小） */
    var dw, dh, dx, dy;
    if (fitMode === 'fill') {
      dw = bw; dh = bh; dx = bx; dy = by;
    } else {
      var fit = fitMode === 'cover' ? Math.max(bw / vw, bh / vh) : Math.min(bw / vw, bh / vh);
      dw = vw * fit; dh = vh * fit;
      dx = bx + (bw - dw) / 2; dy = by + (bh - dh) / 2;
    }
    vCtx.clearRect(0, 0, cw, ch);
    vCtx.drawImage(video, dx, dy, dw, dh);
    if (!videoKeyed) { maybeStartQueueTrans(); return; }
    var frame;
    try { frame = vCtx.getImageData(0, 0, cw, ch); } catch (err) { maybeStartQueueTrans(); return; }
    keyOutPixels(frame.data, cw, ch);
    vCtx.putImageData(frame, 0, 0);
    /* 新片第一帧已经画到 #vc 上：现在开始播入场转场，旧帧 #vcp 还垫在下面 */
    maybeStartQueueTrans();
  }

  /* 初始视频抠绿：整帧 contain 铺满窗口，绿底去掉（和 #vc 同一套 keyOutPixels） */
  function drawIdleKeyed() {
    var W = window.innerWidth, H = window.innerHeight;
    var scale = Math.min(1, 900 / Math.max(W, H));
    var cw = Math.max(1, Math.round(W * scale));
    var ch = Math.max(1, Math.round(H * scale));
    if (idleCanvas.width !== cw || idleCanvas.height !== ch) {
      idleCanvas.width = cw;
      idleCanvas.height = ch;
    }
    if (idleVideo.videoWidth > 0 && idleVideo.videoHeight > 0) {
      idleSize.w = idleVideo.videoWidth;
      idleSize.h = idleVideo.videoHeight;
    }
    var vw = idleSize.w, vh = idleSize.h;
    if (!vw || !vh) return;      /* 还没拿到真实分辨率：这帧不画，别硬拉 */
    var fit = Math.min(cw / vw, ch / vh);
    var dw = vw * fit, dh = vh * fit;
    idleCtx.clearRect(0, 0, cw, ch);
    idleCtx.drawImage(idleVideo, (cw - dw) / 2, (ch - dh) / 2, dw, dh);
    var frame;
    try { frame = idleCtx.getImageData(0, 0, cw, ch); } catch (err) { return; }
    keyOutPixels(frame.data, cw, ch);
    idleCtx.putImageData(frame, 0, 0);
  }

  function keyIdleGreen() {
    var on = !!(idleVideo && idleVideo.classList.contains('on'));
    if (idleCanvas) idleCanvas.classList.toggle('on', on);
    if (idleCtx && on && !idleVideo.paused) {
      try { drawIdleKeyed(); } catch (err) {}
    }
    requestAnimationFrame(keyIdleGreen);
  }
  requestAnimationFrame(keyIdleGreen);

  function keyVideoGreen() {
    if (vCtx && vCanvas.classList.contains('live') && !video.paused) {
      try { drawVideoKeyed(); } catch (err) {}
    }
    requestAnimationFrame(keyVideoGreen);
  }
  requestAnimationFrame(keyVideoGreen);

  /* 视频位置编辑框（#dh-edit）：预览里点画面显示四角手柄。
     挂件浮层（礼物价目表 / 画面主题 / 关键词条 / 本场商品图）2026-12 整块下线：
     窗口现在只画当前场景的 canvasLayers，老版浮层的编辑框一起删了。 */
  var ACTIVE_EDIT = '';

  function activateEdit(name) {
    if (!PREVIEW) return;
    var next = String(name || 'video');
    ACTIVE_EDIT = ACTIVE_EDIT === next ? '' : next;
    if (EDIT) EDIT.classList.toggle('on', ACTIVE_EDIT === 'video' && !AVATAR_LAYER);
  }

  /* 初始视频：没在播队列内容、也没在说话时循环放它 */
  function syncIdle(playing) {
    if (!idleVideo) return;
    /* 初始视频什么时候让位：和数字人显隐共用同一份判定（stage-model.js 的 idleView）。
       数字人没就绪 / 被 hidden → 初始视频照常铺；数字人就绪 → 让位；
       多路同屏 / solo 取景框也占着画面。 */
    var multi = gridOn();
    var iv = idleView(AVATAR_LAYER, {
      idleUrl: idleUrl,
      playing: playing,
      busy: busy,
      avatarReady: dhReady || (multi && !!GRID),
      multi: multi,
      previewLive: ONLY_DH || PREVIEW_LIVE,
      forceVisible: ONLY_DH || PREVIEW_LIVE,
      hideHuman: PREVIEW_NO_HUMAN,
      digitalOn: DH_ENABLED
    });
    var show = iv.visible;
    if (idleVideo.getAttribute('src') !== (idleUrl || '')) {
      if (idleUrl) { idleVideo.src = idleUrl; idleVideo.load(); } else { idleVideo.removeAttribute('src'); idleVideo.load(); }
    }
    idleVideo.loop = true;
    idleVideo.classList.toggle('on', show);
    if (show && !WALL_HIDDEN) { var p = idleVideo.play(); if (p && p.catch) p.catch(function () {}); }
    else { try { idleVideo.pause(); } catch (e) {} }
  }

  /* 叠加层在播时底下的视频怎么让位：先统一静音，再由 pauseBaseVideos 暂停（2026-12-25）；
     不换源、不重建 —— 播完揭掉叠层从原位置接着放，不会跳帧、不会从头开始，
     也不会出现「礼物视频在响、画布视频也在响」。
     每个视频层建 DOM 时把「本来该不该出声」记在 __wantMuted 上，这里按它恢复。 */
  function baseVideoEls() {
    var out = [];
    if (bgVideoEl) out.push(bgVideoEl);
    if (idleVideo) out.push(idleVideo);
    if (stageEl) {
      var list = stageEl.querySelectorAll('video');
      for (var i = 0; i < list.length; i++) out.push(list[i]);
    }
    return out;
  }
  function muteBaseVideos(on) {
    var list = baseVideoEls();
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      el.muted = on ? true : el.__wantMuted !== false;
    }
  }
  /* 2026-12-25 用户：「直播间里正在放的视频要等播放完才轮到关键词 / 礼物视频，来了就要停掉，
     直接换过去」。队列视频（覆盖层）在放的这几秒里，把底下的初始视频 / 画布视频 / 背景视频
     真的暂停（以前只静音、时间轴继续走）；覆盖层收掉后再从原位置接着播。
     摄像头 / 投屏层（.scn-live）是实时画面，不算「直播间视频」，不在这里暂停。
     __pausedForBusy 记的是「被覆盖层按下的」，没有这个标记的不乱恢复（比如本来就暂停 / 播完的片）。 */
  function pauseBaseVideos(on) {
    /* 预览 iframe（?preview=1）本来就不放队列视频，不能把它的底层素材冻住 */
    if (PREVIEW) return;
    var list = baseVideoEls();
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (!el || (el.classList && el.classList.contains('scn-live'))) continue;
      if (on) {
        if (el.__pausedForBusy) continue;
        if (!el.paused) {
          el.__pausedForBusy = true;
          try { el.pause(); } catch (e) {}
        }
      } else if (el.__pausedForBusy) {
        /* 窗口藏着先不恢复（播放器藏起来不许自己开工）；露出来时 resumeAllAfterShow 补一次 */
        if (WALL_HIDDEN) continue;
        el.__pausedForBusy = false;
        try {
          var p = el.play();
          if (p && p.catch) p.catch(function () {});
        } catch (e) {}
      }
    }
  }
  /* 图像幻灯片也算「直播间里放到上面的素材」：覆盖层在放时换页定时器停掉，收掉后继续。
     预览 iframe 不冻；新场景还在建的时候 schedule() 会看 BASE_SLIDES_PAUSED（见 startSceneSlides）。 */
  function pauseBaseSlides(on) {
    if (PREVIEW) return;
    on = !!on;
    BASE_SLIDES_PAUSED = on;
    SCENE_SLIDES.forEach(function (it) {
      if (on) {
        if (it.timer) { clearTimeout(it.timer); it.timer = 0; }
      } else if (typeof it.schedule === 'function') {
        it.schedule();
      }
    });
  }

  function setBusy(on) {
    on = !!on;
    if (on === busy) return;
    busy = on;
    /* 先静音/暂停底层，再判数字人显隐：syncDh 会按 busy 自己再压一次 dhVideo.muted。
       2026-12-25：底层（初始视频 / 画布视频 / 背景视频）也要真的停下，不只是静音。 */
    muteBaseVideos(on);
    pauseBaseVideos(on);
    pauseBaseSlides(on);
    if (!on && bgVideoEl && bgVideoEl.getAttribute('src') && bgVideoEl.paused && !WALL_HIDDEN) {
      /* 背景片在覆盖层期间可能才配上（syncBgVideo 那时不起播），收掉覆盖层要补一次 */
      var bp = bgVideoEl.play();
      if (bp && bp.catch) bp.catch(function () {});
    }
    syncDh();
    syncIdle(!!(last && last.url));
  }

  /* 视频背景（2026-12 用户：「纯色、图片、视频多种选择」）：只在 backgroundMode = video 时播，
     静音循环、铺满窗口；窗口没开/预览也要看得见，所以这里主动 play()（静音才允许自动播放）。 */
  function syncBgVideo(url) {
    if (!bgVideoEl) return;
    /* 当前这一拍是不是队列视频（覆盖层）在放：以最新状态为准，别用还没翻面的 busy */
    var holdBg = !PREVIEW && !!(LAST_STATE && LAST_STATE.playing);
    var want = String(url || '');
    if (want !== bgVideoCur) {
      bgVideoCur = want;
      if (want) {
        /* 后端给的 URL 已经带 v=<修改时间>，换片就换缓存键，别自己再拼一次 */
        bgVideoEl.src = want;
        bgVideoEl.load();
      } else {
        bgVideoEl.removeAttribute('src');
        bgVideoEl.load();
      }
    }
    var on = !!want && !SOLO;
    /* 每次起播前再钉一次：换源、load() 之后也不许出声 */
    bgVideoEl.muted = true;
    bgVideoEl.volume = 0;
    bgVideoEl.loop = true;
    bgVideoEl.classList.toggle('on', on);
    /* 窗口藏着就先别起播（背景片是静音的，但解码白烧 CPU；露出来时 resumeAllAfterShow 补一次）；
       关键词 / 礼物视频覆盖层在放时也先按下去（2026-12-25：直播间原有视频要让位） */
    if (on && !WALL_HIDDEN && !busy && !holdBg) {
      var p = bgVideoEl.play();
      if (p && p.catch) p.catch(function () {});
    } else if (!bgVideoEl.paused) {
      bgVideoEl.pause();
    }
  }

  /* ── 直播间画布图层（2026-12 用户：「直播间已经设置了，但在视频直播挂件上未显示」）──
     和主界面预览同一套数据（wall_state.canvasLayers）：坐标 0~100、层级 z、透明度、铺满方式；
     字号按「窗口宽 / 1000」换算，所以 720×1280 里排成什么样，真窗口就是什么样。
     只在数据变化时重建 DOM（JSON 签名比对），3 秒一次的轮询不会反复创建 <video>。 */
  var sceneEl = document.getElementById('scene');
  /* 画布舞台：图层都挂在这里，坐标 / 字号都按它的像素尺寸算（见 layoutStage） */
  var stageEl = document.getElementById('scn-stage');
  var sceneSig = '';
  /* 场景切换：curSceneId = 绿幕窗口当前画的是哪一场（wall_state.canvasScene）。
     2026-12-03 用户（截图圈住「场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
     切场景的整屏过渡（sceneTrans / canvasTrans）已下线，换场就是直接换；
     图层自己的「入场转场」（scn-tr-*）是素材效果，跟这个不是一回事，保留。
     入场动画只给「这一场里新出现的图层」放：拖动 / 改不透明度也会整块重建，每次都放一遍就是闪烁。 */
  var curSceneId = '';
  var seenLayerIds = {};
  /* 入场转场 / 蒙版：键与主界面 lib/canvas.js 的 TRANS_PRESETS / MASK_PRESETS 一一对应，
     类名在 wall.css 末尾（scn-tr-* 与 mt-tr-* 同行同形，好对齐预览） */
  /* 键 = fx-model.js 的 TRANS_PRESETS（2026-12-03 用户「所有组件转场效果再增加一些」后 18 个效果），
     漏一个这里的键，预览能放、窗口就是硬出现——两边靠这张表对齐，改表记得同步这一行 */
  var TRANS_CLASS = {
    fade: 'scn-tr-fade', zoomin: 'scn-tr-zoomin', zoomout: 'scn-tr-zoomout',
    left: 'scn-tr-left', right: 'scn-tr-right', up: 'scn-tr-up',
    down: 'scn-tr-down', corner: 'scn-tr-corner', spin: 'scn-tr-spin',
    spinin: 'scn-tr-spinin', flipx: 'scn-tr-flipx', flipy: 'scn-tr-flipy',
    bounce: 'scn-tr-bounce', drop: 'scn-tr-drop', swing: 'scn-tr-swing',
    blur: 'scn-tr-blur', gray: 'scn-tr-gray', flash: 'scn-tr-flash'
  };
  /* 蒙版表不在这里了：值（clip-path）与主界面 MASK_PRESETS 完全同源，走 fx-model 的 maskCssOf */
  var lastCanvasLayers = [];
  /* ── 直播窗口运行时（2026-12）：固定槽位 + 槽位内双缓冲 ──
     舞台构图由后端模板决定（applyLayoutPayload）；同一场里图层位置 / 大小 / 层级原地更新，
     内容变了才在槽位里换画面：旧画面留到新画面转场结束，避免黑帧。 */
  var sceneWrapEl = null;
  var renderedSceneId = null;
  var slotNodes = {};          /* layerId -> { boxEl, mediaEl, mediaKey, res } */
  var SLOT_TRANS_MS = 550;
  /* 画布的像素尺寸（wall_state.canvasFrame = 主界面「画面比率」那个框）：窗口和画布比例
     不一样时按它做 letterbox，图层百分比才和预览同一个构图 */
  var canvasFrame = null;
  /* 画布文字可选字体（和主界面 lib/fonts.js 的 WALL_FONTS 同一批 @font-face，value 完全对应）:
     预览里选「汉仪萝卜头」，挂件里也得是它——不然就是用户说的「字体对不上」。 */
  var SCENE_FONTS = {
    noto: '"WallNoto", "Noto Sans SC", "Microsoft YaHei", sans-serif',
    hanyi: '"WallHanyi", "Microsoft YaHei", sans-serif',
    zihun: '"WallZihun", "Microsoft YaHei", sans-serif',
    shanhai: '"WallShanhai", "Microsoft YaHei", sans-serif',
    mashan: '"WallMashan", "KaiTi", serif',
    douyin: '"WallDouyin", "Microsoft YaHei", sans-serif',
    douyu: '"WallDouyu", "Microsoft YaHei", sans-serif',
    qiantu: '"WallQiantu", "Microsoft YaHei", sans-serif',
    jianghu: '"WallJianghu", "KaiTi", serif'
  };

  /* ── 绿幕抠图（2026-12 用户：「视频素材要能绿屏抠图」）──
     视频素材开抠像时，用一块 canvas 代替 <video>：每帧把视频画进去，再按颜色距离把底色抠成透明。
     参数口径和素材设置里的「高级视频设置」一致（相似度 / 平滑度 / 对比度 / 亮度 / 溢出比 / 透明度）。 */
  var SCENE_KEYS = [];
  /* 图片素材的绿幕抠图（2026-12 用户：「添加图片素材，设置时要参考视频设置，也有基本设置 / 滤镜设置 / 绿幕抠图」）：
     图片是静态的，<img> 只负责解码，画面画一次到 canvas 上就够，不挂每帧的 rAF。 */
  var SCENE_IMG_KEYS = [];
  /* 图像幻灯片（2026-12 用户：「添加在线幻灯片素材设置」）：换页靠定时器，
     重排 / 换场景时必须清掉，否则旧 DOM 走了定时器还在跑（画到已摘掉的节点上）。 */
  var SCENE_SLIDES = [];
  /* 2026-12-25 用户：「不仅仅是视频，就是直播间设置，放到上面的素材」——队列视频覆盖层在放时，
     图像幻灯片的换页定时器也要停（幻灯片退到当前这张），覆盖层收掉后再接着换页。 */
  var BASE_SLIDES_PAUSED = false;
  /* 每个图层现在停在第几张：配置一动整块会重建，重建后要接着放，
     不能每次都回到第一张（轮播 54 秒的片子，改一下素材就永远看不到第二次换页）。 */
  var SLIDE_POS = {};
  /* 幻灯片可用的转场 key：和 fx-model.js 的 TRANS_PRESETS 对齐（外加老配置的 slide / zoom） */
  var SCENE_TR_KEYS = ['fade', 'zoomin', 'zoomout', 'left', 'right', 'up', 'down', 'corner',
    'spin', 'spinin', 'flipx', 'flipy', 'bounce', 'drop', 'swing', 'blur', 'gray', 'flash'];
  var SLIDE_TRANS_KEYS = SCENE_TR_KEYS.concat(['none', 'slide', 'zoom']);
  function stopSceneKeys() {
    SCENE_KEYS.forEach(function (it) {
      if (it.raf) cancelAnimationFrame(it.raf);
      try { it.video.pause(); } catch (e) {}
      /* 抠像那条隐藏 <video> 以前靠「清空 stageEl」顺手摘掉；现在换场景只换容器，这里自己收，
         否则每重建一次就多留一条接着解码的 <video> */
      try { if (it.video && it.video.parentNode) it.video.parentNode.removeChild(it.video); } catch (e) {}
    });
    SCENE_KEYS = [];
    SCENE_IMG_KEYS.forEach(function (it) {
      /* 抠像图画面的隐藏 <img> 也是挂在 stageEl 上的，换场景 / 重建时自己收 */
      try { if (it.img && it.img.parentNode) it.img.parentNode.removeChild(it.img); } catch (e) {}
    });
    SCENE_IMG_KEYS = [];
    SCENE_SLIDES.forEach(function (it) {
      if (it.timer) clearTimeout(it.timer);
      if (it.animTimer) clearTimeout(it.animTimer);
    });
    SCENE_SLIDES = [];
  }
  /* 幻灯片每张一份参数（2026-12-03 用户给的表格布局）：老配置只有 slides + 全局值时，
     这里按全局值补成逐张条目。窗口播到哪一张，就用哪一张的轮播秒数 / 转场 / 转场速度。 */
  function sceneSlideItems(l) {
    var stored = Array.isArray(l.slideItems) ? l.slideItems : [];
    var baseInterval = Math.max(1, Math.min(600, Number(l.slideInterval) || 60));
    var baseTrans = String(l.slideTrans || 'fade');
    var baseSpeed = Math.max(0, Math.min(3000, Number(l.slideSpeed) || 500));
    var list = stored.length
      ? stored
      : (Array.isArray(l.slides) ? l.slides : []).map(function (u) { return { url: u }; });
    return list.map(function (one) {
      var it = typeof one === 'string' ? { url: one } : (one || {});
      var url = String(it.url || '');
      if (!url) return null;
      var trans = String(it.trans || baseTrans);
      if (SLIDE_TRANS_KEYS.indexOf(trans) < 0) trans = baseTrans;
      return {
        url: url,
        interval: Math.max(1, Math.min(600, Number(it.interval) || baseInterval)),
        trans: trans,
        speed: Math.max(0, Math.min(3000, it.speed == null ? baseSpeed : Number(it.speed))),
      };
    }).filter(Boolean);
  }
  /* 图像幻灯片：一个盒子里叠两层 <img>——旧图垫底不动，新图从透明淡入（/滑入 /放大）叠上去。
   * 为什么不能用一层 <img>：换 src 的瞬间旧图就没了，而新图还在解码，
   * 于是「淡入淡出」看起来是闪一下、甚至像没有动画（2026-12 用户：「在直播窗口上没有动画效果」）。
   * 两层之后旧图一直留到新图动画走完，才是真正的叠化；动画也一定作用在已经解码好的新图上。 */
  function startSceneSlides(l, box) {
    var items = sceneSlideItems(l);
    if (!items.length) return;

    var low = document.createElement('img');
    var up = document.createElement('img');
    [low, up].forEach(function (im) {
      im.className = 'scn-slide';
      im.alt = '';
      im.draggable = false;
      im.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
      box.appendChild(im);
    });
    low.style.zIndex = '1';
    up.style.zIndex = '2';
    up.style.display = 'none';

    var start = Math.round(Number(SLIDE_POS[l.id]) || 0);
    if (!(start >= 0 && start < items.length)) start = 0;
    var it = { items: items, cur: low, inc: up, i: start, timer: 0, animTimer: 0 };
    /* 必须登记：stopSceneKeys() 靠这张表清定时器。以前只建对象不入表，重排一次就留下
       一条自链的 schedule() 定时器，往已经摘掉的 <img> 上换页，每次重建都多一条。 */
    SCENE_SLIDES.push(it);
    /* 预载：切页时新图已经在解码缓存里，淡入的是新图本身，不是一张还没到的空白 */
    items.forEach(function (one) { var pre = new Image(); pre.src = String(one.url); });
    it.cur.src = String(items[start].url);

    /* 新图已经画满整个盒子：固定下来，两层角色互换，旧的那张藏起来留给下一次 */
    function settle() {
      if (it.animTimer) { clearTimeout(it.animTimer); it.animTimer = 0; }
      var shown = it.inc;
      var old = it.cur;
      shown.style.animation = 'none';
      shown.style.display = 'block';
      old.style.animation = 'none';
      old.style.display = 'none';
      it.cur = shown;
      it.inc = old;
    }
    function play() {
      var one = it.items[it.i] || {};
      var speed = Math.max(80, Number(one.speed == null ? 500 : one.speed));
      var anim = slideAnimName(String(one.trans || 'fade'));
      var inc = it.inc;
      inc.style.display = 'block';
      if (!anim) { settle(); return; }   /* 转场 = 无：硬切 */
      inc.style.animation = 'none';
      /* 读一次 offsetWidth 强制回流，同名动画才会重新播 */
      void inc.offsetWidth;
      inc.style.animation = anim + ' ' + speed + 'ms ease';
      it.animTimer = setTimeout(settle, speed + 30);
    }
    function show(i) {
      it.i = i;
      SLIDE_POS[l.id] = i;
      /* 上一拍还没收尾（转场 3s、轮播 1s 这种组合）：先撤掉旧的 settle，免得它提前把这一拍收掉 */
      if (it.animTimer) { clearTimeout(it.animTimer); it.animTimer = 0; }
      var inc = it.inc;
      inc.src = String(it.items[i].url);
      /* 等新图解码完再播动画（最多等 600ms）：动画作用在旧图上、新图随后「啪」地换上，
         看起来就是没有转场——这正是用户报的那个现象 */
      if (inc.complete && inc.naturalWidth) { play(); return; }
      var fired = false;
      var once = function () {
        if (fired) return;
        fired = true;
        inc.removeEventListener('load', once);
        if (it.animTimer) { clearTimeout(it.animTimer); it.animTimer = 0; }
        play();
      };
      inc.addEventListener('load', once);
      it.animTimer = setTimeout(once, 600);
    }
    /* 每张停留多久由「当前这张」的 interval 决定，换页后重新排一次（setTimeout 链，不用 setInterval） */
    function schedule() {
      if (it.timer) { clearTimeout(it.timer); it.timer = 0; }
      if (BASE_SLIDES_PAUSED) return;       /* 覆盖层在放：先停在这张，别在底下换页 */
      if (String(l.slideMode || 'auto') === 'manual' || it.items.length < 2) return;
      var one = it.items[it.i] || {};
      var gap = Math.max(1000, (Number(one.interval) || 60) * 1000);
      it.timer = setTimeout(function () {
        it.timer = 0;
        var next = it.i + 1;
        if (next >= it.items.length) {
          if (l.slideLoop === false) return;
          next = 0;
        }
        show(next);
        schedule();
      }, gap);
    }
    it.schedule = schedule;
    schedule();
    return it;
  }

  function slideAnimName(trans) {
    var t = String(trans || 'fade');
    if (t === 'none') return '';
    if (t === 'slide') return 'scn-slide-slide';
    if (t === 'zoom') return 'scn-slide-zoom';
    /* 素材入场那套 scn-tr-* 是 #scene 下的后代选择器，直接挂在幻灯片的新图上就能用 */
    if (SCENE_TR_KEYS.indexOf(t) >= 0) return 'scn-tr-' + t;
    return 'scn-tr-fade';
  }
  /* 图像幻灯片：一个盒子里叠两层 <img>——旧图垫底不动，新图从透明淡入（/滑入 /放大）叠上去。
   * 为什么不能用一层 <img>：换 src 的瞬间旧图就没了，而新图还在解码，
   * 于是「淡入淡出」看起来是闪一下、甚至像没有动画（2026-12 用户：「在直播窗口上没有动画效果」）。
   * 两层之后旧图一直留到新图动画走完，才是真正的叠化；动画也一定作用在已经解码好的新图上。 */
  function hexRGB(hex) {
    var m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
    var v = m ? parseInt(m[1], 16) : 0x00ff00;
    return { r: (v >> 16) & 255, g: (v >> 8) & 255, b: v & 255 };
  }
  function keyParams(l) {
    var src = l || {};
    return {
      color: hexRGB(src.keyColor || '#00FF00'),
      similarity: Math.max(0, Math.min(1000, Number(src.keySimilarity || 0))) / 1000,
      smoothness: Math.max(0, Math.min(1000, Number(src.keySmoothness || 0))) / 1000,
      contrast: Math.max(-100, Math.min(100, Number(src.keyContrast || 0))) / 100,
      brightness: Math.max(-100, Math.min(100, Number(src.keyBrightness || 0))) / 100,
      spill: Math.max(0, Math.min(200, Number(src.keySpill || 0))) / 100,
      opacity: Math.max(0, Math.min(255, src.keyOpacity == null ? 255 : Number(src.keyOpacity))) / 255
    };
  }
  function clamp255(v) { return v < 0 ? 0 : (v > 255 ? 255 : v); }

  /* 参数化抠像（绿幕视频 / 数字人共用）：p 来自 keyParams(layer)，口径就是「高级视频设置」那 7 项。
     和老 keyOutPixels 的区别：底色可改、相似度 / 平滑度是显式参数（不再写死「明显的绿」）。 */
  function applyKeyPixels(d, p) {
    var kb = p.color;
    var maxDist = 441.6729559300637;
    var lim = p.similarity, soft = p.smoothness;
    for (var i = 0; i < d.length; i += 4) {
      var r = d[i], g = d[i + 1], b = d[i + 2];
      var dr = r - kb.r, dg = g - kb.g, db = b - kb.b;
      var dist = Math.sqrt(dr * dr + dg * dg + db * db) / maxDist;
      var a = 1;
      if (dist <= lim) a = 0;
      else if (soft > 0 && dist < lim + soft) a = (dist - lim) / soft;
      if (a <= 0) { d[i + 3] = 0; continue; }
      /* 色相明显不是底色 → 全不透明（和画布预览同一份判据，见 stage-model.js 的 keySolid） */
      if (keySolid(r, g, b, kb.r, kb.g, kb.b)) a = 1;
      /* 溢出比：绿边压到 max(r,b)，避免抠完一圈绿 */
      if (p.spill > 0 && g > Math.max(r, b)) {
        var target = Math.max(r, b);
        g = g + (target - g) * Math.min(1, p.spill);
      }
      var f = 1 + p.contrast;
      r = (r - 128) * f + 128 + p.brightness * 255;
      g = (g - 128) * f + 128 + p.brightness * 255;
      b = (b - 128) * f + 128 + p.brightness * 255;
      d[i] = clamp255(r);
      d[i + 1] = clamp255(g);
      d[i + 2] = clamp255(b);
      d[i + 3] = Math.max(0, Math.min(255, Math.round(255 * a * p.opacity)));
    }
  }

  function keyDraw(it) {
    var v = it.video, c = it.canvas, ctx = it.ctx;
    if (!c.width || !c.height) { it.raf = requestAnimationFrame(function () { keyDraw(it); }); return; }
    if (v.readyState >= 2 && v.videoWidth) {
      var vw = v.videoWidth, vh = v.videoHeight, cw = c.width, ch = c.height;
      var cover = it.fit === 'cover';
      var scale = cover ? Math.max(cw / vw, ch / vh) : Math.min(cw / vw, ch / vh);
      var dw = vw * scale, dh = vh * scale;
      ctx.clearRect(0, 0, cw, ch);
      ctx.drawImage(v, (cw - dw) / 2, (ch - dh) / 2, dw, dh);
      var img;
      try { img = ctx.getImageData(0, 0, cw, ch); } catch (e) { it.raf = requestAnimationFrame(function () { keyDraw(it); }); return; }
      applyKeyPixels(img.data, it.params);
      /* 和 keyGreen / 画布预览同一口径：抠色把人像内部抠穿的地方先补回来（2026-12 用户：
         「抠图穿透了」）。视频素材、图片素材都走这一条像素路径，别只补数字人那一层。 */
      fillAlphaHoles(img.data, cw, ch);
      ctx.putImageData(img, 0, 0);
    }
    it.raf = requestAnimationFrame(function () { keyDraw(it); });
  }

  /* 图片素材的抠像：静态图只画一次（加载完 / 重建时各一次），不挂 rAF。
     像素算法与视频共用 applyKeyPixels，参数口径一样（颜色 / 相似度 / 平滑度 / …）。 */
  function keyDrawImage(it) {
    var im = it && it.img, c = it && it.canvas, ctx = it && it.ctx;
    if (!im || !c || !ctx || !im.complete || !im.naturalWidth) return false;
    var vw = im.naturalWidth, vh = im.naturalHeight, cw = c.width, ch = c.height;
    if (!cw || !ch) return false;
    var cover = it.fit === 'cover';
    var scale = cover ? Math.max(cw / vw, ch / vh) : Math.min(cw / vw, ch / vh);
    var dw = vw * scale, dh = vh * scale;
    ctx.clearRect(0, 0, cw, ch);
    ctx.drawImage(im, (cw - dw) / 2, (ch - dh) / 2, dw, dh);
    var img;
    try { img = ctx.getImageData(0, 0, cw, ch); } catch (e) { return false; }
    applyKeyPixels(img.data, it.params);
    /* 静态图片同理：只画一次，填充的成本可以忽略（见 keyDraw / keyGreen） */
    fillAlphaHoles(img.data, cw, ch);
    ctx.putImageData(img, 0, 0);
    it.drawn = true;
    return true;
  }

  /* 舞台的像素盒子：窗口按画布比例 contain 居中；没有 canvasFrame（老后端）就整窗，行为不变 */
  function stageBox() {
    var w = window.innerWidth || 720;
    var h = window.innerHeight || 1280;
    var fw = Number(canvasFrame && canvasFrame.width) || 0;
    var fh = Number(canvasFrame && canvasFrame.height) || 0;
    if (!(fw > 0 && fh > 0)) return { left: 0, top: 0, width: w, height: h };
    var k = Math.min(w / fw, h / fh);
    var sw = Math.max(1, Math.round(fw * k));
    var sh = Math.max(1, Math.round(fh * k));
    return { left: Math.round((w - sw) / 2), top: Math.round((h - sh) / 2), width: sw, height: sh };
  }

  /* ── 浏览器里的窗口比例锁 ──
     外壳（Electron 的绿幕窗口）有 will-resize + electron/wall-ratio.cjs 锁形状，浏览器弹窗
     没有任何约束：要 1080x1920 时 Chrome 把高度夹到屏幕可用高（用户现场 1080x946，比例 1.14），
     stageBox() 按画布比例 contain 之后只剩中间一条，两侧露出背景底色——用户报的
     「直播间设置里视频已经铺满画布，直播窗口两侧还有白边」就是这个（2026-12 截图）。
     这里只把**视口**收回画布比例，不动 contain 语义（改成 cover 会裁掉约 25% 的脸）。
     预览 iframe 撑的是主界面里的框，绝不能改它的窗口大小。 */
  var VP_TRIES = 0;        /* 试了几次没生效：浏览器不给脚本改窗口就放弃，别每 3 秒抖一下 */
  var VP_LOCKED = false;
  var VP_PENDING = false;  /* resizeTo 之后等结果的那 0.6 秒 */
  var VP_SIG = '';         /* 画布比例换了（用户在设置里改「画面比率」）就重新开始试 */
  function relockViewport() {
    if (IS_SHELL || PREVIEW || VP_LOCKED || VP_PENDING) return;
    var fw = Number(canvasFrame && canvasFrame.width) || 0;
    var fh = Number(canvasFrame && canvasFrame.height) || 0;
    var sig = fw + 'x' + fh;
    if (sig !== VP_SIG) {
      VP_SIG = sig;
      VP_TRIES = 0;
      VP_LOCKED = false;
    }
    var iw = window.innerWidth || 0;
    var ih = window.innerHeight || 0;
    var frameW = Math.max(0, (window.outerWidth || iw) - iw);
    var frameH = Math.max(0, (window.outerHeight || ih) - ih);
    var scr = window.screen || {};
    var target = lockViewport({
      width: iw,
      height: ih,
      frame: canvasFrame,
      frameWidth: frameW,
      frameHeight: frameH,
      maxWidth: scr.availWidth || 0,
      maxHeight: scr.availHeight || 0
    });
    if (!target) return;
    VP_PENDING = true;
    var before = iw + 'x' + ih;
    try {
      window.resizeTo(target.width + frameW, target.height + frameH);
    } catch (e) {
      VP_LOCKED = true;
      VP_PENDING = false;
      return;
    }
    /* 看结果：尺寸没变说明浏览器不认（不是脚本开的窗 / 被策略挡住），两次就当它不支持 */
    setTimeout(function () {
      VP_PENDING = false;
      if ((window.innerWidth + 'x' + window.innerHeight) === before) {
        VP_TRIES += 1;
        if (VP_TRIES >= 2) {
          VP_LOCKED = true;
          wallLog('窗口比例纠正没生效（浏览器不允许脚本改窗口大小），保持原样');
        }
      }
    }, 600);
  }

  function layoutStage() {
    var box = stageBox();
    if (stageEl) {
      stageEl.style.left = box.left + 'px';
      stageEl.style.top = box.top + 'px';
      stageEl.style.width = box.width + 'px';
      stageEl.style.height = box.height + 'px';
    }
    return box;
  }
  /* 旋转角度只认 0/90/180/270（和客户端 lib/canvas.js 的 normalizeRotation 同口径） */
  function scnRotation(l) {
    var n = Number(l && l.rotation) || 0;
    var v = (Math.round(n / 90) * 90) % 360;
    return v < 0 ? v + 360 : v;
  }
  /* 把「旋转 / 镜像」作用到盒子里的画面上——和 MtCanvasStage.mediaStyle 同一个算法：
     转 90°/270° 时视觉宽高已经换过来，画面要按「盒子的高 × 盒子的宽」摆好再原地转，
     转完正好铺满盒子（否则会溢出盒子或者缩在中间露边）。 */
  function applyMediaTransform(media, l, box) {
    var rot = scnRotation(l);
    if (rot === 90 || rot === 270) {
      var boxW = Math.max(1, box.width * (Number(l.w) || 10) / 100);
      var boxH = Math.max(1, box.height * (Number(l.h) || 10) / 100);
      var rw = Math.max(1, Math.min(1000, (boxH / boxW) * 100));
      var rh = Math.max(1, Math.min(1000, (boxW / boxH) * 100));
      media.style.left = ((100 - rw) / 2).toFixed(3) + '%';
      media.style.top = ((100 - rh) / 2).toFixed(3) + '%';
      media.style.width = rw.toFixed(3) + '%';
      media.style.height = rh.toFixed(3) + '%';
    } else {
      /* 原地更新槽位时必须把旋转态残留的尺寸还原，否则转回 0° 画面还是转着时的窄条 */
      media.style.left = '0';
      media.style.top = '0';
      media.style.width = '100%';
      media.style.height = '100%';
    }
    var parts = [];
    if (rot) parts.push('rotate(' + rot + 'deg)');
    var fx = l.flipX ? -1 : 1;
    var fy = l.flipY ? -1 : 1;
    if (fx !== 1 || fy !== 1) parts.push('scale(' + fx + ',' + fy + ')');
    media.style.transform = parts.length ? parts.join(' ') : '';
  }

  /* 绿幕抠像用的 canvas 尺寸：按舞台（不是窗口）的像素算，窗口比例不对时画面才不会被拉变形。
     视频 / 图片两条分支共用，别各写一份。 */
  function sceneKeyCanvas(l, box) {
    var kc = document.createElement('canvas');
    kc.className = 'scn-media';
    var kcRot = scnRotation(l);
    var boxW = Math.max(1, box.width * Number(l.w || 10) / 100);
    var boxH = Math.max(1, box.height * Number(l.h || 10) / 100);
    if (kcRot === 90 || kcRot === 270) { var kSwap = boxW; boxW = boxH; boxH = kSwap; }
    var capW = Math.min(640, Math.round(boxW));
    var kScale = capW / boxW;
    kc.width = capW;
    kc.height = Math.max(1, Math.round(boxH * kScale));
    return kc;
  }

  /* 只改中控台「播放音量」时画布图层不重建（签名没变），这里把已在播的素材视频增益重算一遍 */
  function refreshLayerVideoGains() {
    if (!stageEl) return;
    var list = stageEl.querySelectorAll('video');
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (typeof el.__livestreamBaseGain !== 'number') continue;
      setVideoGain(el, videoGainOf(playVolume, el.__livestreamBaseGain));
    }
  }

  /* 槽位 key：优先图层 id；没 id 的旧数据按类型退化，避免和别的层互相顶掉 */
  function slotKeyOf(l) {
    if (!l) return '';
    return l.id == null ? ('type:' + String(l.type || 'unknown')) : String(l.id);
  }

  function sceneTextStyle(el, l, box) {
    var unit = box.width / 1000;
    el.textContent = String(l.text || '');
    el.style.color = String(l.color || '#ffffff');
    el.style.fontSize = (unit * Number(l.fontSize || 28)) + 'px';
    el.style.fontFamily = SCENE_FONTS[l.fontFamily] || SCENE_FONTS.noto;
    /* 描边和主界面画布同一套：-webkit-text-stroke + paint-order: stroke fill */
    var strokeW = Number(l.strokeWidth || 0);
    if (strokeW > 0) {
      el.style.webkitTextStrokeWidth = (unit * strokeW) + 'px';
      el.style.webkitTextStrokeColor = String(l.strokeColor || '#000000');
      el.style.paintOrder = 'stroke fill';
    } else {
      el.style.webkitTextStrokeWidth = '';
    }
  }

  /* 蒙版 / 位置 / 层级：外盒 .scn 的几何，原地改动时复用（每次先复位 clip / mask，删掉蒙版要能清掉） */
  function applyLayerBox(boxEl, l, box) {
    boxEl.style.left = Number(l.x || 0) + '%';
    boxEl.style.top = Number(l.y || 0) + '%';
    boxEl.style.width = Number(l.w || 10) + '%';
    boxEl.style.height = Number(l.h || 10) + '%';
    boxEl.style.opacity = String(l.opacity == null ? 1 : l.opacity);
    boxEl.style.zIndex = String(Number(l.z || 1));
    boxEl.style.clipPath = '';
    boxEl.style.removeProperty('-webkit-mask-image');
    boxEl.style.removeProperty('mask-image');
    /* 蒙版（2026-12）：主界面「素材菜单 › 蒙版」，和预览同一份 fx-model。
       圆形 / 椭圆要按「图层框的像素」算正圆（和 MtCanvasStage 的 layerBoxPx 同口径：短边取直径，
       旋转 90°/270° 时宽高对调），羽化 > 0 再挂一条 -webkit-mask-image。 */
    var mRot = scnRotation(l);
    var mBoxW = Math.max(1, box.width * (Number(l.w) || 10) / 100);
    var mBoxH = Math.max(1, box.height * (Number(l.h) || 10) / 100);
    if (mRot === 90 || mRot === 270) { var mSwap = mBoxW; mBoxW = mBoxH; mBoxH = mSwap; }
    var mFx = fxMask(l, { w: mBoxW, h: mBoxH });
    if (mFx && mFx.clip) boxEl.style.clipPath = mFx.clip;
    if (mFx && mFx.mask) {
      boxEl.style.setProperty('-webkit-mask-image', mFx.mask);
      boxEl.style.setProperty('mask-image', mFx.mask);
    }
  }

  /* 素材效果 + 旋转 / 镜像：挂在「画面」上而不是外盒上（蒙版的 clip-path 在外盒，两套几何互不干扰） */
  function applyLayerPresentation(media, l, box) {
    var fxCss = fxFilter(l, {});
    media.style.filter = fxCss || '';
    applyMediaTransform(media, l, box);
  }

  /* 建一层的画面 DOM（内容 / 解码器）。res 收集这层占用的定时器与隐藏解码元素，
     槽位换内容 / 删层时由 disposeSlotResources 统一收掉。 */
  function createLayerMedia(l, box, holdSceneVideo, res) {
    var el;
    if (l.type === 'text') {
      el = document.createElement('div');
      el.className = 'scn-media scn-text';
      sceneTextStyle(el, l, box);
    } else if (l.type === 'video') {
      if (l.keyEnabled && l.url) {
        /* 绿幕视频：<video> 只负责解码（藏起来），画面每帧画到 canvas 上抠掉底色 */
        var kv = document.createElement('video');
        kv.src = String(l.url || '');
        kv.loop = l.loop !== false;
        kv.muted = true;
        /* 覆盖层（队列视频）在放时新加的图层也不要自己起播：停到覆盖层收掉再放 */
        kv.autoplay = !holdSceneVideo;
        if (holdSceneVideo) kv.__pausedForBusy = true;
        kv.playsInline = true;
        kv.preload = 'auto';
        kv.style.display = 'none';
        stageEl.appendChild(kv);
        var kc = sceneKeyCanvas(l, box);
        var keyIt = {
          video: kv, canvas: kc, ctx: kc.getContext('2d'),
          fit: l.fit === 'cover' ? 'cover' : 'contain', params: keyParams(l), raf: 0
        };
        SCENE_KEYS.push(keyIt);
        if (res) res.push({ kind: 'keyvideo', it: keyIt });
        requestAnimationFrame(function () { keyDraw(keyIt); });
        el = kc;
      } else {
        el = document.createElement('video');
        el.className = 'scn-media';
        el.dataset.scnLayerId = String(l.id || '');
        el.src = String(l.url || '');
        el.autoplay = !holdSceneVideo;
        if (holdSceneVideo) el.__pausedForBusy = true;
        el.loop = l.loop !== false;
        el.__wantMuted = l.muted !== false;
        /* 叠加层正在播：新建/重建的这一层也必须跟着静音，别因为一次重排又冒出两路声 */
        el.muted = busy ? true : el.__wantMuted;
        el.playsInline = true;
        el.preload = 'auto';
        el.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
        /* 图层自己的音量（0~100）只是相对音量；全局再乘中控台「播放音量」（见 setVideoGain） */
        var layerVol = (l.volume === null || l.volume === undefined) ? 100 : Number(l.volume);
        if (!isFinite(layerVol)) layerVol = 100;
        el.__livestreamBaseGain = Math.max(0, Math.min(100, layerVol)) / 100;
        setVideoGain(el, videoGainOf(playVolume, el.__livestreamBaseGain));
      }
    } else if (l.type === 'phone') {
      /* 手机摄像头（2026-12 方案 B）：画面是主服务转发的 MJPEG，后端已经把地址放进 l.url。
         <img> 挂上就不再动，浏览器自己把新帧画进去；手机没连上时那条连接会挂住等第一帧，
         所以不会出现碎图（要提示的是「等手机」，由 syncPhoneTip 负责）。 */
      el = document.createElement('img');
      el.className = 'scn-media scn-phone';
      el.alt = '';
      el.draggable = false;
      el.src = String(l.url || '/api/phone/stream');
      el.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
    } else if (isLiveLayer(l)) {
      /* 摄像头 / 投屏（2026-12）：画面在设备上，图层里没有 src，流由 media-source.js 开。
         这里 <video> 只是显示屏；出声一律走 Broadcaster（项目硬约束），所以恒静音。 */
      el = document.createElement('video');
      el.className = 'scn-media scn-live';
      el.autoplay = true;
      el.muted = true;
      el.playsInline = true;
      el.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
      attachLive(el, l, function (msg) {
        /* 打不开（没授权 / 被别的程序占着 / 没有设备）：框里摆提示，别留一块永远黑着的画面 */
        var tip = document.createElement('div');
        tip.className = 'scn-media scn-live-tip';
        tip.textContent = msg;
        if (el && el.parentNode) el.parentNode.insertBefore(tip, el);
        if (el) el.style.visibility = 'hidden';
      });
    } else if (l.type === 'image' && l.keyEnabled && l.url) {
      /* 图片素材的绿幕抠图：隐藏的 <img> 只负责解码，画面画到 canvas 上抠掉底色。
         静态图不用每帧重画；拖动素材 / 改参数会整块重建，重建时自然重画一次。 */
      var ki = document.createElement('img');
      ki.src = String(l.url || '');
      ki.alt = '';
      ki.draggable = false;
      ki.style.display = 'none';
      stageEl.appendChild(ki);
      var ic = sceneKeyCanvas(l, box);
      var imgIt = {
        img: ki, canvas: ic, ctx: ic.getContext('2d'),
        fit: l.fit === 'cover' ? 'cover' : 'contain', params: keyParams(l), drawn: false
      };
      SCENE_IMG_KEYS.push(imgIt);
      if (res) res.push({ kind: 'keyimg', it: imgIt });
      ki.addEventListener('load', function () { keyDrawImage(imgIt); });
      keyDrawImage(imgIt);
      el = ic;
    } else if (l.type === 'slideshow' && (l.slides || []).length) {
      /* 图像幻灯片：一个盒子（位置 / 旋转在这里）里叠两层 <img>，旧图垫底、新图叠化进来；
         换页由 startSceneSlides 的定时器推（slideMode 手动就不自动翻） */
      el = document.createElement('div');
      el.className = 'scn-media scn-slides';
      el.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
      var slideIt = startSceneSlides(l, el);
      if (res && slideIt) res.push({ kind: 'slide', it: slideIt });
    } else {
      el = document.createElement('img');
      el.className = 'scn-media';
      el.src = String(l.url || '');
      el.alt = '';
      el.draggable = false;
      el.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
    }
    return el;
  }

  /* 收掉一个槽位画面背后的资源：抠像解码循环 / 隐藏 video|img / 幻灯片定时器。
     不做这一步，槽位换内容后旧定时器还会往摘掉的 <img> 上换页、旧解码器还在吃 CPU。 */
  function disposeSlotResources(res) {
    if (!res || !res.length) return;
    res.forEach(function (r) {
      if (!r || !r.it) return;
      var it = r.it;
      if (r.kind === 'keyvideo') {
        if (it.raf) { try { cancelAnimationFrame(it.raf); } catch (e) {} }
        try { it.video.pause(); } catch (e) {}
        try { if (it.video && it.video.parentNode) it.video.parentNode.removeChild(it.video); } catch (e) {}
        var ki = SCENE_KEYS.indexOf(it);
        if (ki >= 0) SCENE_KEYS.splice(ki, 1);
      } else if (r.kind === 'keyimg') {
        try { if (it.img && it.img.parentNode) it.img.parentNode.removeChild(it.img); } catch (e) {}
        var ii = SCENE_IMG_KEYS.indexOf(it);
        if (ii >= 0) SCENE_IMG_KEYS.splice(ii, 1);
      } else if (r.kind === 'slide') {
        if (it.timer) clearTimeout(it.timer);
        if (it.animTimer) clearTimeout(it.animTimer);
        var si = SCENE_SLIDES.indexOf(it);
        if (si >= 0) SCENE_SLIDES.splice(si, 1);
      }
    });
    res.length = 0;
  }

  /* 内容没变的槽位原地刷新（文字 / 视频属性 / 音量），不重建 DOM */
  function refreshSlotMediaInPlace(node, l, box, holdSceneVideo) {
    var media = node.mediaEl;
    if (!media) return;
    if (l.type === 'text') {
      sceneTextStyle(media, l, box);
    } else if (l.type === 'video' && !(l.keyEnabled && l.url)) {
      media.loop = l.loop !== false;
      media.__wantMuted = l.muted !== false;
      media.muted = busy ? true : media.__wantMuted;
      media.style.objectFit = l.fit === 'cover' ? 'cover' : 'contain';
      var layerVol = (l.volume === null || l.volume === undefined) ? 100 : Number(l.volume);
      if (!isFinite(layerVol)) layerVol = 100;
      media.__livestreamBaseGain = Math.max(0, Math.min(100, layerVol)) / 100;
      setVideoGain(media, videoGainOf(playVolume, media.__livestreamBaseGain));
      if (holdSceneVideo && !media.paused) {
        try { media.pause(); } catch (e) {}
        media.__pausedForBusy = true;
      }
    }
  }

  /* 场景同步收尾：记已出现图层、清幻灯片位置表、框 / 数字人跟随 */
  function finishSceneSync() {
    /* 记下这一场已经出现过的图层：下一轮重建只有「新加的」才放进场动画 */
    seenLayerIds = {};
    lastCanvasLayers.forEach(function (l) { if (l && l.id) seenLayerIds[l.id] = 1; });
    /* 幻灯片的位置表只留还在的图层：删掉的素材不能在表里越积越多 */
    var alive = {};
    lastCanvasLayers.forEach(function (l) { if (l && l.id) alive[l.id] = 1; });
    Object.keys(SLIDE_POS).forEach(function (id) { if (!alive[id]) delete SLIDE_POS[id]; });
    /* 框变了（画布上摆了数字人 / 拖过它）：数字人立刻跟过去 */
    applyView();
    syncDh();
  }

  /* 同一场的原地更新：槽位按图层 id 对齐，位置 / 蒙版 / 滤镜原地改；只有内容（mediaKey）变了才在槽位里
     双缓冲换画面（旧画面留到转场结束）。删掉的槽位收资源并摘掉盒子，新加的槽位建盒子并放入场动画。 */
  function syncSceneSlots(layers, box, holdSceneVideo) {
    var byId = {};
    (layers || []).forEach(function (l) {
      if (!l || !l.type || l.type === 'avatar') return;
      byId[slotKeyOf(l)] = l;
    });
    Object.keys(slotNodes).forEach(function (id) {
      if (byId[id]) return;
      var node = slotNodes[id];
      disposeSlotResources(node.res);
      if (node.boxEl && node.boxEl.parentNode) node.boxEl.parentNode.removeChild(node.boxEl);
      delete slotNodes[id];
    });
    (layers || []).forEach(function (l) {
      if (!l || !l.type || l.type === 'avatar') return;
      /* 内层画面管旋转 / 镜像（旋转算法见 applyMediaTransform） */
      var id = slotKeyOf(l);
      var node = slotNodes[id];
      if (!node) {
        var res = [];
        var el = createLayerMedia(l, box, holdSceneVideo, res);
        var newBox = document.createElement('div');
        newBox.className = 'scn';
        applyLayerBox(newBox, l, box);
        applyLayerPresentation(el, l, box);
        /* 入场转场只给新出现的图层放 */
        if (TRANS_CLASS[l.transKey] && !seenLayerIds[l.id]) {
          var anim = animateSlotIn(newBox, l.transKey, { duration: SLOT_TRANS_MS });
          if (!anim) newBox.classList.add(TRANS_CLASS[l.transKey]);
        }
        newBox.appendChild(el);
        sceneWrapEl.appendChild(newBox);
        slotNodes[id] = { boxEl: newBox, mediaEl: el, mediaKey: mediaKey(l), res: res };
        if (WALL_HIDDEN) {
          var vids = newBox.querySelectorAll('video');
          for (var vi = 0; vi < vids.length; vi++) {
            try { vids[vi].pause(); } catch (e) {}
            HIDDEN_PAUSED.push(vids[vi]);
          }
        }
        return;
      }
      applyLayerBox(node.boxEl, l, box);
      var k = mediaKey(l);
      if (k === node.mediaKey) {
        /* 只是排版 / 效果变了：原地更新，不重建元素 */
        applyLayerPresentation(node.mediaEl, l, box);
        refreshSlotMediaInPlace(node, l, box, holdSceneVideo);
        return;
      }
      /* 内容换了：槽位内双缓冲换画面（老画面留着淡出，等新画面动画结束再收） */
      var newRes = [];
      var newEl = createLayerMedia(l, box, holdSceneVideo, newRes);
      applyLayerPresentation(newEl, l, box);
      var oldRes = node.res;
      var oldEl = node.mediaEl;
      node.mediaEl = newEl;
      node.mediaKey = k;
      node.res = newRes;
      var transKey = TRANS_CLASS[l.transKey] ? l.transKey : 'fade';
      swapSlotMedia(node.boxEl, oldEl, newEl, transKey, { duration: SLOT_TRANS_MS });
      disposeSlotResources(oldRes);
      if (WALL_HIDDEN) {
        var nv = newEl && newEl.tagName === 'VIDEO' ? [newEl] : [];
        for (var ni = 0; ni < nv.length; ni++) {
          try { nv[ni].pause(); } catch (e) {}
          HIDDEN_PAUSED.push(nv[ni]);
        }
      }
    });
    /* 场景 / 素材重建后，队列覆盖层对齐的「主视频框」要重新量一次 */
    QUEUE_BASE_CACHE.at = -1e9;
    /* 摄像头 / 投屏的流按「采集参数」缓存在 media-source 里，缓存本身是必要的（见那个文件头），
       但没人收：素材删掉、换设备、换掉这个场景之后，旧的流还在开——摄像头灯一直亮、投屏一直编码。
       这里按这一轮真正用到的 key 收一遍，其余一律停掉。 */
    releaseStaleLive(lastCanvasLayers.filter(function (l) { return isLiveLayer(l); }).map(liveKeyOf));
    finishSceneSync();
  }

  /* 整场重建（换场 / 首次 / resize / 拿不到布局模板时的全量 canvasLayers 兜底） */
  function rebuildScene(force, holdSceneVideo, box) {
    stopSceneKeys();
    Object.keys(slotNodes).forEach(function (id) { disposeSlotResources(slotNodes[id].res); });
    slotNodes = {};
    /* 每次重建都建一个新容器：切场景时旧容器留在原地当「残影」淡出、新容器进场，
       以前是直接清空 stageEl（= 硬切，用户报「切场景太生硬」）。
       抠像用的隐藏 <video> 仍挂 stageEl（不进容器），由 stopSceneKeys 自己收。 */
    var prevWrap = stageEl.querySelector('.scn-scene');
    var wrap = document.createElement('div');
    wrap.className = 'scn-scene';
    /* force = 窗口尺寸变了（resize）：必须立刻重排，不放过渡也不要残影 */
    var isSceneSwap = !!prevWrap && !force;
    lastCanvasLayers.forEach(function (l) {
      if (!l || !l.type) return;
      if (l.type === 'avatar') return;   /* 数字人本身由 #dh / #dhc 负责画，这里只给它的框定位 */
      var res = [];
      var el = createLayerMedia(l, box, holdSceneVideo, res);
      /* 两层：外层盒子管位置 / 大小 / 层级 / 透明度，内层画面管旋转 / 镜像 */
      var boxEl = document.createElement('div');
      boxEl.className = 'scn';
      applyLayerBox(boxEl, l, box);
      applyLayerPresentation(el, l, box);
      /* 入场转场只给新出现的图层放（换场景算全部新）：拖动素材也会整块重建，逐次重放就成了闪烁 */
      if (TRANS_CLASS[l.transKey] && (isSceneSwap || !seenLayerIds[l.id])) {
        var anim = animateSlotIn(boxEl, l.transKey, { duration: SLOT_TRANS_MS });
        if (!anim) boxEl.classList.add(TRANS_CLASS[l.transKey]);
      }
      boxEl.appendChild(el);
      wrap.appendChild(boxEl);
      slotNodes[slotKeyOf(l)] = { boxEl: boxEl, mediaEl: el, mediaKey: mediaKey(l), res: res };
    });
    stageEl.appendChild(wrap);
    sceneWrapEl = wrap;
    renderedSceneId = curSceneId;
    /* 窗口藏着的时候重建出来的图层也不许自己出声：autoplay 会立刻开始放。
       先按下去记进 HIDDEN_PAUSED，露出来时和别的一起从 0 秒重播。 */
    if (WALL_HIDDEN) {
      var quiet = wrap.querySelectorAll('video');
      for (var qi = 0; qi < quiet.length; qi++) {
        try { quiet[qi].pause(); } catch (e) {}
        HIDDEN_PAUSED.push(quiet[qi]);
      }
    }
    releaseStaleLive(lastCanvasLayers.filter(function (l) { return isLiveLayer(l); }).map(liveKeyOf));
    /* 换场直接换：旧容器立刻摘掉（切场景的过渡动画 2026-12-03 已下线，见上面 curSceneId 那段）。
       摘之前先把里面的 <video> 停掉：元素从 DOM 删掉不等于停止播放，Chromium 会继续出声，
       用户听到的就是「切个场景 / 再显示一次窗口，声音多了一路」（2026-12 报障）。 */
    silenceVideosIn(prevWrap);
    if (prevWrap && prevWrap.parentNode) prevWrap.parentNode.removeChild(prevWrap);
    /* 场景 / 素材重建后，队列覆盖层对齐的「主视频框」要重新量一次 */
    QUEUE_BASE_CACHE.at = -1e9;
    finishSceneSync();
  }

  function renderScene(layers, force) {
    /* 这一拍队列视频是不是在放：新建的图层视频按它决定先不放，别在覆盖层底下
       又起来一路（2026-12-25 用户：直播间原来的视频要让位给关键词 / 礼物视频） */
    var holdSceneVideo = !PREVIEW && !!(LAST_STATE && LAST_STATE.playing);
    /* solo 预览（数字人管理 › 数字人画面）也不建画布素材：apply() 已经短路，这里再兜一道，
       免得 resize 之类的其它调用点又把场景视频建起来（视频元素 autoplay 就会播）。 */
    if (SOLO) {
      lastCanvasLayers = [];
      return;
    }
    /* 取景框（?only=dh）不建任何画布素材：这一页只负责数字人本人。见 apply() 的同名短路。 */
    if (ONLY_DH) {
      lastCanvasLayers = [];
      AVATAR_LAYER = pickAvatarLayer(layers);
      applyView();
      syncDh();
      return;
    }
    lastCanvasLayers = layers || [];
    /* 数字人素材只当「取景框」：挑出 z 最大的那一层（画布上只允许一个），下面不替它建 DOM */
    AVATAR_LAYER = null;
    lastCanvasLayers.forEach(function (l) {
      if (l && l.type === 'avatar' && (!AVATAR_LAYER || Number(l.z || 1) >= Number(AVATAR_LAYER.z || 1))) AVATAR_LAYER = l;
    });
    /* 签名带上场景 id：切到图层一模一样的一场（两张空场景 / 同一份图）光看图层看不出换场 */
    var sig = curSceneId + '|' + JSON.stringify(lastCanvasLayers);
    if (!force && sig === sceneSig) return;
    sceneSig = sig;
    if (!sceneEl || !stageEl) return;
    var box = layoutStage();
    /* 同一场（不是强制重排）且槽位表还在：走原地槽位同步（双缓冲换画面，不重建整场） */
    var sameScene = !force && renderedSceneId === curSceneId && sceneWrapEl
      && sceneWrapEl.parentNode === stageEl && Object.keys(slotNodes).length > 0;
    if (sameScene) syncSceneSlots(lastCanvasLayers, box, holdSceneVideo);
    else rebuildScene(!!force, holdSceneVideo, box);
  }

  /* 窗口被拖动改变大小时舞台和字号都要跟着重算（整块重排一次）；
     浏览器里顺手把视口比例拉回画布比例——拖的过程中别一边拖一边 resizeTo，停手 400ms 再纠正。 */
  var vpTimer = null;
  var sceneResizeTimer = null;
  window.addEventListener('resize', function () {
    /* 舞台尺寸必须马上跟，否则拖动过程中素材就错位 */
    layoutStage();
    /* 整块重排要重建每一层（<video> 重新 load 从头播、幻灯片的 timer 重起），
       拖动时每个 resize 事件做一次 = 视频一直在第 0 秒重来 + CPU 打满。
       停手 250ms 再重建一次（relockViewport 在 400ms，重建先于它）。 */
    if (sceneResizeTimer) clearTimeout(sceneResizeTimer);
    sceneResizeTimer = setTimeout(function () {
      sceneResizeTimer = null;
      renderScene(lastCanvasLayers, true);
    }, 250);
    if (vpTimer) clearTimeout(vpTimer);
    vpTimer = setTimeout(function () {
      vpTimer = null;
      relockViewport();
    }, 400);
  });

  /* 外壳（Electron 的绿幕窗口）里必须保持透明，浏览器标签页里给深色底：
     判断依据是 Electron 的 UA 带 "Electron/"。 */
  var IS_SHELL = /Electron/i.test((typeof navigator !== 'undefined' && navigator.userAgent) || '');
  if (IS_SHELL) {
    document.documentElement.style.background = 'transparent';
    document.body.style.background = 'transparent';
  }

  /* 2026-12-03 用户（截图圈住「黑场 / 静音」）：「上面圈起来的去掉，后端功能也去掉」——
     黑场遮罩、静音开关、以及更早的暂停 / 重播 / 刷新窗口命令通道，整套从窗口这边撤掉；
     窗口现在只执行 wall_state 里的播放 / 画布 / 背景字段。 */

  /* 场景预热（2026-12 用户：「切场景预热」）：后端把其它场景的图片地址一起发下来（canvasWarm），
     这里用 new Image() 提前抓一遍——切过去时图片已在缓存里，不会先白一块再出图。
     只预热图片：视频不在这里拉（切场景不该顺带拉几十 MB）。 */
  var WARMED = Object.create(null);
  function warmScenes(list) {
    if (!Array.isArray(list)) return;
    for (var i = 0; i < list.length; i++) {
      var u = String(list[i] || '');
      if (!u || WARMED[u]) continue;
      WARMED[u] = true;
      try {
        var im = new Image();
        im.decoding = 'async';
        im.src = u;
      } catch (e) {}
    }
  }

  /* 窗口关闭 / 刷新时把摄像头和投屏的流停掉：Electron 销毁渲染进程会顺手收，
     但主播在普通浏览器标签页里刷新时不收，设备就一直被占着（再打开提示"被其它程序占用"）。 */
  window.addEventListener('pagehide', function () { releaseAllLive(); });

  /* 状态真的变了才重排（2026-12）：窗口每 3 秒轮询一次，apply 里要重算舞台、重设背景、重排字体，
     画面明明一模一样却每轮都白忙一次——低配机器上能看到文字轻微抖动，也白费 CPU。
     这里只跳过「除 checkedAt 外一个字段都没变」的情况；窗口 resize 有自己的强制重排，
     一次性命令（replay/reload）和回执字段都在签名里，不会漏执行。 */
  var lastApplySig = '';
  function stateSig(s) {
    var copy = {};
    for (var k in s) {
      /* serverNow 每拍都在变，进签名会让每次心跳都当成新状态重排一遍 */
      if (!Object.prototype.hasOwnProperty.call(s, k) || k === 'checkedAt' || k === 'serverNow') continue;
      copy[k] = s[k];
    }
    try { return JSON.stringify(copy); } catch (e) { return ''; }
  }

  /* 手机摄像头：没连上时舞台上那句提示（2026-12 方案 B）。
     挂在 #scn-stage 上而不是每场重建的 .scn-scene 里，换场景不会把它一起删掉。 */
  function syncPhoneTip(info) {
    var online = !!(info && info.connected);
    var hasPhone = (lastCanvasLayers || []).some(function (l) {
      return l && l.type === 'phone' && !l.hidden;
    });
    var tip = document.getElementById('phone-tip');
    if (!hasPhone || online) {
      if (tip && tip.parentNode) tip.parentNode.removeChild(tip);
      return;
    }
    if (!tip) {
      tip = document.createElement('div');
      tip.id = 'phone-tip';
      tip.className = 'scn-phone-tip';
      tip.textContent = '等待手机画面：在「直播间 › 添加素材 › 手机摄像头」里扫码';
      (stageEl || document.body).appendChild(tip);
    }
  }

  /* ── 服务端时钟锚点 + 本地 cue 时间线（2026-12 直播窗口运行时）──────────────
     后端在 wall_playback 里给「这一条什么时候开始」（startAt 服务端毫秒）+ serverNow；
     窗口用本地单调钟校准出偏移，到点自己精确起播。心跳 / 状态只做兜底与校验。 */
  var PLAYBACK_PLAN = null;
  var LAST_LAYOUT = null;
  var LAYOUT_VERSION = '';
  var LAYOUT_FETCH_VERSION = '';
  var LAYOUT_FETCHING = false;
  var PLAYBACK_FETCH_VERSION = '';
  var PLAYBACK_FETCHING = false;
  var CUE_TIMELINE = createCueTimeline({
    onCue: function (cue) { firePlaybackCue(cue); }
  });
  function wallNow() { return CUE_TIMELINE.serverNow(); }
  var LAST_CLOCK_ANCHOR = 0;
  function syncServerClock(serverNow) {
    if (serverNow == null) return;
    var v = Number(serverNow);
    if (!isFinite(v) || v <= 0) return;
    /* 只接受更新的时钟锚点：同一份状态被 cue / 回放重放时，里面的 serverNow 是旧的，
       拿旧值重设偏移会把本地时钟往回拨，cue 到点判断就乱了。 */
    if (v <= LAST_CLOCK_ANCHOR) return;
    LAST_CLOCK_ANCHOR = v;
    CUE_TIMELINE.setClock(v);
  }
  function cueStartAtFor(seq) {
    if (!PLAYBACK_PLAN || !Array.isArray(PLAYBACK_PLAN.cues)) return 0;
    for (var i = 0; i < PLAYBACK_PLAN.cues.length; i++) {
      var c = PLAYBACK_PLAN.cues[i];
      if (c && c.kind === 'video' && Number(c.seq) === Number(seq)) return Number(c.startAt) || 0;
    }
    return 0;
  }
  function syncPlanWithState(s) {
    if (!PLAYBACK_PLAN || !s || !s.playbackVersion) return;
    /* 同一个版本的计划：以 state 的播放字段为准（停止 / 队列空了要立刻反映到计划里） */
    if (String(s.playbackVersion) === String(PLAYBACK_PLAN.version || '')) {
      PLAYBACK_PLAN.playing = !!s.playing;
      PLAYBACK_PLAN.seq = Number(s.seq);
      PLAYBACK_PLAN.queueNextVideo = !!s.queueNextVideo;
      /* 状态说已经停了：计划里的 cue 到点也不能再起播（firePlaybackCue 会看 plan.playing） */
      if (!s.playing) CUE_TIMELINE.clear();
    }
  }
  /* 把一条播放计划里的 video cue 套到最近一次状态上，走同一套 apply 渲染逻辑 */
  function cueState(cue, plan) {
    var st = Object.assign({}, LAST_STATE || {});
    st.playing = true;
    st.seq = cue.seq;
    st.url = cue.url;
    st.loop = !!cue.loop;
    if (cue.source) st.source = cue.source;
    if (cue.fit) st.fit = cue.fit;
    if (cue.frame) st.queueVideoFrame = cue.frame;
    if (cue.trans) st.queueVideoTrans = cue.trans;
    st.queueNextVideo = !!(plan && plan.queueNextVideo);
    if (plan && plan.version) st.playbackVersion = plan.version;
    return st;
  }
  function firePlaybackCue(cue) {
    if (!cue || cue.kind !== 'video') return;
    if (!PLAYBACK_PLAN || !PLAYBACK_PLAN.playing) return;
    if (!LAST_STATE) { pollPulse(); return; }
    var st = cueState(cue, PLAYBACK_PLAN);
    apply(st, false, true);
    startQueueVideoNow(st);
  }
  function applyPlayback(plan) {
    if (!plan || typeof plan !== 'object') return;
    PLAYBACK_PLAN = plan;
    syncServerClock(plan.serverNow);
    CUE_TIMELINE.applyPlan(plan);
    var cues = Array.isArray(plan.cues) ? plan.cues : [];
    var cue = null;
    for (var i = 0; i < cues.length; i++) {
      if (cues[i] && cues[i].kind === 'video') cue = cues[i];
    }
    if (plan.playing && cue) {
      if (!LAST_STATE) { pollPulse(); return; }
      apply(cueState(cue, plan));
    } else if (!plan.playing && LAST_STATE && LAST_STATE.playing) {
      var st2 = Object.assign({}, LAST_STATE);
      st2.playing = false;
      st2.url = '';
      st2.queueNextVideo = !!plan.queueNextVideo;
      st2.playbackVersion = plan.version;
      apply(st2);
    }
  }
  function fetchPlaybackPlan(version) {
    if (PLAYBACK_FETCHING) return;
    if (version && PLAYBACK_FETCH_VERSION === String(version)) return;
    PLAYBACK_FETCHING = true;
    PLAYBACK_FETCH_VERSION = String(version || '');
    fetch('/api/video/wall/playback', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        PLAYBACK_FETCHING = false;
        if (d && d.plan) applyPlayback(d.plan);
      })
      .catch(function () {
        PLAYBACK_FETCHING = false;
        PLAYBACK_FETCH_VERSION = '';
      });
  }
  function mergeLayoutLayers(layout) {
    var slots = {};
    var tplSlots = layout.template && Array.isArray(layout.template.slots) ? layout.template.slots : [];
    tplSlots.forEach(function (sl) { if (sl && sl.id != null) slots[String(sl.id)] = sl; });
    var out = [];
    (layout.bindings || []).forEach(function (b) {
      if (!b || !b.layer) return;
      var layer = Object.assign({}, b.layer);
      var sl = slots[String(b.slot != null ? b.slot : layer.id)];
      if (sl) {
        ['x', 'y', 'w', 'h', 'z', 'opacity'].forEach(function (k) {
          if (sl[k] !== undefined) layer[k] = sl[k];
        });
      }
      if (layer.id === undefined) layer.id = b.slot;
      out.push(layer);
    });
    return out;
  }
  function applyLayoutPayload(layout) {
    if (!layout || !Array.isArray(layout.bindings)) return;
    LAST_LAYOUT = layout;
    LAYOUT_VERSION = String(layout.version || '');
    LAYOUT_FETCH_VERSION = '';
    curSceneId = String(layout.scene || '');
    /* 模板 stage 就是画布像素尺寸：窗口按它 contain（和 wall_state.canvasFrame 同口径） */
    if (layout.stage && Number(layout.stage.width) > 0 && Number(layout.stage.height) > 0) {
      canvasFrame = { width: Number(layout.stage.width), height: Number(layout.stage.height) };
      layoutStage();
      relockViewport();
    }
    warmScenes(layout.warm);
    renderScene(mergeLayoutLayers(layout));
  }
  function fetchLayout(version) {
    if (LAYOUT_FETCHING) return;
    if (version && LAYOUT_FETCH_VERSION === String(version)) return;
    LAYOUT_FETCHING = true;
    LAYOUT_FETCH_VERSION = String(version || '');
    fetch('/api/video/wall/layout', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        LAYOUT_FETCHING = false;
        if (d && d.layout) applyLayoutPayload(d.layout);
      })
      .catch(function () {
        LAYOUT_FETCHING = false;
        LAYOUT_FETCH_VERSION = '';
      });
  }
  /* 队列视频起播：把「设 src / load / play」从 apply 里拆出来，供状态路径、cue 到点、隐藏后恢复共用 */
  function startQueueVideoNow(s) {
    if (PREVIEW || !s || !s.playing || !s.url) return;
    var tr = String(s.queueVideoTrans || 'none').trim().toLowerCase();
    var tk = (tr !== 'none' && TRANS_CLASS[tr]) ? tr : 'none';
    if (s.url !== last.url || s.seq !== last.seq) {
      last.url = s.url;
      last.seq = s.seq;
      /* 等新片第一帧画出来再播这场的入场转场（drawVideoKeyed 里 queueTransPending 触发） */
      queueTransPending = tk;
      queueTransSeq = s.seq;
      QUEUE_PLAY_ERR = '';
      video.src = s.url + (s.url.indexOf('?') >= 0 ? '&' : '?') + 'seq=' + s.seq;
      video.load();
    }
    /* 窗口藏着的时候不许自己开工（src 可以先塞好，露出来 resumeAllAfterShow 会重放） */
    if (video.paused && !WALL_HIDDEN) {
      var p = video.play();
      if (p && p.catch) p.catch(function () {});
    }
  }
  function apply(s, force, cueMode) {
    if (!s) return;
    LAST_STATE = s;
    /* 服务端时钟锚点 / 播放计划与这次状态对齐 */
    syncServerClock(s.serverNow);
    syncPlanWithState(s);
    var sig = stateSig(s);
    if (!force && sig && sig === lastApplySig) {
      /* 状态没变也别彻底不动：队列视频可能之前因为 play() 被拦 / 窗口还藏着没起来，
         每次心跳都补一次 play()，别等 180 秒超时才收画面 */
      queueVideoKick('state');
      return;
    }
    lastApplySig = sig;
    /* 中控台「音频效果控制 › 播放音量」：队列视频 / 画布视频素材都按这一层整体音量，
       必须在 renderScene 之前更新——新建的图层视频在 renderScene 里就要拿它算增益。 */
    playVolume = clampPlayVolume(s.playVolume);
    /* ?only=dh：这块框只画数字人本人（2026-12 用户：「预览中显示的是整个直播间原有的画面，
       应该只显示数字人；没有数字人画面时就只是一块空矩形」）。从 JS 直接短路——
       背景 / 初始视频 / 队列视频 / 画布素材一个都不建，别指望 CSS 一定把 #scene 藏住
       （样式没加载 / 被覆盖时，整间直播间会被原样缩进这块框里）。 */
    if (ONLY_DH) {
      if (DH_LAYER) document.body.classList.remove('preview-transparent');
      dhVideo.style.backgroundColor = 'transparent';
      /* 只画数字人的框里也一样：数字人的声音不听「播放器音量」 */
      dhVideo.volume = 1;
      dhVideo.muted = true;
      /* 只挑出「该不该露」这一个信息（含 hidden / 不透明度），不建任何素材 DOM */
      AVATAR_LAYER = pickAvatarLayer(s.canvasLayers);
      applyView();
      syncDh();
      return;
    }
    /* 数字人管理 › 数字人画面（?preview=1&solo=1）同样只画数字人本人：和 only=dh 一样从 JS
       直接短路——背景 / 初始视频 / 队列视频 / 画布素材一个都不建。以前这里只靠 CSS 的
       body.solo #scene 藏，但素材 DOM 照样建、视频照样 autoplay：2026-12 用户报「一点数字人
       管理就播放直播间场景里配置的视频」，就是这块预览 iframe 把场景里的视频建出来并自动播了；
       CSS 慢一拍 / 没加载 / 被覆盖时还会把整间直播间原样缩进右侧那块预览框。 */
    if (SOLO) {
      /* solo 是服务商直出原画：不叠画布数字人层的框 / 不透明度，位置交给 PREVIEW_FIT */
      AVATAR_LAYER = null;
      applyView();
      dhVideo.style.backgroundColor = 'transparent';
      /* 声音仍按 sound / PREVIEW_SOUND 的既有规则（「试一句」要能听见），见 syncDh */
      dhVideo.volume = 1;
      syncDh();
      return;
    }
    /* 队列视频的显示方式 / 入场转场（2026-12-26 用户）：
       先判断这一拍是不是换了一段队列视频；有转场就先把上一帧收进 #vcp（垫在新视频下面），
       没转场就清掉上一段快照。必须在 renderScene / applyView 之前做——这时旧帧的像素和
       avatar 档的 transform 还是上一段的。 */
    var nextPlaying = !!s.playing && !!s.url;
    var nextSource = nextPlaying && (s.url !== last.url || s.seq !== last.seq);
    var nextTrans = String(s.queueVideoTrans || 'none').trim().toLowerCase();
    var nextTransKey = (nextTrans !== 'none' && TRANS_CLASS[nextTrans]) ? nextTrans : 'none';
    if (nextSource) {
      if (nextTransKey !== 'none') snapshotQueuePrev();
      else dropQueueTrans();
    }
    /* 视频素材层摆法：后端默认 full（铺满裁切）；contain = 铺满但完整显示（留边）；
       avatar = 老行为，留给「塞进数字人框」的场子。全局 videoFrame 兜底，
       这条队列视频有覆盖时 queueVideoFrame 跟着它。 */
    var vfNow = String(s.videoFrame || 'full').trim().toLowerCase();
    videoFrame = (vfNow === 'avatar' || vfNow === 'contain') ? vfNow : 'full';
    var prevQueueFrame = queueVideoFrame;
    if (nextPlaying) {
      var qvf = String(s.queueVideoFrame || '').trim().toLowerCase();
      queueVideoFrame = (qvf === 'contain' || qvf === 'avatar') ? qvf : (qvf === 'full' ? 'full' : videoFrame);
      queueVideoTrans = nextTransKey;
    }
    /* 背景四选一（透明 / 纯色 / 图片 / 视频，2026-12 用户）。类型由后端算好：
       backgroundMode 为 image 走背景图、video 走视频背景、color 走底色，
       没选或素材丢了后端已经退回 transparent。 */
    var bgMode = String(s.backgroundMode || '').toLowerCase();
    var bgImage = bgMode === 'image' ? (s.backgroundImageUrl || '') : '';
    var bgVideoSrc = bgMode === 'video' ? (s.backgroundVideoUrl || '') : '';
    /* 预览里「背景 = 透明」：给 body 挂个类，由 CSS 画棋盘格；真窗口不加，保持真透明 */
    document.body.classList.toggle('preview-transparent', PREVIEW && bgMode === 'transparent');
    syncBgVideo(bgVideoSrc);
    /* 画布舞台先按画布的像素尺寸摆好，再往里面放素材（坐标是相对舞台的百分比） */
    canvasFrame = s.canvasFrame || null;
    layoutStage();
    /* 画布比例和窗口比例不一致（浏览器弹窗被屏幕夹高）就在这里把窗口收回来 */
    relockViewport();
    /* 当前场景：renderScene 靠它判「是不是换场了」（分层入场动画只给新图层放） */
    curSceneId = String(s.canvasScene || '');
    /* 布局 / 播放计划版本：和手上的不一致就补拉（WS 的 wall_layout / wall_playback 丢了也能自愈） */
    if (s.layoutVersion && String(s.layoutVersion) !== LAYOUT_VERSION) fetchLayout(s.layoutVersion);
    if (s.playbackVersion && (!PLAYBACK_PLAN || String(s.playbackVersion) !== String(PLAYBACK_PLAN.version || ''))) {
      fetchPlaybackPlan(s.playbackVersion);
    }
    /* 画布上摆的素材：WS 收到 config_updated 立刻同步，另外每 3 秒兜底轮询一次。
       固定舞台模板已经从 /video/wall/layout 拿到且是最新版本时，按模板 + 绑定渲染（同一份内容，
       渲染签名相同不会重建）；模板还没到时先用全量 canvasLayers 顶上，拿到后自然切过去。 */
    var useLayout = LAST_LAYOUT && s.layoutVersion
      && String(s.layoutVersion) === LAYOUT_VERSION && Array.isArray(LAST_LAYOUT.bindings);
    if (!useLayout) renderScene(s.canvasLayers || []);
    else if (curSceneId !== String(LAST_LAYOUT.scene || '')) applyLayoutPayload(LAST_LAYOUT);
    /* 队列视频的显示方式变了（换片 + 这条动作自己有覆盖）：renderScene 在场景没变时会提前
       返回、不调 applyView，那样 #vc 的 avatar 档位变换就不会更新。这里补一次。 */
    if (queueVideoFrame !== prevQueueFrame) applyView();
    /* 播放音量变了但画布图层没变（不重建）时，也要把已在播的视频增益刷新一遍 */
    refreshLayerVideoGains();
    /* 手机摄像头没连上时，舞台里写一句人话（只在真摆了手机素材时出现） */
    syncPhoneTip(s.phone);
    /* 其它场景的图片先抓进缓存（不影响当前画面） */
    warmScenes(s.canvasWarm);
    /* 悬浮工具栏：开关 + 场景表（平时不画，鼠标贴到窗口顶部才浮现，见 wall.js 那块） */
    hudSyncState(s);
    /* 实时消息流：开关（video_sync.message_stream）；消息正文走 WS 的 event / reply */
    streamSyncState(s);
    /* 2026-11-28 主播要求：关键词 / 礼物触发的视频素材也是绿幕片，必须和数字人一样抠成透明，
       不能再「只有上传了背景图才抠」——窗口是透明底时，不抠就会露出一整块绿。
       注意 videoKeyed 只影响视频素材；数字人一直走 keyGreen()。 */
    videoKeyed = true;
    videoFit = (s.fit === 'cover' || s.fit === 'fill') ? s.fit : 'contain';
    personBlur = !!s.personBlur;
    DH_ENABLED = !!s.digitalEnabled;
    dhPollEnabled = !!s.digitalEnabled || !!s.digitalWarm;
    DH_WARM = !!s.digitalWarm && !PREVIEW && !EMBED;
    MIRROR_WATCHED = !!(s.digitalMirror);
    PREVIEW_WANT = String(s.digitalPreview || '');
    wallPlaying = !!s.playing;
    dhSpeaking = !!s.digitalSpeaking;
    dhKind = String(s.digitalKind || '');
    /* 数字人通道清单（启用哪几家 / 谁是当前那家 / 是不是实时型）：多路同屏按它切格子 */
    DH_CHANNELS = Array.isArray(s.digitalChannels) ? s.digitalChannels : [];
    gridSync();
    idleUrl = String(s.idleVideoUrl || '');
    syncIdle(!!s.playing);
    syncDh();
    postDhNatural();
    if (bgImage) {
      document.body.style.backgroundImage = 'url("' + bgImage.replace(/"/g, '%22') + '")';
      document.body.style.backgroundSize = 'cover';
      document.body.style.backgroundPosition = 'center';
      document.body.style.backgroundRepeat = 'no-repeat';
      document.body.style.backgroundColor = '#000';
    } else {
      document.body.style.backgroundImage = 'none';
      /* 视频背景一旦开始播就会盖住底色；这里给黑底只是等首帧时不闪白色。
         透明背景：外壳里保持透明（绿幕要被抠像），浏览器里用深色底，别露白边。 */
      var wallBg = String(s.backgroundColor || 'transparent');
      var browserFallback = '#0b0f14';
      document.body.style.backgroundColor = bgVideoSrc
        ? '#000'
        : (wallBg && wallBg !== 'transparent' ? wallBg : (IS_SHELL ? 'transparent' : browserFallback));
    }
    /* 视频元素本身也不许画底色：透明窗口里任何一块不透明背景都会变成白/黑块 */
    video.style.backgroundColor = 'transparent';
    dhVideo.style.backgroundColor = 'transparent';
    /* 队列视频也吃中控台「播放音量」（wall_state.playVolume）；数字人自己的预合成片
       （缓存命中 / 预合成，音轨就是数字人在说话）照旧满音量——2026-12-07 用户把老的
       播放器音量拉到 0 本想只让素材视频安静，结果数字人的实时口播和缓存片一起没声，
       报「数字人不发声了」。所以 dhClip 这一路不走 playVolume，和 dhVideo.volume = 1 一致。 */
    var dhClip = String(s.source || '') === 'digital';
    setVideoGain(video, dhClip ? 1 : playVolume);
    /* 画面显示方式（播放器 › 画面显示）：contain 留边 / cover 占满裁切 / fill 拉伸 */
    video.style.objectFit = (s.fit === 'cover' || s.fit === 'fill') ? s.fit : 'contain';
    video.loop = !!s.loop;
    /* 数字人的声音走它自己的 <video>（方案 A：声音由数字人窗口出）。
       满音量——它的音量不该由「播放器音量」决定：那个滑杆管的是队列里的素材视频，
       而数字人（LiveTalking 实时口播）根本没有自己的音量项，被压成 0 就整场哑掉。 */
    dhVideo.volume = 1;
    /* 预览里一律静音：声音由绿幕窗口（真正推流的那块）出，预览再响一遍会重音。
       例外只有 ?sound=1（数字人管理页的「试一句」要听见数字人的声音），而且它只放开数字人那一路：
       队列视频的 mp4 自带音轨，预览页再放一遍就是同一条缓存片出两次声
       （2026-12 用户报障：「视频播报，有缓存命中时，出现重复声音的情况」）。 */
    if (DH_MUTE || (PREVIEW && !PREVIEW_SOUND)) { dhVideo.muted = true; video.muted = true; }
    if (PREVIEW) video.muted = true;
    /* 队列里下一个仍是视频（后端 queueNextVideo）：这一段收掉也别急着撤覆盖层，
       留上一段的最后一帧等下一段接上——不然每条关键词 / 礼物视频之间都会闪一下
       底下的直播间画面（2026-12-25 用户：「每次都闪到初始界面，总有一闪」）。
       下一条是文本 / 音频或队列空了时这个标记是假，照常收掉回底图。 */
    var holdForNextVideo = !PREVIEW && !s.playing && !!s.queueNextVideo
      && !!last.url && !!video.getAttribute('src');
    /* 这一格在播视频素材（关键词 / 礼物触发的 mp4）时，画面让给视频素材；
       保持上一帧等下一段时也继续让着，别把底层视频 / 幻灯片放出来。 */
    setBusy(!!s.playing || holdForNextVideo);
    if (!s.playing || !s.url) {
      if (holdForNextVideo) {
        if (!video.paused) { try { video.pause(); } catch (e) {} }
        document.title = '直播窗口';
        return;
      }
      if (!video.paused) video.pause();
      if (last.url) {
        video.removeAttribute('src');
        video.load();
        last.url = '';
        last.seq = -1;
      }
      video.style.opacity = '0';
      if (vCanvas) vCanvas.classList.remove('live', 'cover');
      dropQueueTrans();
      queueVideoFrame = videoFrame;
      queueVideoTrans = 'none';
      document.title = '直播窗口';
      return;
    }
    /* 预览页不放队列视频（2026-12 用户报障：「视频播报，有缓存命中时，出现重复声音的情况」）：
       绿幕窗口和 GUI 里的预览 iframe 跟着同一条 wall 状态走，以前预览页也会把 s.url 塞进 #v 并
       play()，同一条缓存片的音轨就和绿幕窗口叠在一起放了两遍。画面和声音只归绿幕窗口，预览页
       （含 ?sound=1 的数字人画面）在这里收手——顺带也不会再让预览页的 ended 去 POST /api/video/stop
       把正在播的那条提前掐掉。 */
    if (PREVIEW) { if (!video.paused) video.pause(); return; }
    /* 视频统一画在 #vc 上：铺满整窗（或老行为的数字人框），抠绿时也不让 <video> 把透明压成绿块 */
    video.style.opacity = '0';
    if (vCanvas) {
      /* 覆盖层要真的「盖住」：画布图层的 .scn 盒子各自带 z-index，不加这一层就会被压在下面 */
      vCanvas.classList.toggle('cover', queueVideoFrame !== 'avatar');
      vCanvas.classList.add('live');
    }
    // 窗口标题固定：直播伴侣 / OBS 的「窗口捕获」按标题认窗口，跟着视频名变会掉源
    document.title = '直播窗口';
    /* 本地 cue 时间线：播放计划里这一条还没到开始时刻时，先不塞 src / 不起播
       （到点由 firePlaybackCue 走同一套 apply + startQueueVideoNow）；cueMode = 本次就是 cue 触发的。 */
    var cueAt = cueStartAtFor(s.seq);
    if (!cueMode && cueAt && (cueAt - wallNow()) > 25 && !WALL_HIDDEN) return;
    startQueueVideoNow(s);
  }

  /* 非循环模式放完就收（循环模式交给 <video loop>，播报那边还会按「念完就停」收） */
  video.addEventListener('ended', function () {
    if (video.loop) return;
    fetch('/api/video/stop', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .catch(function () {});
  });

  /* 队列视频（关键词 / 礼物）的补播与排障。
     以前 play() 的 promise 被 .catch(function () {}) 整个吞掉：浏览器拦了自动播放、
     换源时 load() 抢先、文件读坏了，界面都只知道「视频播报中」然后 180 秒超时，
     日志里一个字都没有（2026-12-23 用户现场）。现在每次心跳、每次窗口露出来
     都补一次 play()，被拒就把原因写进客户端日志（同一种错误只写一次，别刷屏）。 */
  function queueVideoKick(reason) {
    if (PREVIEW || !video) return;
    var st = LAST_STATE;
    if (!st || !st.playing || !st.url) return;
    if (WALL_HIDDEN) return;              /* 窗口藏着：露出来时 resumeAllAfterShow 会重放 */
    if (!video.getAttribute('src')) return;
    if (!video.paused) return;
    var p = video.play();
    if (!p || !p.catch) return;
    p.catch(function (err) {
      var name = String((err && err.name) || '');
      /* AbortError = load() 比 play() 快一步，下一次心跳 / 窗口露出会再试，不当错误报 */
      if (name === 'AbortError' || name === QUEUE_PLAY_ERR) return;
      QUEUE_PLAY_ERR = name;
      /* 和数字人画面同一套兜底（dhPlay）：带声音的自动播放被浏览器拦了，先静音把画面放出来，
         点一下窗口再恢复声音。桌面客户端开了 autoplay-policy，正常走不到这一支。 */
      if (name === 'NotAllowedError' && !QUEUE_FORCE_MUTED) {
        QUEUE_FORCE_MUTED = true;
        try { video.muted = true; } catch (e) {}
        var p2 = video.play();
        if (p2 && p2.catch) p2.catch(function () {});
        wallLog('队列视频被浏览器拦了「带声音自动播放」，已先静音播放（点一下窗口可恢复声音）');
        return;
      }
      wallLog('队列视频播放失败（' + String(reason || 'state') + '）：' + name + ' '
        + ((err && err.message) || err) + ' readyState=' + video.readyState
        + ' error=' + (video.error ? video.error.code : '-'));
    });
  }
  video.addEventListener('error', function () {
    var e = video.error;
    if (!e) return;
    wallLog('队列视频加载失败：code=' + e.code + ' ' + (e.message || '')
      + ' src=' + String(video.currentSrc || video.src || ''));
  });

  /* ── 心跳：一个请求拿齐 ──
     以前这块窗口自己开了三条定时器：/api/video/wall/state（3 秒）、/api/digital-human（6 秒）、
     /api/digital-human/view（5 秒），加上主界面的 /status/light，网络面板一屏全是重复请求
     （2026-12-05 用户截图）。现在后端把绿幕播放状态、数字人快照（含 rtc / 取景）都并进
     /status/light，这里只留一条心跳；有变化时 WS（video / digital_human / config_updated）
     会立刻再触发一次，所以 3 秒只是兜底。 */
  var PULSE_DIGITAL = null;   /* 最近一次心跳里的数字人快照：dhStatus() 直接读它，不再单独请求 */
  function pollPulse() {
    /* 只有**真正上播的那扇窗**才打 wall=1 打卡（后端据此判「绿幕窗口在不在」）。
       画布里的 ?preview=1 / ?only=dh / solo 预览 iframe 也跑同一份 JS，它们以前也打卡，
       结果窗口关着、界面里还嵌着一块预览时 wall_online() 一直是真：
       队列会对没开的窗口空等 180 秒，主播点「显示窗口」还会补出几秒前那段视频
       （2026-12 用户：「显示直播窗口，直接播放礼物了，但实时消息流里也没有礼物消息」）。 */
    /* hidden=1：窗口被收起时后端据此知道「视频现在没有画面可显示」，队列别对着藏着的窗口
       空等 180 秒（见 VideoSync.note_wall_seen / wall_visible）。浏览器版没有 hide，恒不报。 */
    fetch('/api/status/light' + (PREVIEW ? '' : '?wall=1' + (WALL_HIDDEN ? '&hidden=1' : '')), { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        if (data.wall) apply(data.wall);
        if (!applyPulseDigital(data.digital)) return;
        syncDigital();     /* 启用 / 在线 / 服务商变了才可能去连（见 connectDh 的节流） */
      })
      .catch(function () {});
  }

  function applyPulseDigital(dh) {
    if (!dh) return false;
    PULSE_DIGITAL = {
      ok: true,
      enabled: !!dh.enabled,
      online: !!dh.online,
      provider: dh.provider || 'live_talking',
      rtc: dh.rtc || null,
      /* 形象 / 服务地址：只在 /offer 那一刻生效，所以 syncDigital 要拿它当「该重连了」的
         依据（后端 DigitalHuman.snapshot() 报的 server / avatarId）。 */
      avatar: String(dh.avatarId || ''),
      server: String(dh.server || ''),
      /* 传输类型（mjpeg / webrtc）：和上面两项一样，改了就得让画面通道跟着换。
         这条通道是启动时探测一次定的（detectStreamMode），所以只在变化时重开页面。 */
      stream: String(dh.stream || ''),
      preview: String(dh.previewProvider || '')
    };
    /* 用户在下拉框里换了传输类型：旧通道已经没用了（MJPEG 的 <img> 和 WebRTC 的 pc 不能互换），
       重开一次这扇窗，boot 时重新探测、按新通道连。只做一次，别在探测回来之前反复刷。 */
    /* 只跟「这一页看的那一家」的通道走：多路同屏的格子可能看的是别家通道，心跳里报的却是
       主通道的通道值——拿它来判断会两边互相重开，页面永远刷。 */
    var watchedProvider = dhStreamProvider();
    if (DH_MODE_READY && !DH_STREAM_RELOAD && PULSE_DIGITAL.stream
        && (!watchedProvider || watchedProvider === String(PULSE_DIGITAL.provider || ''))) {
      var wantMjpeg = PULSE_DIGITAL.stream === 'mjpeg';
      if (wantMjpeg !== DH_MJPEG) {
        DH_STREAM_RELOAD = true;
        wallLog('数字人传输类型已改为 ' + (wantMjpeg ? 'MJPEG' : 'WebRTC') + '，重开画面通道');
        setTimeout(function () { try { window.location.reload(); } catch (e) {} }, 300);
      }
    }
    var v = dh.view;
    /* 刚拖完的 1.2 秒内不采信心跳里的位置：POST 还没落盘时会把框弹回旧位置 */
    if (v && dhPollEnabled && Date.now() - LAST_EDIT_AT > 1200) {
      VIEW = { x: Number(v.x) || 0, y: Number(v.y) || 0, scale: Number(v.scale) || 1 };
      applyView();
    }
    return true;
  }

  /* 处理一条 WS 消息；后端会把已经排队的多条合进 type=batch.items，
     按原顺序逐条走和单发完全相同的分支（实时消息流只认 event / reply，顺序不能乱）。 */
  function handleWsMessage(msg) {
    if (!msg) return;
    if (msg.type === 'batch') {
      var items = Array.isArray(msg.items) ? msg.items : [];
      for (var i = 0; i < items.length; i += 1) handleWsMessage(items[i]);
      return;
    }
    if (msg.type === 'video') apply(msg.state || (msg.status && msg.status.wall));
    /* 2026-12：布局和播放计划分成两条推送——布局变了只重排，播放计划变了只排时间线 */
    if (msg.type === 'wall_layout' && msg.layout) applyLayoutPayload(msg.layout);
    if (msg.type === 'wall_playback' && msg.plan) applyPlayback(msg.plan);
    /* 2026-12：后端 apply_config 改了配置就会在总线上发 config_updated，窗口以前没接这一条，
       改一个图层要等下一轮 3 秒轮询才上屏（连 700ms 保存防抖一共最多三四秒）。接下来就是即时的。 */
    if (msg.type === 'config_updated') pollPulse();
    /* 实时消息流（2026-12）：直播间收到的消息 / 要播的回复。和「直播平台」页同一份事件，
       只是这里画到窗口左下角（面板开关是 wall_state.messageStream，关着时两个函数直接 return）。 */
    if (msg.type === 'event') streamPush(msg.event);
    if (msg.type === 'reply') streamReply(msg);
    /* 数字人连上 / 断开 / 换服务商：立刻补一拍心跳，别等下一轮 3 秒 */
    if (msg.type === 'digital_human') pollPulse();
    /* 本地录制缓存：后端说「这一句开始录 / 录完」 */
    if (msg.type === 'dh-record') {
      if (msg.action === 'start') dhRecStart(msg.token);
      else if (msg.action === 'stop') dhRecStop(msg.token);
    }
  }

  function connect() {
    try {
      var proto = location.protocol === 'https:' ? 'wss' : 'ws';
      ws = new WebSocket(proto + '://' + location.host + '/ws');
    } catch (e) {
      ws = null;
      return;
    }
    ws.onmessage = function (ev) {
      var msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      handleWsMessage(msg);
    };
    ws.onclose = function () { ws = null; setTimeout(connect, 3000); };
    ws.onerror = function () {};
  }

  function dropDhConnection() {
    clearDhSession();          /* 先报后端（sendBeacon 在卸载后还能发出去），再收本地连接 */
    try { if (pc) pc.close(); } catch (e) {}
  }
  /* beforeunload 在手机 / 某些 Chromium 版本上不一定触发，pagehide 补一道（两处都幂等：id 清空后不再发）。 */
  window.addEventListener('beforeunload', dropDhConnection);
  window.addEventListener('pagehide', dropDhConnection);
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') closeWall();
  });
  function closeWall() {
    if (window.electronAPI && window.electronAPI.videoWall) window.electronAPI.videoWall.close();
    else window.close();
  }
  /* 双击 = 关窗（无边框窗口没有关闭按钮；主界面里也有「关闭绿幕窗口」） */
  document.addEventListener('dblclick', closeWall);
  window.addEventListener('click', function () {
    /* 队列视频之前被浏览器拦成静音播放的：用户点过窗口（有手势了）就恢复声音 */
    if (QUEUE_FORCE_MUTED && video) {
      QUEUE_FORCE_MUTED = false;
      QUEUE_PLAY_ERR = '';
      video.muted = false;
    }
    if (video.paused && last.url) {
      var p = video.play();
      if (p && p.catch) p.catch(function () {});
    }
  });

  /* ── 本地录制（数字人缓存，2026-12）─────────────────────────────────
     后端发 {"type":"dh-record","action":"start|stop","token":…}，这里把 #dh 的画面
     录成 WebM 传回去；后端再用原 wav 混音、按开口时刻裁掉片头待机。
     为什么不录声音：这句的 wav 本来就在后端手里，用它混音比录流里的音轨更准，
     也不会因为窗口 muted / 音量被调小而录成静音。
     只有真正的上播窗口录（预览 / 多路格子 / 取景框都不录，它们没有独立会话）。 */
  var DHREC = null;

  function dhRecReport(token, ok, error) {
    fetch('/api/digital-human/record/ack', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: token, ok: !!ok, error: String(error || '') })
    }).catch(function () {});
  }

  function dhRecPickMime() {
    var list = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'];
    for (var i = 0; i < list.length; i++) {
      try { if (MediaRecorder.isTypeSupported(list[i])) return list[i]; } catch (e) {}
    }
    return '';
  }

  /* MJPEG 模式下画面在 <img> 里，没有 video 轨可录（2026-12-12：换 MJPEG 后本地录制
     一直报「拿不到数字人画面的视频轨」，预合成缓存因此永远生成不出来）。
     这里用一块离屏 canvas 按**原图**（绿底、不抠像）重画，再 captureStream(25) 给录制器，
     和以前录 #dh 的 WebRTC 轨等价；声音仍然由后端拿原 wav 混，不录流里的音轨。 */
  var DH_REC_CANVAS = null;
  var DH_REC_TICK = null;

  function dhRecCanvasStream() {
    var size = dhFrameSize();
    if (!DH_MJPEG || !size.w || !size.h) return null;
    if (!DH_REC_CANVAS) {
      DH_REC_CANVAS = document.createElement('canvas');
      DH_REC_CANVAS.width = size.w;
      DH_REC_CANVAS.height = size.h;
    }
    if (DH_REC_CANVAS.width !== size.w || DH_REC_CANVAS.height !== size.h) {
      DH_REC_CANVAS.width = size.w;
      DH_REC_CANVAS.height = size.h;
    }
    var ctx = DH_REC_CANVAS.getContext('2d');
    var paint = function () {
      try {
        var s = dhFrameSize();
        if (!s.w || !s.h) return;
        if (DH_REC_CANVAS.width !== s.w || DH_REC_CANVAS.height !== s.h) {
          DH_REC_CANVAS.width = s.w;
          DH_REC_CANVAS.height = s.h;
        }
        ctx.drawImage(dhImg, 0, 0, s.w, s.h);
      } catch (e) {}
    };
    paint();
    if (!DH_REC_TICK) DH_REC_TICK = setInterval(paint, 40);   /* 25fps，跟引擎一致 */
    if (!DH_REC_CANVAS.captureStream) return null;
    return DH_REC_CANVAS.captureStream(25);
  }

  function dhRecStopTicker() {
    if (DH_REC_TICK) { clearInterval(DH_REC_TICK); DH_REC_TICK = null; }
  }

  function dhRecStream() {
    if (DH_MJPEG) {
      var shot = dhRecCanvasStream();
      if (shot) return shot;
      return null;
    }
    try {
      if (dhVideo.srcObject && dhVideo.srcObject.getVideoTracks) return dhVideo.srcObject;
    } catch (e) {}
    try {
      if (dhVideo.captureStream) return dhVideo.captureStream();
      if (dhVideo.mozCaptureStream) return dhVideo.mozCaptureStream();
    } catch (e) {}
    return null;
  }

  /* 排障用：页面侧直接触发一次录制（不依赖后端 WS 消息），验证「录得出来 + 传得回去」。 */
  try {
    window.__dhRecTest = function (token) { dhRecStart(String(token || 'test-token')); };
    window.__dhRecStopTest = function () { dhRecStop(''); };
  } catch (e) {}

  function dhRecStart(token) {
    token = String(token || '');
    if (!token) return;
    /* 预览 iframe / 多路格子 / 画布取景框：不录，也不回 ACK（上播窗口会回） */
    if (PREVIEW) return;
    if (typeof MediaRecorder === 'undefined' || typeof MediaStream === 'undefined') {
      dhRecReport(token, false, '这个窗口不支持 MediaRecorder，录不了本地缓存');
      return;
    }
    if (DHREC && DHREC.token === token) return;
    if (DHREC) dhRecStop('');
    if (!dhReady) {
      dhRecReport(token, false, '数字人画面还没连上：等绿幕窗口出人再录');
      return;
    }
    var stream = dhRecStream();
    var tracks = (stream && stream.getVideoTracks) ? stream.getVideoTracks() : [];
    if (!tracks.length) {
      dhRecReport(token, false, '拿不到数字人画面的视频轨（画面还没到）');
      return;
    }
    var mime = dhRecPickMime();
    var opts = { videoBitsPerSecond: 4000000 };
    if (mime) opts.mimeType = mime;
    var rec = null;
    try {
      rec = new MediaRecorder(new MediaStream([tracks[0]]), opts);
    } catch (e) {
      dhRecReport(token, false, '录制器启动失败：' + ((e && e.message) || e));
      return;
    }
    var item = { token: token, mr: rec, chunks: [] };
    DHREC = item;
    rec.ondataavailable = function (ev) {
      if (ev.data && ev.data.size) item.chunks.push(ev.data);
    };
    rec.onstop = function () {
      if (DHREC === item) DHREC = null;
      var blob = new Blob(item.chunks, { type: (item.chunks[0] && item.chunks[0].type) || 'video/webm' });
      item.chunks = [];
      if (!blob.size) { console.warn('本地录制：录到的是空文件'); return; }
      var url = '/api/digital-human/record/upload?token=' + encodeURIComponent(item.token);
      var send = function (retry) {
        fetch(url, { method: 'POST', headers: { 'Content-Type': blob.type || 'video/webm' }, body: blob })
          .then(function (r) {
            if (!r.ok && retry) setTimeout(function () { send(false); }, 400);
          })
          .catch(function () {
            if (retry) setTimeout(function () { send(false); }, 600);
          });
      };
      send(true);
    };
    try {
      rec.start(1000);
    } catch (e) {
      DHREC = null;
      dhRecReport(token, false, '录制器启动失败：' + ((e && e.message) || e));
      return;
    }
    dhRecReport(token, true, '');
  }

  function dhRecStop(token) {
    var item = DHREC;
    if (!item) return;
    token = String(token || '');
    if (token && item.token !== token) return;
    if (item.mr && item.mr.state !== 'inactive') {
      try { item.mr.stop(); } catch (e) {}
    } else if (DHREC === item) {
      DHREC = null;
    }
    dhRecStopTicker();   /* MJPEG：停止离屏重绘，别让定时器空转 */
  }

  /* ── 数字人（两家服务商，同一块画面） ──────────────────────────────
     ① LiveTalking（本地）：后端把 offer 转发给它、把 answer 交回来，媒体流是 P2P 的。
        连上后它才有会话 id，播报队列才能把音频投进去（见 /api/digital-human/session）。
     ② Vidu（云端）：它只收后端推上去的 PCM，画面由它渲染后推进阿里云 RTC 频道；
        这里拿 /api/digital-human 的 status.rtc（入会凭证）用 ARTC Web SDK 收看。
        两条路最后都把画面落到 #dh 上，抠像（keyGreen）不用区分服务商。 */
  var pc = null;
  var dhTimer = null;
  var dhStream = null;
  var rtcEngine = null;
  var rtcJoined = false;
  var rtcKey = '';
  /* 正在入会的那份 key：入会要 1~3 秒，syncDigital 会被心跳/WS 反复触发，
     没有这个在途标记就会把刚建的引擎拆掉重来（2026-12-06 用户现场：窗口一直黑）。 */
  var rtcJoining = '';
  var dhProvider = '';
  var dhSessionId = '';   /* 这一路窗口当前的会话 id：关窗时通知后端清掉，避免留下死会话 */
  var dhSessionKind = ''; /* 它是哪一路：main（播报窗口）/ preview（数字人管理预览）/ layer（画布取景框）/ channel（多路格子） */

  /* ── 一条实时会话的「租约」（2026-12-12 现场，诊断日志坐实）────────────────
     绿幕页的日志把三种情况区分开了：连接其实建得好好的——ontrack 收到 video+audio、
     ice=connected、画面 720x1280 都到位——然后在 10~20 秒后 ice=disconnected → failed。
     同一时刻 LiveTalking 那边每建一条新会话，前一条的推理线程就被停掉（render thread stop），
     三块页面（上播窗口 / 数字人管理预览 / 画布取景框）互相把对方拖死。
     用 aiortc 直连测两条会话 90 秒都稳，是因为 aiortc 不做 Chromium 那么严的 ICE consent
     检查——真机上这台机器喂不动三条 25fps 的实时会话。
     所以同一时刻只允许一条活着，按优先级让位：上播窗口 > 数字人管理预览 > 画布取景框。
     用 localStorage 抢一个 8 秒租约（同源 iframe 共享），持有者每 3 秒续一次；
     让位的那块把原因写进预览（previewUnavailable），不再进重连循环。 */
  /* 2026-12-12 用户：「数字人设置一个会话、直播间添加数字人一个会话、直播窗口一个会话」——
     实测 LiveTalking 带得动三条（三个客户端错开 10 秒连上，47 秒里三路各自 800/590/410 帧，
     全部 connected），所以**默认每处一条、互不干扰**。
     单会话租约（下面那套）留成开关：哪天浏览器侧又出现「连上十几秒就 ICE 断开」，
     把它改成 true 就退回「全应用共用一条」。 */
  var DH_ONE_SESSION = false;
  var DH_LEASE_KEY = 'livestream.dh.rtc.owner';
  var DH_LEASE_MS = 8000;
  var DH_LEASE_PRIO = { wall: 3, preview: 2, layer: 1 };

  function dhRole() {
    if (!PREVIEW) return 'wall';
    return ONLY_DH ? 'layer' : 'preview';
  }

  function dhLeaseRead() {
    try {
      var box = JSON.parse(window.localStorage.getItem(DH_LEASE_KEY) || 'null');
      if (!box || !box.role || (Date.now() - Number(box.ts || 0)) > DH_LEASE_MS) return null;
      return box;
    } catch (e) { return null; }
  }

  function dhLeaseClaim(role) {
    try {
      window.localStorage.setItem(DH_LEASE_KEY, JSON.stringify({
        role: role, id: WALL_ID, ts: Date.now()
      }));
    } catch (e) { /* 隐私模式 / 被禁用：退化成「都能连」，至少不比以前差 */ }
  }

  function dhLeaseDrop(role) {
    try {
      var cur = dhLeaseRead();
      if (cur && cur.role === role && cur.id === WALL_ID) window.localStorage.removeItem(DH_LEASE_KEY);
    } catch (e) {}
  }

  /* 这块自己此刻想不想要会话：上播窗口被藏起来 / 被最小化 / 完全被遮住时不占——
     它那时根本没有画面要输出，占着只会把画布取景框和数字人管理预览挤成「正由直播窗口使用」
     （2026-12-12 用户现场：在直播间画布上根本没人在看直播窗口，取景框却一直是让位提示）。
     露出来（resumeAllAfterShow）会重新抢回来：它优先级最高，别的块下一拍自动让位。 */
  function dhWantsSession(role) {
    if (role === 'wall') return !WALL_HIDDEN && pageVisible();
    return true;
  }

  /* 能不能连：没人持有 = 能；自己持有 = 能；别人持有 = 只比它优先级高才能抢。
     高优先级的块（例如主播打开上播窗口）一抢，低的那块下一拍心跳就会让位。 */
  function dhLeaseAllows(role) {
    var cur = dhLeaseRead();
    if (!cur) return true;
    if (cur.role === role) return true;
    return (DH_LEASE_PRIO[role] || 0) > (DH_LEASE_PRIO[cur.role] || 0);
  }

  /* 让位提示只发一次：syncDigital 每 3 秒来问一次，同一个原因别刷满日志 / 别闪屏 */
  var DH_LEASE_MSG = '';

  function dhLeaseBlocked(role) {
    var msg = dhLeaseHint(role);
    if (msg === DH_LEASE_MSG) return;
    DH_LEASE_MSG = msg;
    previewUnavailable(msg);
  }

  function dhLeaseHint(role) {
    if (role === 'layer') return '数字人画面正由「数字人管理」的预览使用：同一时刻只跑一条实时会话，去系统设置 › 数字人管理看人，或先把这个页面关掉';
    return '数字人画面正由「直播窗口」使用：同一时刻只跑一条实时会话，先关掉（或隐藏）直播窗口再看预览';
  }

  /* 这块 iframe 要不要把会话报给后端（进会话池）。
     「直播间 › 画布数字人素材的取景框」（only=dh，不含多路格子）**不报**：那个槽
     preview:<provider> 是给「说这句」找会话用的，取景框只负责画布上那一层给人看，
     没有任何人会往它投音频。两块 iframe 一起报同一个槽，就会互相把对方当成「没人用的
     旧会话」释放掉（服务端还会代发 /close），被关的那块随即 failed → 重连 → 再关回来：
     LiveTalking 里一遍遍 Creating session → closed，界面上永远是黑的（2026-12-12 现场）。
     多路格子（embed）照旧按 channel 报：那是真的上播通道，播报要把音频投到它那一路。 */
  function dhReportsSession() {
    if (EMBED) return true;
    return !ONLY_DH;
  }

  /* 要上报时报到哪个槽：上播窗口 main / 数字人管理预览 preview / 多路格子 channel。 */
  function dhSlotKind() {
    if (EMBED) return 'channel';
    return PREVIEW ? 'preview' : 'main';
  }
  /* 重连节流（2026-12 用户：会话尽量不要反复创建）。LiveTalking 一条 WebRTC 连接
     就是一个会话（服务端最多 5 个），断了立刻重连等于一次次新建会话；所以先退避，
     连上（ontrack / connected）再清零。 */
  var DH_RETRY = 0;
  var DH_RETRY_DELAYS = [3000, 8000, 15000, 30000, 60000];
  var DH_DISC_TIMER = null;   /* connectionState 变成 disconnected 时先等一会儿再判死 */
  var DH_LAST_TRY = 0;        /* 上一次发起 /offer 的时间：心跳每 3 秒一拍，别让它变成重试风暴 */
  var DH_STATUS_AT = 0;       /* 上一次单独问 /api/digital-human 的时间（只在 only=dh 的极端情况用） */
  /* 上一条 WebRTC 连接是「哪一家 + 哪个端点 + 哪个形象」建的（want|server|avatar）。
     LiveTalking 只在 /offer 那一刻决定画面里是谁，配置改完不重连就永远是上一个人
     （2026-12 用户：avatar_id 填了 xiaomei，画面还是 musetalk_avatar1）。 */
  var DH_SIG = '';
  /* 「连接还在、却一个画面都不来」的判定（见 dhWatchdog）：LiveTalking 进程重启之后，
     浏览器这条 pc 的 ICE 常被新进程的同一个 UDP 端口接着应答，connectionState 一直停在
     connected——既不 failed、也没有 track 帧进来，页面就永远黑着也不重连。 */
  var DH_NO_PIC_SINCE = 0;
  var DH_NO_PIC_LIMIT = 12000;   /* 12 秒（4 个心跳）没画面就判死重连 */

  /* 2026-12-12 方案 C：同一家服务的不同预览位**分槽**。
     画布取景框(canvas) / 数字人管理预览(preview) / 上播窗口(wall) 各占一个会话槽，
     谁重连都只动自己那一个，不会再「谁后连谁把对方的会话顶掉」。 */
  function dhRole() {
    if (DH_LAYER || ONLY_DH) return 'canvas';
    if (PREVIEW) return 'preview';
    return 'wall';
  }

  function clearDhSession() {
    /* 关窗 / 断开时告诉后端「这一路会话没了」：LiveTalking 收不到浏览器的 pc.close()，
       不清服务端那个槽位它就一占到底，攒满 5 个之后所有新窗口的 /offer 都被拒
       （2026-12 用户现场：日志一直刷 "Maximum session limit reached (5/5)"）。
       以前这里有个 PREVIEW 守卫，预览 iframe / 格子窗口的会话永远不释放，一并修掉。 */
    if (!dhSessionId) return;
    /* 报的是「我要关掉这一条」，不是在说「这一路现在是这条」：带上自己的 sid + release。
       两块预览 iframe 共用 preview:<provider> 一个槽，发空 id 的话后端只能按槽关，
       关掉的往往是对方的活会话——两边就会互相杀、永远在建会话（2026-12-12 现场）。 */
    var closing = dhSessionId;
    var body = JSON.stringify({
      sessionid: closing,
      release: true,
      kind: dhSessionKind || dhSlotKind(),
      role: dhRole(),
      provider: String(dhSessionProvider || QS.get('provider') || GRID_MAIN || '')
    });
    dhSessionId = '';
    dhSessionKind = '';
    dhSessionProvider = '';
    try {
      if (navigator.sendBeacon) {
        navigator.sendBeacon('/api/digital-human/session', new Blob([body], { type: 'application/json' }));
      } else {
        fetch('/api/digital-human/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body, keepalive: true });
      }
    } catch (e) {}
  }

  /* 会话池保活（2026-12 用户：「数字人的会话是不过期的，能不有一个连接会话池，一直都能用」）：
     预览槽在会话池里冷落 30 分钟就当过期清掉（session_pool.PREVIEW_TTL），「试一句」于是打在
     一条已经不存在的会话上。这里每分钟把同一个 id 再报一次——后端 claim 同一个 id 只刷新
     「最后使用时间」，不会重打「数字人会话已就绪」，也就不会再新建会话。 */
  var dhKeepTimer = null;

  function startDhKeepAlive() {
    if (dhKeepTimer) return;
    dhKeepTimer = setInterval(function () {
      if (!dhSessionId) return;
      try {
        fetch('/api/digital-human/session', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            sessionid: dhSessionId,
            kind: dhSessionKind || dhSlotKind(),
            role: dhRole(),
            provider: String(dhSessionProvider || QS.get('provider') || GRID_MAIN || '')
          })
        }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () {});
      } catch (e) {}
    }, 60000);
  }

  /* 绿幕窗口的排障日志：/api/ui-log 写进客户端日志（[前端] 前缀）。
     「后端说会话就绪、窗口却黑着」这种问题，只有窗口自己能说清卡在哪一步。 */
  /* 这一块是哪一路：上播窗口 / 数字人管理预览 / 画布取景框 / 多路格子。
     日志里带上它，才分得清「是谁在入会」。 */
  var WALL_ROLE = ONLY_DH ? '取景框' : (SOLO ? '预览' : (EMBED ? '格子' : (PREVIEW ? '预览' : '上播')));

  /* 这块页面现在看得见吗：隐藏页签里的 iframe 视口是 0×0（display:none 不做布局）。
     Vidu 一个会话只发一份 managed_rtc，几个隐藏的预览 iframe 一起入会就会把上播窗口
     的画面抢走（2026-12-06 现场：同时 3 个窗口入会，2 个绑出来 0x0，直播窗口黑屏）。 */
  function pageVisible() {
    try {
      if (document.visibilityState === 'hidden') return false;
      return window.innerWidth > 2 && window.innerHeight > 2;
    } catch (e) {
      return true;
    }
  }

  /* 一个 Vidu 会话只发一份观众凭证（managed_rtc），两个窗口同时入会就只有一个能拿到画面
     （2026-12-06 现场：上播窗口和数字人管理预览一起入会，3 份 join、2 份绑出 0x0）。
     同源窗口之间用 localStorage 抢一个 8 秒租约：上播窗口优先，预览 / 取景框让位；
     窗口关掉或卡死时租约 8 秒自然过期，不会把画面锁死。 */
  var WALL_ID = Math.random().toString(36).slice(2, 9);
  var RTC_LEASE_MS = 8000;

  function rtcLeaseRead() {
    try {
      var raw = window.localStorage.getItem('dh_rtc_owner');
      if (!raw) return null;
      var box = JSON.parse(raw);
      if (!box || !box.ts || (Date.now() - box.ts) > RTC_LEASE_MS) return null;
      return box;
    } catch (e) {
      return null;
    }
  }

  function rtcLeaseClaim() {
    try {
      window.localStorage.setItem('dh_rtc_owner',
        JSON.stringify({ id: WALL_ID, role: WALL_ROLE, ts: Date.now() }));
    } catch (e) {}
  }

  function rtcLeaseRelease() {
    try {
      var box = rtcLeaseRead();
      if (box && box.id === WALL_ID) window.localStorage.removeItem('dh_rtc_owner');
    } catch (e) {}
  }

  function rtcLeaseAllows() {
    var box = rtcLeaseRead();
    if (!box || box.id === WALL_ID) return true;
    return WALL_ROLE === '上播';      /* 上播窗口永远优先；其它窗口让位 */
  }

  function wallLog(message) {
    try {
      fetch('/api/ui-log', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ level: 'info', message: '[绿幕窗口·' + WALL_ROLE + '] ' + message })
      }).catch(function () {});
    } catch (e) {}
  }

  /* 服务商 / 画面凭证一起取：换服务商时要先把另一条路收掉 */
  function dhStatus(cb) {
    /* 数字人状态不再单独请求，直接读心跳（pollPulse）刚拿回来的快照。
       ok=false 表示「这一拍还没拿到」，跟「问到了、是关着的」不是一回事。
       syncDigital 只在 ok 时才敢动连接：一次瞬时失败要是当成「数字人关了」，
       就会把还活着的 WebRTC 掐掉再新建一个会话（2026-12 用户：「数字人总是连接释放」）。 */
    /* only=dh（直播间画布上的取景框）在「数字人没启用、又想看看服务在不在」时，
       心跳里的 online 可能还是 null（快照只认 15 秒探测缓存，没人探测过就是空）。
       这一种情况才单独问一次 /api/digital-human（顺带触发探测），30 秒最多一次；
       其余情况一律用心跳，不再额外发请求。 */
    var needProbe = ONLY_DH && PULSE_DIGITAL
      && PULSE_DIGITAL.online === null && !PULSE_DIGITAL.enabled;
    if (!PULSE_DIGITAL || (needProbe && Date.now() - DH_STATUS_AT > 30000)) {
      if (!PULSE_DIGITAL) {
        cb({ ok: false, enabled: false, online: false, provider: 'live_talking', rtc: null });
        return;
      }
      DH_STATUS_AT = Date.now();
      fetch('/api/digital-human', { cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          var st = d && d.status;
          if (!st) { cb({ ok: false, enabled: false, online: false, provider: 'live_talking', rtc: null }); return; }
          PULSE_DIGITAL = {
            ok: true, enabled: !!st.enabled, online: !!st.online,
            provider: st.provider || 'live_talking', rtc: st.rtc || null,
            avatar: String(st.avatarId || ''), server: String(st.server || ''),
            stream: String(st.stream || ''), preview: String(st.previewProvider || '')
          };
          cb(PULSE_DIGITAL);
        })
        .catch(function () { cb({ ok: false, enabled: false, online: false, provider: 'live_talking', rtc: null }); });
      return;
    }
    cb(PULSE_DIGITAL);
  }

  function showDhTip(text) {
    var box = document.getElementById('dh-tip');
    if (!box) return;
    box.textContent = text;
    box.style.display = text ? 'block' : 'none';
  }

  /* 悬浮工具栏（2026-12 拆到 wall-hud.js）：状态、DOM 监听、静音都在模块里，这里只接线。 */
  var wallHud = createWallHud({
    preview: PREVIEW, embed: EMBED, dhMute: DH_MUTE, previewSound: PREVIEW_SOUND,
    isShell: IS_SHELL,
    video: video,
    isBusy: function () { return busy; },
    syncDh: syncDh,
    muteBaseVideos: muteBaseVideos,
    apply: apply,
    pollPulse: pollPulse,
    closeWall: closeWall,
    onWindowResized: function (base) {
      VP_SIG = base ? (base.width + 'x' + base.height) : '';
      VP_TRIES = 0;
    },
    sceneList: sceneList, activeIndex: activeIndex, stepIndex: stepIndex, sceneLabel: sceneLabel,
    DISPLAY_RATIOS: DISPLAY_RATIOS, DISPLAY_DEFAULT: DISPLAY_DEFAULT,
    displaySize: displaySize, ratioIndexOf: ratioIndexOf, displayLabel: displayLabel
  });
  function hudSyncState(s) { wallHud.syncState(s); }

  /* 实时消息流（2026-12 拆到 stream-overlay.js） */
  var streamOverlay = createStreamOverlay({ preview: PREVIEW, embed: EMBED });
  function streamSyncState(s) { streamOverlay.syncState(s); }
  function streamPush(ev) { streamOverlay.push(ev); }
  function streamReply(ev) { streamOverlay.reply(ev); }

  /* 预览「连不上 / 没有画面」要说话，不能只留一块空白（2026-12 用户：LiveTalking 明明连上了，
     右栏预览却什么都没有，界面上也没任何解释）。iframe 里写一句 + 回报父页面（数字人管理右栏
     显示红字）；主窗口 / 格子不需要，别把调试信息糊到上播画面上。 */
  function previewUnavailable(message) {
    var text = String(message || '').trim();
    /* 预览连不上的原因一定要留在客户端日志里：这只 iframe 的 #dh-tip 在右栏小窗里几乎看不见，
       而「试一句」报的是另一句更笼统的话（2026-12-12 用户：「现在连不上了」却查不到原因）。 */
    if (text) wallLog('数字人画面不可用：' + text);
    showDhTip(text);
    if (!PREVIEW) return;
    try {
      window.parent.postMessage({ type: 'dh-preview-error', error: text }, window.location.origin);
    } catch (e) {}
  }

  function waitIce(conn) {
    return new Promise(function (resolve) {
      if (conn.iceGatheringState === 'complete') return resolve();
      var done = false;
      function finish() {
        if (done) return;
        done = true;
        conn.removeEventListener('icegatheringstatechange', onChange);
        resolve();
      }
      function onChange() { if (conn.iceGatheringState === 'complete') finish(); }
      conn.addEventListener('icegatheringstatechange', onChange);
      setTimeout(finish, 1500);
    });
  }

  function resetDh() {
    clearDhSession();
    if (DH_ONE_SESSION) dhLeaseDrop(dhRole());   /* 单会话模式：拆掉就不再占名额 */
    DH_NO_PIC_SINCE = 0;
    if (DH_DISC_TIMER) {
      clearTimeout(DH_DISC_TIMER);
      DH_DISC_TIMER = null;
    }
    dhPeerProvider = '';
    if (pc) {
      /* 先把 pc 摘掉再 close：onconnectionstatechange 里「pc !== conn 就是自己关的」
         这条判据才成立。某些实现 close 会同步回调，先 close 会被当成「连接断了」，
         把刚拿到的真实报错（例如 avatar_id not found）覆盖成一句没用的「closed」。 */
      var dying = pc;
      pc = null;
      try { dying.close(); } catch (e) {}
    }
    dhStream = null;
    dhVideo.srcObject = null;
    dhReady = false;
    syncDh();
    /* 主窗口画布上没有数字人素材：不重连、也不反复打 /api/digital-human；
       预览 / 画布取景框（PREVIEW）不受影响。预热连接（DH_WARM）照常重连——
       它就是为了「摆上素材立刻有人」才先连的。 */
    if (!PREVIEW && !AVATAR_LAYER && !DH_WARM && !HUB_WATCH_WANT) return;
    if (dhTimer) return;
    var wait = DH_RETRY_DELAYS[Math.min(DH_RETRY, DH_RETRY_DELAYS.length - 1)];
    DH_RETRY += 1;
    dhTimer = setTimeout(function () {
      dhTimer = null;
      dhStatus(function (st) {
        if (!st.ok) return;
        /* 2026-12-05 用户：「数字人未启用的时候不用定时扫描 offer 接口」。
           数字人整体没启用时，预览也别再自动重连——以前 SOLO/ONLY_DH 走 forced 一路连，
           服务没启动就每 3~60 秒重试一次 /offer，浏览器网络面板一直红。
           用户主动点「检测 / 启用服务商」会直接发 dh-preview-on 连一次，不靠这里重试。 */
        if (!st.enabled && !(ONLY_DH && st.online) && !HUB_WATCH_WANT) return;
        /* 重连也要认「这块预览连的是哪一家」：以前只看全局 enabled，预览一家没启用的
           服务商时第一轮失败就再也不重连了（数字人管理页明明选了它，却永远黑着）。 */
        var forced = !!SOLO || ONLY_DH;
        var want = digitalWant(st);
        if (want === 'vidu') return;
        if (DH_MIRROR) { syncMirror(want); return; }
        if (forced || st.enabled || HUB_WATCH_WANT) { dhProvider = want; connectDh(); }
      });
    }, wait);
  }

  function connectDh() {
    /* 方案 B：后端说画面走 MJPEG（LiveTalking 带 --output mjpeg 启动）时，
       根本不建 PeerConnection——拉 <img> 就行，多个页面共享同一条字节流。 */
    if (!DH_MODE_READY) return;
    if (DH_MJPEG) { startMjpeg(); return; }
    if (DH_MIRROR) { syncMirror(dhProvider); return; }
    if (pc || PREVIEW_NO_HUMAN) return;
    /* 云端（Vidu）不走本机 WebRTC：画面由它自己经 RTC 推过来（见 joinVidu）。
       正常由上面 syncDigital 的 want==='vidu' 分支挡掉；这里再兜一道——旧界面 / 旧缓存
       还会发 dh-preview-on，别让它去打 /offer 换一串 400（2026-12-05 用户现场）。 */
    if (dhProvider === 'vidu' || (SOLO && PREVIEW_PROVIDER === 'vidu')) return;
    /* 租约：同一时刻只让一条实时会话活着（见上面 dhRole / dhLeaseAllows 的注释）。
       让位的那块不进重连循环——syncDigital 每 3 秒还会来问一次，租约一空就自己接上。 */
    var leaseRole = dhRole();
    if (DH_ONE_SESSION) {
      if (!dhWantsSession(leaseRole)) return;   /* 自己不想占（藏起来的直播窗口）：安静退出 */
      if (!dhLeaseAllows(leaseRole)) {
        dhLeaseBlocked(leaseRole);
        return;
      }
      dhLeaseClaim(leaseRole);
      DH_LEASE_MSG = '';
    }
    DH_LAST_TRY = Date.now();
    DH_NO_PIC_SINCE = 0;   /* 新的一条连接：看门狗的计时重新开始 */
    /* 2026-12 用户：「直播间没有添加数字人素材，直播窗口里不要调 /offer」——
       主窗口没有 avatar 图层就根本不建 WebRTC 会话（预览 / 取景框照旧）。
       预热（DH_WARM）是这条的例外：先把会话建好，摆上素材就不用等模型预热。 */
    if (!PREVIEW && !AVATAR_LAYER && !DH_WARM && !HUB_WATCH_WANT) return;
    var offerProvider = String(dhProvider || QS.get('provider') || GRID_MAIN || '').trim().toLowerCase();
    dhPeerProvider = offerProvider;
    var conn = new RTCPeerConnection({ iceServers: [] });
    pc = conn;
    var stream = new MediaStream();
    dhStream = stream;
    dhVideo.srcObject = stream;
    conn.addTransceiver('video', { direction: 'recvonly' });
    conn.addTransceiver('audio', { direction: 'recvonly' });
    conn.ontrack = function (ev) {
      stream.addTrack(ev.track);
      wallLog('收到数字人远端轨道：' + ev.track.kind + '（streams=' + ((ev.streams && ev.streams.length) || 0) + '）');
      /* 真的收到画面了：这次连接算成功，重连退避清零 */
      DH_RETRY = 0;
      if (DH_DISC_TIMER) {
        clearTimeout(DH_DISC_TIMER);
        DH_DISC_TIMER = null;
      }
      dhReady = true;
      /* 从云端（Vidu）切回本机 WebRTC 时解冻：冻结标志只该管云端那一场，
         不然切回 LiveTalking 画面会一直停在旧快照上。 */
      dhFrozen = false;
      syncDh();
      syncIdle(!!(last && last.url));
      applyView();
      postDhNatural();
      dhPlay();
      if (DH_TEST_PENDING) postDhTest(true, '');
      if (PREVIEW) {
        try {
          window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin);
          /* 一有画面就把上一次的「连不上」清掉，别让红字一直挂着 */
          window.parent.postMessage({ type: 'dh-preview-error', error: '' }, window.location.origin);
        } catch (e) {}
      }
    };
    /* 连接状态的每一次变化都记一条（2026-12-12 现场：预览连上几十秒后报 failed，
       可服务端日志里那条会话一直好好的，两边对不上——只有窗口自己知道 ICE 走到哪一步、
       到底有没有收到 track）。只在状态真的变了时记一行，不会刷屏。 */
    var DH_STATE_LOG = '';
    function logDhState(tag) {
      var s = String(conn.connectionState) + ' / ice=' + String(conn.iceConnectionState)
        + ' / sig=' + String(conn.signalingState);
      if (s === DH_STATE_LOG) return;
      DH_STATE_LOG = s;
      wallLog('连接状态 ' + s + (tag ? '（' + tag + '）' : '')
        + ' 画面=' + ((dhVideo && dhVideo.videoWidth) || 0) + 'x' + ((dhVideo && dhVideo.videoHeight) || 0));
    }
    conn.oniceconnectionstatechange = function () { logDhState('ice'); };
    conn.onsignalingstatechange = function () { logDhState('signaling'); };
    conn.onconnectionstatechange = function () {
      logDhState('connection');
      var cs = conn.connectionState;
      if (cs === 'connected') {
        DH_RETRY = 0;
        if (DH_DISC_TIMER) {
          clearTimeout(DH_DISC_TIMER);
          DH_DISC_TIMER = null;
        }
        return;
      }
      /* disconnected 常常能自己恢复（切网、机器忙一阵）。这里先等 10 秒：
         立刻拆掉会马上新建一个 LiveTalking 会话，抖动几次就把 5 个名额占满了。 */
      if (cs === 'disconnected') {
        if (DH_DISC_TIMER || pc !== conn) return;
        var tryReset = function () {
          DH_DISC_TIMER = null;
          if (pc !== conn || conn.connectionState === 'connected') return;
          /* 正在口播时绝不重连（2026-12 用户：「口型同步还没播报完成，队列中就关闭了；
             缓存存的也不是这句」）：LiveTalking 忙着出画面时 peer 常短暂 disconnected，
             这时拆掉重连会换一个新会话——后端还在往老会话投音频，查「还在说吗」却打到了
             新会话（永远 false），队列提前放行；停录 / 取录像也按新会话 id，拿不到或拿错。
             等这一句念完再重连，下一句自然用新会话。 */
          if (dhSpeaking) {
            DH_DISC_TIMER = setTimeout(tryReset, 3000);
            return;
          }
          resetDh();
        };
        DH_DISC_TIMER = setTimeout(tryReset, 10000);
        return;
      }
      if (cs === 'failed' || cs === 'closed') {
        if (pc !== conn) return;   /* 自己 close 的，别再来一轮（也别报「连不上」给预览） */
        var lost = '连不上这家数字人（' + cs + '）：检查服务地址 / 形象 id，确认服务已启动';
        if (DH_TEST_PENDING) postDhTest(false, lost);
        /* 预览这块没有别的反馈渠道：把原因写回数字人管理右栏 */
        if (PREVIEW) previewUnavailable(lost);
        resetDh();
      }
    };
    conn.createOffer()
      .then(function (offer) { return conn.setLocalDescription(offer); })
      .then(function () { return waitIce(conn); })
      .then(function () {
        var local = conn.localDescription || {};
        return fetch('/api/digital-human/offer', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            sdp: local.sdp || '',
            type: local.type || 'offer',
            /* 格子模式（embed）虽然按预览画，offer 仍按「上播」发：
               后端于是把这条会话记到 channel:<provider> 槽，播报时音频才投得到这一路。 */
            preview: PREVIEW && !EMBED,
            /* 方案 C：同一家服务的不同预览位分槽记会话（canvas / preview / wall），
               谁重连都不会把对方那一槽顶掉（后端 preview:<provider>:<role>）。 */
            role: dhRole(),
            /* 预览可以指定看哪家服务商（/wall?preview=1&provider=musetalk）；
               多路同屏时原生 #dh 固定连第一格那家（GRID_MAIN） */
            provider: offerProvider
          })
        });
      })
      .then(function (r) {
        /* 后端失败时会带一句人话（detail / error，例如「avatar_id not found」）：
           以前直接当 null 丢掉，预览只剩一块空白，谁也猜不到是哪里错了。 */
        return r.json().catch(function () { return null; }).then(function (body) {
          if (r.ok && body) return body;
          return { __error: String((body && (body.detail || body.error)) || ('HTTP ' + r.status)) };
        });
      })
      .then(function (ans) {
        if (!ans || !ans.sdp) {
          var why = String((ans && ans.__error) || '数字人没有返回 SDP');
          if (DH_TEST_PENDING) postDhTest(false, why);
          if (PREVIEW) previewUnavailable('数字人没给出画面：' + why);
          resetDh();
          return;
        }
        /* 哪一路的会话都要记住——关窗时靠它通知后端释放：
           主窗口=main，格子（embed）走 channel:<provider>，预览 iframe=preview:<provider>。 */
        /* 取景框不上报（见 dhReportsSession）：不上报也就不持有 dhSessionId，
           关掉时 clearDhSession 直接返回，不会去释放别人那一槽的会话。 */
        if (ans.sessionid && dhReportsSession()) {
          dhSessionId = String(ans.sessionid);
          var slotKind = dhSlotKind();
          var peer = String(dhPeerProvider || '').trim().toLowerCase();
          var curProv = String((PULSE_DIGITAL && PULSE_DIGITAL.provider) || '').toLowerCase();
          if (!PREVIEW && peer && curProv && peer !== curProv) slotKind = 'channel';
          dhSessionKind = slotKind;
          dhSessionProvider = peer;
          startDhKeepAlive();
        }
        return conn.setRemoteDescription({ type: ans.type || 'answer', sdp: ans.sdp });
      })
      .catch(function (err) {
        var why = '连不上数字人信令（检查地址/服务）';
        if (DH_TEST_PENDING) postDhTest(false, why);
        if (PREVIEW) previewUnavailable(why + '：' + ((err && err.message) || err));
        resetDh();
      });
  }

  /* ── Vidu（云端）：阿里云 ARTC Web SDK 收画面 ──
     SDK 从 CDN 取（打包版也走网络）。取不到就只提示一句：背景图 / 视频素材 / 挂件照常能看，
     别让整个绿幕窗口因为一家云端服务商不可用而白屏。 */
  var RTC_SDK = 'https://g.alicdn.com/apsara-media-box/imp-web-rtc/7.1.9/aliyun-rtc-sdk.js';
  var rtcSdkPromise = null;

  function loadRtcSdk() {
    if (window.AliRtcEngine) return Promise.resolve();
    if (rtcSdkPromise) return rtcSdkPromise;
    rtcSdkPromise = new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = RTC_SDK;
      s.async = true;
      s.onload = function () { resolve(); };
      s.onerror = function () { rtcSdkPromise = null; reject(new Error('sdk-load-failed')); };
      document.head.appendChild(s);
      setTimeout(function () { if (!window.AliRtcEngine) { rtcSdkPromise = null; reject(new Error('sdk-timeout')); } }, 20000);
    });
    return rtcSdkPromise;
  }

  var viduBindLogged = '';
  function bindViduView(uid) {
    if (!rtcEngine) return;
    try { rtcEngine.setRemoteViewConfig(dhVideo, uid, 1); } catch (e) {}
    try { rtcEngine.setRemoteViewConfig(dhVideo, uid, 2); } catch (e) {}
    dhReady = true;
    syncDh();
    applyView();
    var p = dhVideo.play();
    if (p && p.catch) p.catch(function () {});
    /* 绑上之后再看一眼「到底有没有画面」：宽高一直是 0 就说明 RTC 只给了音频 /
       轨道没订阅上，窗口当然是黑的——这条日志能直接把责任分到「云端没推画面」还是
       「窗口没画」。只记一次，别把日志刷满。 */
    setTimeout(function () {
      var size = (dhVideo.videoWidth || 0) + 'x' + (dhVideo.videoHeight || 0);
      if (viduBindLogged === uid + size) return;
      viduBindLogged = uid + size;
      wallLog('绑定画面 uid=' + uid + ' 尺寸=' + size + ' readyState=' + dhVideo.readyState + ' paused=' + dhVideo.paused);
    }, 1500);
  }

  function leaveVidu() {
    var engine = rtcEngine;
    var had = !!(engine && (rtcJoined || rtcKey));
    rtcJoined = false;
    rtcJoining = '';
    rtcKey = '';
    dhReady = false;
    /* 只退出频道，**不 destroy**：阿里云 SDK 是全局单例，destroy 之后下一次 getInstance
       要重建整个引擎（内部 worker / 解码器）。Vidu 空闲十几秒就挂断会话、下一条再建，
       一个晚上要进出几十次——每次重建引擎正是「画面一直黑」的高发点（2026-12-06 现场）。 */
    if (had) {
      try { if (engine) engine.leaveChannel(); } catch (e) {}
      rtcLeaseRelease();
      wallLog('退出 Vidu 频道（会话收掉）');
    }
    /* 先冻住最后一帧（黑的就换回上一张人像），淡出时看到的还是人，不是黑片 */
    freezeDhFrame();
    /* 2026-12-06 用户：「vidu 回复完成、关闭后屏幕黑屏，数字人没切回视频层」——
       云端把人一断，#dh 会停在最后一帧（黑），抠像后的 #dhc 又整窗不透明地压着视频。
       先让 #dhc 的 opacity 过渡（.15s）把最后一帧淡掉、露出视频层，再清画布：
       立刻清等于硬切，留着淡出看不出切换。淡出期间又开了新会话就别擦（会擦掉新画面）。 */
    setTimeout(function () {
      /* 引擎现在常驻（不 destroy），判断「是不是已经开了新一场」要看入会状态，
         不能再看 rtcEngine 在不在——否则这块画布永远擦不掉。 */
      if (rtcJoined) return;
      try { if (dhCtx && dhCanvas) dhCtx.clearRect(0, 0, dhCanvas.width, dhCanvas.height); } catch (e) {}
    }, 220);
    syncDh();
  }

  /* 引擎只建一次、事件只挂一次：Vidu 会话是「一开口建、空闲挂断就拆」的，
     一晚上要进出几十次，重建引擎/重复挂监听只会越来越慢。 */
  var rtcBound = false;

  function rtcEngineOnce() {
    var engine = rtcEngine || window.AliRtcEngine.getInstance();
    rtcEngine = engine;
    if (rtcBound) return engine;
    rtcBound = true;
    try { window.AliRtcEngine.setLogLevel(0); } catch (e) {}
    engine.on('remoteUserOnLineNotify', function (uid) {
      showDhTip('');
      wallLog('远端上线 uid=' + uid);
      /* 新人进来了：解冻、丢掉上一场的旧快照，别把上一条的最后一帧留着当新画面 */
      dhFrozen = false;
      dhSnap = null;
      bindViduView(uid);
      setTimeout(function () { bindViduView(uid); }, 1500);
    });
    engine.on('videoSubscribeStateChanged', function (uid) { bindViduView(uid); });
    engine.on('remoteUserOffLineNotify', function () {
      /* 云端把人撤了：先冻帧（黑帧就换回上一张人像），再隐藏数字人层，淡出回视频 */
      wallLog('远端下线（会话结束）');
      freezeDhFrame();
      dhReady = false;
      syncDh();
      syncIdle(!!(last && last.url));
    });
    return engine;
  }

  function joinVidu(rtc) {
    var key = String(rtc.channel_id || '') + '|' + String(rtc.user_id || '') + '|' + String(rtc.token || '').slice(-12);
    /* 同一个频道 / 同一份 token 就别重复入会（3 秒心跳会一直调进来） */
    if (rtcJoined && key === rtcKey) return;
    /* **入会途中更不能再进来**：入会要 1~3 秒，而 syncDigital 会被 3 秒心跳和 WS 事件
       反复触发；以前这里没有「在途」标记，第二次调用会把刚建的引擎 leaveChannel 掉、
       再重建一个重新入会——于是永远停在「入会中 → 被拆 → 重建」，窗口一直是黑的
       （2026-12-06 用户现场：日志说会话就绪、rtc=有，直播窗口全黑）。 */
    if (rtcJoining === key) return;
    var joinedKey = key;
    rtcJoining = joinedKey;
    loadRtcSdk().then(function () {
      if (!window.AliRtcEngine) {
        rtcJoining = '';
        wallLog('阿里云 RTC SDK 没加载出来');
        showDhTip('Vidu 画面需要阿里云 RTC SDK');
        return;
      }
      var engine = rtcEngineOnce();
      /* 换了频道（新会话）或上一次入会还没落地：先把旧频道退掉再入，
         别两条频道同时挂着、也别让两次 joinChannel 叠在一起 */
      if (rtcJoined || rtcKey) {
        try { engine.leaveChannel(); } catch (e) {}
        rtcJoined = false;
      }
      rtcKey = joinedKey;
      wallLog('入会中：channel=' + rtc.channel_id + ' user=' + rtc.user_id);
      try { engine.setChannelProfile('communication'); } catch (e) {}
      try { engine.setDefaultPublishLocalAudioStream(false); } catch (e) {}
      try { engine.setDefaultPublishLocalVideoStream(false); } catch (e) {}
      try { engine.setDefaultSubscribeAllRemoteAudioStreams(true); } catch (e) {}
      try { engine.setDefaultSubscribeAllRemoteVideoStreams(true); } catch (e) {}
      var joined;
      try {
        joined = engine.joinChannel(rtc.token, rtc.user_id);
      } catch (err) {
        rtcJoining = '';
        wallLog('入会抛错：' + ((err && err.message) || err));
        showDhTip('Vidu 进 RTC 频道失败：' + ((err && err.message) || err));
        return;
      }
      Promise.resolve(joined).then(function () {
        if (rtcKey !== joinedKey) return;   /* 期间又换了频道：这次结果作废 */
        rtcJoined = true;
        rtcJoining = '';
        rtcLeaseClaim();
        wallLog('已入会：' + rtc.channel_id);
        /* 新一场已经进频道：解冻。dhReady 还是 false，keyGreen 不会拿旧视频画黑帧，
           等 remoteUserOnLineNotify / bindViduView 真的绑上远端画面才开始画。 */
        dhFrozen = false;
        syncDh();
      }).catch(function (err) {
        if (rtcKey === joinedKey) rtcJoining = '';
        wallLog('入会失败：' + ((err && err.message) || err));
        showDhTip('Vidu 进 RTC 频道失败：' + ((err && err.message) || err));
      });
    }).catch(function () {
      rtcJoining = '';
      wallLog('SDK 加载失败（g.alicdn.com 不通）');
      showDhTip('Vidu 画面需要阿里云 RTC SDK（g.alicdn.com 加载失败，检查网络）');
    });
  }

  /* 唯一的「该连哪一家」判断：换服务商 / 关掉数字人都在这里收尾 */
  var dhPollEnabled = false;   /* 数字人没启用时别去轮询 /api/digital-human（用户 2026-11-28） */
  var DH_ENABLED = false;      /* 数字人总开关开着且画布上有数字人素材（wall_state.digitalEnabled）；
                                  2026-12-24 用户：数字人无连接时直播窗口不该再播初始视频待机片 */
  /* 会话预热（2026-12 用户：「直播间添加数字人，要等几秒才显示；直播窗口里也要等几秒，
     希望能实时显示」）：LiveTalking 一条 WebRTC 连接就是一个会话，开一条要预热模型
     （2~3 秒），以前必须等画布上真的摆进 avatar 图层才去 /offer，主播看到的就是这几秒空白。
     后端 wall_state.digitalWarm 说「数字人开着、是实时那家」时，这里先把会话连好——图层
     一摆上去（画布 / 换场景）就已经有人。只在上播窗口里做：预览 iframe、多路格子都不是上播窗，
     它们各自预热会白占 LiveTalking 的 5 个会话名额。 */
  var DH_WARM = false;

  /* 预览页（数字人管理）点了哪家服务商，隐藏直播窗口就把唯一会话连到哪家；
     正在播报 / 口播中不打断，等这一句念完下一次心跳再切。 */
  function overrideWant() {
    return String((PULSE_DIGITAL && PULSE_DIGITAL.preview) || PREVIEW_WANT || '').trim().toLowerCase();
  }

  function digitalWant(st) {
    var pick = SOLO ? PREVIEW_PROVIDER : '';
    var forced = !!SOLO || ONLY_DH;
    if (forced) return pick || st.provider;
    var multi = gridOn();
    if (multi && GRID_MAIN) return GRID_MAIN;
    var ov = overrideWant();
    if (ov && !wallPlaying && !dhSpeaking) return ov;
    return st.provider;
  }

  function syncDigital() {
    /* solo 预览（数字人管理 › 数字人画面）就是要看人：不管这家有没有「启用服务商」，连得上就连。
       provider 参数没带时退回当前服务商——预览 iframe 早于左栏选中项渲染的情况也照样出画。 */
    /* only=dh（「直播间」画布上那一层数字人素材的取景框）也要连：这块就是专门用来看人的，
       不能只认全局 digitalEnabled——没点「启用服务商」时它会永远黑着（用户 2026-12 现场）。 */
    /* 数字人管理的预览只连左栏选中的那一家（?provider=）。以前 Vidu 被排除在 forced 之外，
       点 Vidu 时 want 退回「当前启用的服务商」，这块预览放的是别家的人
       （2026-12-05 用户：「点击左侧服务商，右侧圈起来的都属于这个服务商的」）。 */
    var pick = SOLO ? PREVIEW_PROVIDER : '';
    var forced = !!SOLO || ONLY_DH;
    var ov0 = overrideWant();
    /* 主窗口（不是预览 / 取景框、也没有多路同屏）且画布上没有数字人素材：
       不请求 /api/digital-human，更不会走到 /offer。
       例外是「预热」（DH_WARM）：数字人开着、是实时那家——这时窗口把会话先建好，
       图层一摆上去（或换个有数字人的场景）就是现成画面，不用再等那 2~3 秒。
       注意这里只是「不拦」，连不连由下面 st.enabled / online 那几道闸决定；
       已经连上的预热连接也绝不能被这一支拆掉（2026-12 用户：「要等几秒才显示」）。 */
    if (!PREVIEW && !AVATAR_LAYER && !DH_WARM && !MIRROR_WATCHED && !ov0) {
      if (pc) resetDh();
      if (rtcEngine) leaveVidu();
      dhProvider = '';
      showDhTip('');
      return;
    }
    if (!dhPollEnabled && !forced && !MIRROR_WATCHED && !ov0) {
      /* 没启用：把可能残留的那路收掉，然后什么都不请求 */
      if (pc) resetDh();
      if (rtcEngine) leaveVidu();
      dhProvider = '';
      showDhTip('');
      return;
    }
    dhStatus(function (st) {
      /* 状态没问到：保持现状（连接还好好的就别动），6 秒后下一轮再问 */
      if (!st.ok) return;
      /* 2026-12-05 用户：「数字人未启用的时候不用定时扫描 offer 接口」。
         solo 预览（数字人管理右栏）在数字人没启用、且还没被「检测 / 启用 / 刷新预览」主动连过时，
         不再自动建会话：否则每 6 秒一轮 syncDigital 都会打一次 /offer。
         2026-12-23 起预览位改走镜像，DH_MIRROR 在 solo 下恒为 true，原来用 !DH_MIRROR 当闸门
         就永远不成立：没启用也会自动拉 /mirror.mjpg、POST /mirror/watch，等不到画面再兜底直连，
         日志里冒出一串「数字人画面不可用」。镜像模式改看「有没有主动连过」（MIRROR_PROVIDER），
         只有检测 / 启用 / 刷新预览（dh-test / dh-preview-on）才会建镜像并登记。
         ONLY_DH（直播间画布取景框）保持老行为：服务在线就让看，方便摆位。 */
      if (SOLO && !st.enabled && !pc && !MIRROR_PROVIDER) {
        if (rtcEngine) leaveVidu();
        dhProvider = '';
        return;
      }
      var multi = gridOn();
      var ov = overrideWant();
      var want = digitalWant(st);
      var wantOverride = (!forced && !multi && ov && !wallPlaying && !dhSpeaking) ? ov : '';
      HUB_WATCH_WANT = !PREVIEW && (!!wantOverride || (MIRROR_WATCHED && !st.enabled && !!st.online));
      /* only=dh：服务商没启用但服务在线也试着连，别让取景框空着；
         预览（solo）：选中哪家就试哪家，连不上再由 connectDh 把原因回报给右栏；
         多路同屏：只要总开关开着就保持主通道那条连接 */
      /* 上播窗口的预热连接（DH_WARM）也算「该活着」：它此刻可能还没摆数字人素材，
         拆掉就等于下次摆上去又得重连一次（那 2~3 秒又回来了）。 */
      var live = ONLY_DH ? !!(st.enabled || st.online)
        : (forced ? true : (multi ? true : (!!st.enabled || DH_WARM || !!wantOverride
          || (MIRROR_WATCHED && !st.enabled && !!st.online))));
      if (!live) {
        if (pc) resetDh();
        if (rtcEngine) leaveVidu();
        dhProvider = '';
        return;
      }
      /* 镜像页（数字人管理预览 / 画布取景框）不建 WebRTC：只拉直播窗口推来的画面。 */
      if (DH_MIRROR && want !== 'vidu') {
        if (rtcEngine) leaveVidu();
        dhProvider = want;
        syncMirror(want);
        return;
      }
      /* 形象 / 端点变了：现在这条连接里跑的还是上一个人，必须扔掉重建。
         （后端 snapshot 报的 avatarId / server；这条只在「已经连上过」时触发，
         首次连接照旧走下面的节流。） */
      var sig = want + '|' + String(st.server || '') + '|' + String(st.avatar || '');
      var sigChanged = false;
      if (pc && DH_SIG && sig !== DH_SIG) {
        sigChanged = true;
        wallLog('数字人端点变了（' + DH_SIG + ' → ' + sig + '），重连');
        resetDh();
      }
      DH_SIG = sig;
      if (want !== dhProvider) {
        /* 换服务商：先把另一条路彻底收掉，别让两家同时占着 #dh */
        if (pc) resetDh();
        if (rtcEngine) leaveVidu();
        dhProvider = want;
        showDhTip('');
      }
      if (want === 'vidu') {
        /* 看不见的窗口不许占 RTC：一个会话只有一份观众凭证，隐藏的预览 iframe
           抢过去之后上播窗口就只剩黑屏（2026-12-06 现场）。切回来时下一步心跳会重新入会。 */
        var leaseOk = rtcLeaseAllows();
        if (!pageVisible() || !leaseOk) {
          if (rtcEngine && (rtcJoined || rtcJoining)) {
            leaveVidu();
            wallLog(!pageVisible() ? '页面不可见，让出 RTC' : '画面正由上播窗口显示，预览先让出 RTC');
          }
          if (!leaseOk && (SOLO || PREVIEW)) {
            previewUnavailable('Vidu 的画面正在「直播窗口」里播放：同一份云端凭证只能给一个窗口，先关掉直播窗口再回来看预览');
          }
          return;
        }
        /* rtc 凭证只属于「当前启用」的那家：预览别家 Vidu 时拿这份会放错人，
           所以只在「没指定 / 指定的正是当前这家」时才入会。 */
        if (st.rtc && (!pick || pick === st.provider)) {
          joinVidu(st.rtc);
        } else {
          /* 这一场已经收了（云端空闲挂断 / 关掉数字人 / 换了形象）：必须真的退出 RTC。
             以前这里只写一句提示就 return，rtcEngine 还挂着、dhReady 还是 true，
             #dhc 停在最后一帧黑画面上，整窗盖住视频层——用户看到的就是「回复完黑屏、
             数字人没切回视频」（2026-12-06 现场）。 */
          var hadSession = !!rtcEngine;
          if (rtcEngine) leaveVidu();
          dhReady = false;
          syncDh();
          syncIdle(!!(last && last.url));
          if (SOLO || PREVIEW) {
            previewUnavailable('Vidu 是云端服务商：先启用它（或点「说这句」）建好云端会话，这块预览才会显示它的画面');
          } else if (hadSession) {
            /* 上播窗口：刚收掉一场，恢复成视频画面，别把调试提示糊在直播画面上 */
            showDhTip('');
          }
        }
        return;
      }
      showDhTip('');
      /* 连接失败后别每个心跳都重试 /offer：resetDh 已经按 DH_RETRY_DELAYS 退避了一次，
         这里再加一道「上次尝试至少过去 8 秒」的门槛，避免网络面板一串红。
         形象 / 地址刚改过是用户主动操作，不等退避：立刻按新形象连一次，
         否则界面上要等好几秒才换人，看起来还是「改了没用」。 */
      if (!pc && (Date.now() - DH_LAST_TRY > 8000 || sigChanged)) {
        if (sigChanged && dhTimer) {
          clearTimeout(dhTimer);
          dhTimer = null;
        }
        if (!dhTimer) connectDh();
      }
    });
  }

  /* 初始化到这里就算跑起来了：index.html 里那段普通脚本 12 秒后会看这个标记，
     没立起来就是「模块根本没执行」（链接失败 / 初始化抛错），它会报一条到客户端日志。 */
  window.__wallBooted = true;

  /* ── 方案 B 的音频（2026-12-12；2026-12 拆到 dh-audio.js，这里只接线与保留排障入口）── */
  var dhAudio = createDhAudio({
    preview: PREVIEW, previewSound: PREVIEW_SOUND, layer: DH_LAYER, only: ONLY_DH,
    dhMute: DH_MUTE,
    mjpeg: function () { return DH_MJPEG; },
    hudMuted: function () { return wallHud.isMuted(); },
    wallHidden: function () { return WALL_HIDDEN; },
    provider: dhStreamProvider, log: wallLog
  });
  var DH_AUDIO = dhAudio.state;
  try {
    window.__dhAudio = DH_AUDIO;   /* 排障用：看 PCM 有没有进来 */
    window.__dhDbg = function () {
      var s = dhFrameSize();
      return {
        mjpeg: DH_MJPEG, modeReady: DH_MODE_READY, prio: dhAudio.prio(),
        want: dhAudio.wanted(),
        preview: PREVIEW, previewSound: PREVIEW_SOUND, layer: DH_LAYER, only: ONLY_DH,
        mute: DH_MUTE, hidden: WALL_HIDDEN, provider: dhStreamProvider(),
        img: [s.w, s.h], audio: { on: DH_AUDIO.on, bytes: DH_AUDIO.bytes, ctx: DH_AUDIO.ctx ? DH_AUDIO.ctx.state : '-' }
      };
    };
  } catch (e) {}
  function dhAudioPrio() { return dhAudio.prio(); }
  function dhAudioWanted() { return dhAudio.wanted(); }
  function dhAudioStop() { dhAudio.stop(); }
  function dhAudioStart() { dhAudio.start(); }
  function syncDhAudio() { dhAudio.sync(); }

  /* 先问后端走哪条画面通道，再开始心跳/连接：确认是 MJPEG 就完全不碰 WebRTC。 */
  detectStreamMode(function () {
    DH_MODE_READY = true;
    /* solo 预览（数字人管理右栏）的 MJPEG 也不在开页时自动连：没启用时等用户点
       检测 / 启用 / 刷新预览（dh-test / dh-preview-on → connectDh）再拉 stream.mjpg；
       启用状态由下一拍 syncDigital 按 st.enabled 放行。 */
    if (DH_MJPEG && !SOLO) startMjpeg();
    syncDigital();
  });
  /* 上播窗口（hub）把 WebRTC 画面缩宽上报给预览/取景框；镜像页只登记观看。 */
  setInterval(mirrorPublishTick, 250);
  window.addEventListener('pagehide', mirrorReleaseWatch);
  window.addEventListener('beforeunload', mirrorReleaseWatch);

  pollPulse();
  connect();
  /* 唯一的心跳（3 秒）：绿幕播放状态 / 数字人快照 / 取景位置一起拿；
     WS 收到 video / digital_human / config_updated 会立刻再触发一次，所以变化是即时的，
     定时器只是「WS 断线」的兜底。 */
  setInterval(pollPulse, 3000);
  /* 入会了却一直没画面（被别的窗口抢走 / 轨道没订阅上）：退一次再进，同一场最多 3 次。
     现场：3 个窗口共用一份观众凭证，只有 1 个能拿到画面——上播窗口得能自己抢回来。 */
  var viduZeroSince = 0;
  var viduRetryKey = '';
  var viduRetryCount = 0;
  function viduWatchdog() {
    if (!rtcJoined || !rtcEngine) { viduZeroSince = 0; return; }
    rtcLeaseClaim();   /* 在播就每 3 秒续一次租约（窗口卡死/关掉时 8 秒自然过期） */
    if (dhVideo && dhVideo.videoWidth > 0) { viduZeroSince = 0; return; }
    if (!viduZeroSince) { viduZeroSince = Date.now(); return; }
    if (Date.now() - viduZeroSince < 6000) return;
    viduZeroSince = 0;
    if (rtcKey !== viduRetryKey) { viduRetryKey = rtcKey; viduRetryCount = 0; }
    if (viduRetryCount >= 3) return;
    if (!rtcLeaseAllows()) return;     /* 画面在上播窗口那边：别去抢 */
    viduRetryCount += 1;
    wallLog('入会了但一直没有画面，重入一次（第 ' + viduRetryCount + ' 次）');
    var rtc = PULSE_DIGITAL && PULSE_DIGITAL.rtc;
    leaveVidu();
    if (rtc) joinVidu(rtc);
  }
  setInterval(viduWatchdog, 3000);
  /* ── WebRTC 数字人「连上了却没有画面」的兜底（2026-12-12 用户：「原来数字人还能连接上，
        现在连不上了」）──────────────────────────────────────────────────────
     现场：LiveTalking 服务重启过（换形象 / 崩溃重开，它的日志里能看到 "Using cuda for
     inference" 那一串），之后浏览器这条 pc 的 ICE 被新进程的同一个 UDP 端口接着应答，
     connectionState 一直停在 connected：既不 failed、也没有任何 track 帧进来。页面于是
     彻底卡死——预览黑着、没有红字、也不重连（LiveTalking 那边连一个 /offer 都收不到），
     点「刷新预览」也救不回来，最后「试一句」只能报「数字人窗口还没连上」。
     Vidu 那条路早有 viduWatchdog，WebRTC 这条一直没有，这里按同一口径补上：
     pc 在、没画面、没在口播、页面看得见，超过 DH_NO_PIC_LIMIT 就当成断了，
     走 resetDh 的退避重连（不会每个心跳都新建会话、也不会占满 LiveTalking 的 5 个名额）。 */
  function dhWatchdog() {
    if (!pc) { DH_NO_PIC_SINCE = 0; return; }
    /* 续租；别人优先级更高抢走了（例如主播打开了上播窗口）就让位。 */
    var role = dhRole();
    if (DH_ONE_SESSION) {
      if (!dhWantsSession(role)) {
        wallLog('窗口藏起来了：让出实时会话（露出来会重新连）');
        resetDh();
        return;
      }
      if (!dhLeaseAllows(role)) {
        dhLeaseBlocked(role);
        resetDh();
        return;
      }
      dhLeaseClaim(role);
    }
    if (PREVIEW_NO_HUMAN || !pageVisible()) { DH_NO_PIC_SINCE = 0; return; }
    /* 口播中不拆：LiveTalking 忙着出画面时 pc 会短暂卡一下，拆了就等于换一个新会话
       （后端还在往老会话投音频，这一句会念一半没声，见上面 disconnected 那段）。 */
    if (dhSpeaking) { DH_NO_PIC_SINCE = 0; return; }
    /* 刚发起的这一条：模型预热本来就要几秒，别自己把自己的连接掐了 */
    if (!DH_TEST_PENDING && Date.now() - DH_LAST_TRY < 20000) { DH_NO_PIC_SINCE = 0; return; }
    if (dhVideo && dhVideo.videoWidth > 0) { DH_NO_PIC_SINCE = 0; return; }
    if (!DH_NO_PIC_SINCE) { DH_NO_PIC_SINCE = Date.now(); return; }
    if (Date.now() - DH_NO_PIC_SINCE < DH_NO_PIC_LIMIT) return;
    DH_NO_PIC_SINCE = 0;
    wallLog('数字人连接还在（' + (pc.connectionState || '?') + '）但一直没有画面，重连一次');
    resetDh();
  }
  setInterval(dhWatchdog, 3000);
  /* 隐藏过再露出来可能一直停在 paused（见 resumeDhVideo）：跟着 6 秒戳一下，
     正常播放时它是空转，不做任何事。 */
  setInterval(resumeDhVideo, 6000);
  setupEditor();

  /* 视频位置编辑框：预览里点画面显示四角手柄，再点一次画面收起 */
  function bindPreviewPicks() {
    if (!PREVIEW) return;
    document.addEventListener('click', function (ev) {
      var t = ev.target;
      if (!t || !t.closest) return;
      if (t.closest('#dh-edit')) return;
      activateEdit('video');
    });
  }
  bindPreviewPicks();

  /* 数字人画面「播不动」的两种原因要分开（2026-12-12 现场：直播窗口不显示数字人，
     日志里 ice=connected、轨道也收到了，但画面=0x0 一直不动）：
       · 浏览器策略拦住了**带声音**的自动播放（NotAllowedError）——直播窗口是浏览器弹的
         新窗口，没有用户手势，`play()` 直接被拒，videoWidth 永远是 0，画面一整块黑；
       · 其它加载/解码错误。
     以前这两种都被 `.catch(function () {})` 吞掉，界面上只剩「数字人没出来」。
     现在：被拦就先静音播起来（静音自动播放是允许的，画面立刻有），并置 DH_FORCE_MUTED
     让 syncDh 每次心跳别又把 muted 改回 false（改回去会再次被拒、画面又停）；
     用户点一下窗口 = 有手势了，再解除静音并重新 play()（声音回来）。 */
  var DH_FORCE_MUTED = false;   /* 被自动播放策略逼成静音：等一次用户手势再开声音 */

  function dhPlay() {
    if (!dhVideo) return;
    if (DH_FORCE_MUTED) dhVideo.muted = true;
    var p = dhVideo.play();
    if (!p || !p.catch) return;
    p.catch(function (err) {
      var name = String((err && err.name) || '');
      if (name === 'NotAllowedError' && !dhVideo.muted) {
        DH_FORCE_MUTED = true;
        dhVideo.muted = true;
        var p2 = dhVideo.play();
        if (p2 && p2.catch) p2.catch(function () {});
        wallLog('数字人画面被浏览器拦了「带声音自动播放」，已先静音播放（点一下窗口可恢复声音）');
        return;
      }
      wallLog('数字人画面播放失败：' + name + ' ' + ((err && err.message) || err));
    });
  }

  /* 一次用户手势：解除静音、重新播（浏览器只认用户真的点过 / 按过键） */
  (function bindDhUnmuteOnce() {
    function onGesture() {
      if (!DH_FORCE_MUTED) return;
      DH_FORCE_MUTED = false;
      if (dhVideo) {
        dhVideo.muted = false;
        var p = dhVideo.play();
        if (p && p.catch) p.catch(function () {});
      }
      wallLog('用户已交互：数字人声音恢复');
    }
    window.addEventListener('pointerdown', onGesture, true);
    window.addEventListener('keydown', onGesture, true);
  })();

  /* 页面被藏起来又露出来时把数字人画面「戳」一下：Chromium 对 display:none 里的 <video> 可能
     停了解码，paused 就会一直是 true（画面上是一帧冻结的旧帧）。只在 paused 时才 play()，
     正常播放时什么都不做，所以对绿幕窗口和真直播也没有副作用。 */
  function resumeDhVideo() {
    if (DH_MJPEG || DH_MIRROR) return;   /* <img> 自己会一直刷新，没有 paused 这回事 */
    if (!dhReady || !dhVideo || !dhVideo.paused) return;
    dhPlay();
  }

  /* 预览 iframe 与主界面之间的控制消息（数字人取景 / 真实分辨率回报） */
  window.addEventListener('message', function (ev) {
    if (ev.origin !== window.location.origin) return;
    var data = ev.data || {};
    /* 画布上的数字人素材刚挂上 iframe 时会主动来问一次真实分辨率（见 postDhNatural） */
    if (data.type === 'dh-request-natural') {
      DH_NATURAL = { w: 0, h: 0 };
      postDhNatural();
    }
    if (data.type === 'dh-test') {
      PREVIEW_LIVE = true;
      DH_TEST_PENDING = true;
      syncDh();
      syncIdle(!!(last && last.url));
      if (DH_MIRROR) {
        syncMirror(PREVIEW_PROVIDER || dhProvider || '');
        if (dhReady) postDhTest(true, '');
        else mirrorWaitFresh(20000, function (ok, err) {
          /* 镜像等不到已在兜底直连（DH_MIRROR=false）：这条检测结果交给直连的 ontrack 回调出，
             别在这里补一个「通道已切换」把直连的成功状态盖掉。 */
          if (!ok && !DH_MIRROR) return;
          postDhTest(ok, err || '');
          if (ok) {
            try { window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin); } catch (e) {}
          } else if (PREVIEW) previewUnavailable(err);
        });
      }
      else if (dhReady) postDhTest(true, '');
      else if (!pc) connectDh();
      /* 连接还在但一直没画面（服务重启后的僵尸连接）：「检测」是用户主动要一次画面，
         这时候必须真的重建一次，不然点了等于没点。 */
      else if (Date.now() - DH_LAST_TRY > 15000) {
        wallLog('「检测」要求重连（连接还在但没有画面），重建这次会话');
        resetDh();
        connectDh();
      }
    }
    if (data.type === 'dh-preview-on') {
      PREVIEW_LIVE = true;
      /* 主动连过就记住这一家：否则下一轮 syncDigital 会以为「换了服务商」，
         把刚建好的预览连接拆掉再重连一次（白多一个 /offer）。 */
      if (SOLO && PREVIEW_PROVIDER) dhProvider = PREVIEW_PROVIDER;
      syncDh();
      syncIdle(!!(last && last.url));
      if (DH_MIRROR) {
        var mp = PREVIEW_PROVIDER || dhProvider || '';
        syncMirror(mp, !dhReady);
        if (dhReady) {
          try { window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin); } catch (e) {}
        } else {
          mirrorWaitFresh(12000, function (ok, err) {
            if (!ok && !DH_MIRROR) return;   /* 已兜底直连：结果由直连那次连接出 */
            if (ok) { if (!dhReady) syncMirror(mp, true); }
            else if (PREVIEW) previewUnavailable(err);
          });
        }
        return;
      }
      /* 父页切回这个页签时会重发这句（见 DhChannelsView 的 watch），顺手补一次 play() */
      resumeDhVideo();
      if (dhReady) {
        try { window.parent.postMessage({ type: 'dh-preview-ready' }, window.location.origin); } catch (e) {}
      } else if (!pc) {
        connectDh();
      } else if (!dhSpeaking && Date.now() - DH_LAST_TRY > 15000) {
        /* 连接还在但一直没画面（LiveTalking 重启后的僵尸连接）：「刷新预览」/ 切回本页
           都是用户主动要一次画面，这里必须真的重建——以前只在 pc 为空时才连，
           点了刷新等于没点，界面就一直停在「等待数字人画面」。 */
        wallLog('预览要求重连（连接还在但没有画面），重建这次会话');
        resetDh();
        connectDh();
      }
    }
    if (data.type === 'dh-preview-off') {
      PREVIEW_LIVE = SOLO;      /* solo 预览不给关：这块就是专门用来看人的 */

      syncDh();
      syncIdle(!!(last && last.url));
    }
  });

  /* ── 窗口被藏起来 / 重新露出来（2026-12 用户报障，两条要求）──────────────
     「隐藏窗口」只是外壳 hide()，窗口和页面都还在跑：<video> 继续出声（第一条），
     再点「显示窗口」时状态又被推一遍、从头 play() 一次，就成了两路声音叠在一起（第二条）。
     现在的规约：
       · 藏起来 → 所有会出声的视频暂停（数字人是实时流，不能暂停，只把声音按住）；
       · 露出来 → 「因为藏起来而暂停」的那几条从 0 秒重新播（用户要求「重新开始播放」）。
     外壳那边会主动发 video-wall-visibility（Electron 的 hide() 不一定立刻同步给
     document.visibilityState），页面自己也听 visibilitychange 兜底。 */
  var WALL_HIDDEN = false;
  /* 有没有收到过外壳的可见性通知：启动时那次「现在是隐藏吗」的查询是异步的，
     万一它在窗口已经露出来之后才回来（visible=false 是旧值），会把 WALL_HIDDEN 钉成 true，
     之后所有队列视频都等不到起播。收到过通知就以通知为准。 */
  var WALL_VIS_SEEN = false;
  var HIDDEN_PAUSED = [];

  /* 摘容器 / 重建图层之前先把里面的 <video> 真正停掉：pause 之后清掉 src 再 load()
     （只从 DOM 移除元素，Chromium 还会继续解码出声 —— 就是「重复声音」的来源）。 */
  function silenceVideosIn(root) {
    if (!root || !root.querySelectorAll) return;
    var list = root.querySelectorAll('video');
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      try { el.pause(); } catch (e) {}
      try { el.muted = true; } catch (e) {}
      try { el.removeAttribute('src'); el.load(); } catch (e) {}
      /* 挂过 WebAudio 增益图的元素（播放音量 > 1 加过）摘下节点，别让旧场景的 source 一直挂着 */
      if (el.__livestreamGain) {
        try { el.__livestreamGain.src.disconnect(); } catch (e) {}
        try { el.__livestreamGain.gain.disconnect(); } catch (e) {}
        el.__livestreamGain = null;
      }
    }
  }

  /* 这一页所有可能出声的 <video>：队列片、背景片、待机片、数字人、画布素材、抠像解码器 */
  function wallVideos() {
    var out = [video, bgVideoEl, idleVideo, dhVideo];
    var stage = document.getElementById('scn-stage');
    if (stage) {
      var list = stage.querySelectorAll('video');
      for (var i = 0; i < list.length; i++) out.push(list[i]);
    }
    for (var k = 0; k < SCENE_KEYS.length; k++) {
      if (SCENE_KEYS[k] && SCENE_KEYS[k].video) out.push(SCENE_KEYS[k].video);
    }
    return out;
  }

  function pauseAllForHide() {
    if (WALL_HIDDEN) return;
    WALL_HIDDEN = true;
    var list = wallVideos();
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (!el || el === dhVideo) continue;     /* 数字人在下面单独静音 */
      if (el.paused) continue;
      try { el.pause(); } catch (e) { continue; }
      HIDDEN_PAUSED.push(el);
    }
    /* 数字人是 WebRTC 实时流：暂停会冻帧、恢复还要重连，隐藏期间只把它静音 */
    if (dhVideo && !dhVideo.muted) dhVideo.muted = true;
  }

  function resumeAllAfterShow() {
    var wasHidden = WALL_HIDDEN;
    WALL_HIDDEN = false;
    var list = wasHidden ? HIDDEN_PAUSED : [];
    HIDDEN_PAUSED = [];
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      /* 藏着的这段时间里场景重排过 / 队列换了：这一条已经不是页面上的那个元素了，别再管它 */
      if (!el || !el.parentNode) continue;
      try { el.currentTime = 0; } catch (e) {}
      var p = el.play();
      if (p && p.catch) p.catch(function () {});
    }
    /* 藏着的这段时间里后端可能推了新的队列片 / 换过背景片 / 待机片：那时按规约没起播
       （见 apply / syncIdle / syncBgVideo 的 WALL_HIDDEN 判断），露出来补一次，都从头开始。 */
    if (bgVideoEl && bgVideoEl.getAttribute('src') && bgVideoEl.paused) {
      try { bgVideoEl.currentTime = 0; } catch (e) {}
      var bp = bgVideoEl.play();
      if (bp && bp.catch) bp.catch(function () {});
    }
    if (idleVideo && idleVideo.classList.contains('on') && idleVideo.paused) {
      try { idleVideo.currentTime = 0; } catch (e) {}
      var ip = idleVideo.play();
      if (ip && ip.catch) ip.catch(function () {});
    }
    if (video && video.paused && last.url && video.getAttribute('src')) {
      try { video.currentTime = 0; } catch (e) {}
      var vp = video.play();
      if (vp && vp.catch) vp.catch(function () {});
    }
    /* 窗口露出来 = 状态签名多半没变，apply() 的普通调用会直接跳过：这里强制重放一次
       最近状态，队列视频不会因为「藏着的时候起播，露出来还是不动」卡到 180 秒超时 */
    if (LAST_STATE && !PREVIEW) apply(LAST_STATE, true);
    /* 露出来补播的那几条（包括背景片 / 待机片）如果正好碰上覆盖层在放，
       还是要按下去；覆盖层已经收掉（busy=false）则把之前被压住的底层视频接回来。
       setBusy 这次可能因为 busy 没变直接 return，所以这里按最新的 busy 再校正一次（2026-12-25）。 */
    if (busy) pauseBaseVideos(true);
    else pauseBaseVideos(false);
    pauseBaseSlides(!!busy);
    /* 数字人声音交回 syncDh 自己的规则（素材视频在播时它要让位），别在这里硬放开 */
    syncDh();
    resumeDhVideo();
    /* 藏起来那段时间让出了实时会话（见 dhWantsSession）：露出来立刻重新抢回来 */
    if (!PREVIEW) syncDigital();
  }

  function onWallVisibility(visible) {
    WALL_VIS_SEEN = true;
    if (visible) resumeAllAfterShow();
    else pauseAllForHide();
  }

  /* 外壳权威地告诉我们「藏了 / 露了」（preload 的 videoWall.onVisibility） */
  try {
    if (window.electronAPI && window.electronAPI.videoWall && window.electronAPI.videoWall.onVisibility) {
      window.electronAPI.videoWall.onVisibility(onWallVisibility);
    }
  } catch (e) {}
  /* 外壳的可见性通知偶尔会丢（页面重载 / 启动时没挂上监听）：每 10 秒对一次账。
     以主进程的窗口状态为准：露着却记成隐藏 → 重放最近状态并起播；藏了却还记着露着 → 立即暂停。 */
  function reconcileWallVisibility() {
    if (PREVIEW) return;
    var api = window.electronAPI && window.electronAPI.videoWall;
    if (!api || !api.status) return;
    api.status().then(function (st) {
      if (!st || !st.open) return;
      var shown = st.visible !== false;
      if (shown && WALL_HIDDEN) {
        wallLog('窗口其实露着却在暂停：按可见状态重放最近一次画面');
        resumeAllAfterShow();
        return;
      }
      if (!shown && !WALL_HIDDEN) pauseAllForHide();
      else if (shown) queueVideoKick('reconcile');
    }).catch(function () {});
  }
  setInterval(reconcileWallVisibility, 10000);

  /* 页面比 hide 晚到（刷新过一次 / 窗口先藏起来再重载）：问一句当前可见性，别让视频在暗处自己放 */
  try {
    var wallApiNow = window.electronAPI && window.electronAPI.videoWall;
    if (wallApiNow && wallApiNow.status) {
      wallApiNow.status().then(function (st) {
        if (!WALL_VIS_SEEN && st && st.open && st.visible === false) pauseAllForHide();
      }).catch(function () {});
    }
  } catch (e) {}

  /* 2026-12 用户：「进入页面都要等几秒才能显示……显示后点击别的界面回来还是存在，一直显示」——
     主界面的「直播间」「系统设置」两页现在是常驻的（App.vue 的 PINNED_TABS），切页只是把这块
     iframe 设成 display:none，DOM 和 WebRTC 会话都还在，所以切回来不用重新握手。但被藏过一次
     之后 Chromium 可能把这块的解码按住（也顺带限流定时器），回到可见时补一次 play()：
     只在不处于播放状态时才动，正常播放的窗口不受影响。 */
  /* 浏览器版（没有外壳、直播窗口是 window.open 的弹窗）：被别的窗口完全挡住时 Chromium 会把页面
     标成 hidden 并暂停绘制，直播伴侣窗口捕获到的是旧帧——用户看到的就是「所有素材都延迟」。
     把可见性报给主界面，由主界面提示把直播窗口露出来；Electron 里 window.opener 为空，不发。
     这里**不**因为 hidden 暂停播放：那只是遮挡，声音还得继续出（见下面注释）。 */
  var WALL_LAST_VISIBLE = null;
  function tellWallVisibility() {
    try {
      var hidden = document.visibilityState === 'hidden';
      if (hidden === WALL_LAST_VISIBLE) return;
      WALL_LAST_VISIBLE = hidden;
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage({ type: 'wall-visibility', hidden: hidden }, window.location.origin);
      }
    } catch (e) {}
  }
  document.addEventListener('visibilitychange', function () {
    tellWallVisibility();
    /* 这里只补「露出来」。藏起来的暂停一律听外壳的 video-wall-visibility：
       Chromium 也会把「被别的窗口盖住」报成 hidden，照它暂停会让直播中途音频莫名断掉。 */
    if (document.visibilityState === 'hidden') return;
    /* 被挡住期间轮询 / WS 可能被浏览器按住：一露出来立刻补一拍，别等下一次 3 秒心跳 */
    pollPulse();
    resumeAllAfterShow();
    resumeDhVideo();
    syncDh();
    if (DH_MIRROR) { mirrorWatchTick(); syncDigital(); }
  });
  tellWallVisibility();

  dhVideo.addEventListener('loadedmetadata', function () { applyView(); postDhNatural(); });
  /* 分辨率中途变了（服务商换档 / 重连）也要回报，不然画布上的框会一直是旧比例 */
  dhVideo.addEventListener('resize', postDhNatural);
  window.addEventListener('resize', postDhNatural);
  video.addEventListener('loadedmetadata', positionHandles);
  if (idleVideo) idleVideo.addEventListener('loadedmetadata', positionHandles);
  window.addEventListener('resize', positionHandles);
})();
