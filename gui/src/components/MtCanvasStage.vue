<script setup>
/* 画布本体（抖音直播伴侣中间那块「画布」的替身）
 *   - 尺寸按场景比例（16:9 / 9:16 / 4:3 / 1:1）自适应，宽高比写死在下层容器上；
 *   - 每个图层按百分比定位（left/top/width/height），拖动 / 右下角缩放直接改图层对象的 x/y/w/h；
 *   - 摄像头 / 画面捕捉（全屏 / 窗口）是真画面：getUserMedia / getDisplayMedia 拿到流挂到 <video> 上，
 *     图层里只存占位 + 要抓哪一路（captureMode / captureId / captureDisplay）
 *     （流本身没法写进配置，刷新页面重新申请一次是唯一诚实的做法）；
 *   - 光标/选中框/删除按钮只在本机编排时出现，将来若渲染到绿幕窗口不会带上这些装饰。
 * 组件不碰 store：场景对象从 CanvasView 传进来，改动自己就落在 reactive 对象上，
 * 由 CanvasView 负责写回 cfg 并显示保存状态。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch, nextTick } from 'vue';
import {
  LAYER_LABEL,
  LIVE_TYPES,
  RATIOS,
  avatarSrcOf,
  dhChannelsOf,
  cameraConstraintsOf,
  captureKeyOf,
  PHONE_STREAM_PATH,
  filterCssOf,
  fitLayerToAspect,
  keyBgUrl,
  maskStyleOf,
  mediaUrl,
  normalizeRotation,
  ratioOf,
  slideItemsOf,
  slideList,
  slideTransOf,
  slideUrlAt,
  transClassOf,
} from '../lib/canvas.js';
import { useCanvasSlides } from '../lib/canvas-slides.js';
import { fontCss } from '../lib/fonts.js';
/* 2026-12 用户：「摄像头设置上面圈起来的功能去掉」——运镜 / 氛围（lib/cameraFx.js）整套删掉，
 * 画面上只剩 mediaStyle / liveStyle 那套（滤镜 / 画质 / 旋转 / 翻转 / 变焦）。 */
import { avatarView } from '../lib/stageModel.js';
/* 画面捕捉（全屏 / 窗口）：开流前要先告诉主进程抓哪一路，统一走 lib/screenCapture.js */
import { openCaptureStream } from '../lib/screenCapture.js';
/* 绿幕抠像的像素实现（和视频设置弹窗共用一份，别再各写一套色距公式） */
import { drawKeyFrame, drawKeyImage } from '../lib/keying.js';

const props = defineProps({
  scene: { type: Object, required: true },
  selectedId: { type: String, default: '' },
  /* 2026-12 用户：「其实画布就是直播间」——画布的宽高比不再自己定，直接用绿幕窗口的真实尺寸
     （video_sync.window_width / window_height），画布与上播画面永远是同一个比例。 */
  frame: { type: Object, default: null },
  /* 背景（透明 / 纯色 / 图片 / 视频）也归画布：真配置仍是 video_sync.background_*，
     这里只负责把同样的内容铺在画布最底层，让人在上播前就看见。 */
  bg: { type: Object, default: null },
  /* 显示比例（2026-12 用户：「增加一个显示比率的下拉框，比如自适应 25% 50% 100% 125% 150% 200%，
     放到后增加左右和上下的滚动条」）：'fit' = 自适应（缩到整块能看全），
     其它是比例倍数——1 = 绿幕窗口的真实像素 1:1，放大后由外面那层滚动容器出滚动条。 */
  zoom: { type: [String, Number], default: 'fit' },
  /* 视频素材的播放状态（id → true/false）：素材行上的 ▶/■ 改它，这里负责真的 play() / pause()。
     2026-12 用户截图：视频素材要有播放和停止按钮（画布上默认不自动播，只停第一帧）。 */
  playing: { type: Object, default: () => ({}) },
  /* 是否在开播（state.light.broadcasting）：视频素材「开启导播后，同步直播画面时视频重新播放」
     这一项（直播伴侣视频设置弹窗里的第三项）在开播那一刻把视频从头重放一遍。 */
  liveOn: { type: Boolean, default: false },
  /* 预览的「态」：edit=编排（数字人常显，方便摆位）。它不是渲染模式——
     显隐规则统一由 lib/stageModel.js 决定（2026-12-03「出现时机」下线后，rehearse / live
     两态已没有区别，只有 forceVisible 这一处还看它）。 */
  mode: { type: String, default: 'edit' },
  /* 直播中（2026-12 用户：「如果正在播放中，直播间元素不能修改……所有直播间所有操作都不能操作」）：
     画布上不选中、不拖动、不缩放、不出 ⋯ / × / 手柄 / 参考线，点空白也不清选中。 */
  locked: { type: Boolean, default: false },
  /* 手机摄像头连上了没（父组件每 2 秒问一次 /api/phone/state，只在画布上有手机素材时）：
     没连上时那一层写一句「手机摄像头还没连上」，别留一块透明的空框让人以为素材没加上。 */
  phoneOnline: { type: Boolean, default: false },
});
/* menu：画布上选中素材的 ⋯（或右键）要唤起同一张素材操作菜单，交给 App.vue 根下挂的 MtLayerMenu */
const emit = defineEmits(['select', 'change', 'add', 'remove', 'live-error', 'menu', 'media-ended', 'play']);

const boardEl = ref(null);
/* 画布外面那一层（.mt-stage-wrap）：画布的像素尺寸按它实测的可用宽高算，见 measure() */
const wrapEl = ref(null);
/* 滚动容器（.mt-stage-scroll）：放大到超过可视区时左右 / 上下各出一条滚动条 */
const scrollEl = ref(null);
const txEl = ref(null); // 选中视频时的播放控制条（有它就要从可用高度里扣掉）
const footEl = ref(null); // 画布下面那行「场景 · 比例 / N 个素材」
const box = ref({ w: 0, h: 0 });
const unit = ref(8); // 画布宽度 / 1000，文字字号按它缩放，换窗口大小文字不会跑偏
let ro = null;
const WRAP_GAP = 8; // .mt-stage-wrap 的 gap

/* 画布尺寸 = 盒子实测的可用宽高里塞一个同比例的最大矩形（contain）。
 * 2026-12 用户：「场景画布直接自适应，不要加滚动条」——不再用 62vh 这种 CSS 常量
 * （窗口一矮就撑出滚动条），尺寸全交给 ResizeObserver 现算；--u 也顺手从这里出。 */
function measure() {
  const wrap = wrapEl.value;
  if (!wrap) return;
  /* 量的是滚动容器的可视区（不是整层 wrap：wrap 里还有播放控制条和底部那行） */
  const view = scrollEl.value || wrap;
  const w = view.clientWidth || wrap.clientWidth || 0;
  let h = view.clientHeight || 0;
  if (!w || !h) return;
  if (!scrollEl.value) {
    if (footEl.value) h -= (footEl.value.offsetHeight || 0) + WRAP_GAP;
    if (txEl.value) h -= (txEl.value.offsetHeight || 0) + WRAP_GAP;
  }
  if (h < 80) h = 80;
  const r = ratio();
  const fitW = Math.max(1, Math.min(w, h * (r.w / r.h)));
  const fitH = (fitW * r.h) / r.w;
  const scale = Number(props.zoom);
  if (scale > 0) {
    /* 百分比按「绿幕窗口真实像素」算（100% = 1:1），拿不到真实尺寸就用自适应大小做基准 */
    const fw = Number(props.frame && props.frame.width) || 0;
    const fh = Number(props.frame && props.frame.height) || 0;
    const baseW = fw > 0 ? fw : fitW;
    const baseH = fw > 0 && fh > 0 ? fh : fitH;
    box.value = {
      w: Math.max(1, Math.round(baseW * scale)),
      h: Math.max(1, Math.round(baseH * scale)),
    };
    unit.value = box.value.w / 1000;
  } else {
    /* 自适应（fit）**不写行内像素**：尺寸完全交给 canvas.css 的
       width: min(100cqw, 100cqh * var(--ar)) + aspect-ratio —— 纯 CSS 跟着容器走，
       窗口一缩画布就跟着缩、永远保持比例。以前这里写死 px，缩小窗口时行内 px
       盖掉 CSS、又没有重算，画布就会保持旧尺寸被裁掉；万一某帧没量到还会被 flex
       的 align-items: stretch 拉成非比例的高度（用户 2026-12：「缩小后预览区变形」）。 */
    box.value = { w: 0, h: 0 };
    unit.value = fitW / 1000;
  }
}
/* 首帧布局不见得已经定好（切页签、窗口刚从最小化恢复时盒子还可能是 0），
 * 量到 0 就接着等下一帧再量，最多等 8 帧；再量不到也没关系 —— styles.css 里
 * .mt-canvas-board 的 min(100cqw, 100cqh * var(--ar)) 会兜住比例。 */
function measureSoon(tries = 8) {
  measure();
  if (box.value.w > 0 || tries <= 0) return;
  requestAnimationFrame(() => measureSoon(tries - 1));
}
function attachRo() {
  const el = wrapEl.value;
  if (!el || ro || typeof ResizeObserver === 'undefined') return;
  ro = new ResizeObserver(measure);
  ro.observe(el);
  window.addEventListener('resize', measure);
  measureSoon();
}
/* 比例变了（切画面比率、改绿幕窗口尺寸）要重算一次：ResizeObserver 只管盒子大小 */
watch(
  () => [props.frame && props.frame.width, props.frame && props.frame.height, props.scene && props.scene.ratio],
  () => nextTick(measure)
);
/* 换显示比例要重新算画布像素尺寸（自适应 ↔ 百分比） */
watch(
  () => props.zoom,
  () => nextTick(measure)
);
onBeforeUnmount(() => {
  clearTimeout(refitTimer);
  imgEls.clear();
  if (ro) ro.disconnect();
  ro = null;
  window.removeEventListener('resize', measure);
  if (typeof window !== 'undefined') window.removeEventListener('message', onDhNatural);
  releaseAll();
  Array.from(keyLoops.keys()).forEach(stopKeyLoop);
  phoneTimers.forEach((t) => clearTimeout(t));
  phoneTimers.clear();
  stopSlideTimer();
});

/* 画布比例：优先用绿幕窗口的真实尺寸（frame），拿不到才退回场景里记的比例 */
function ratio() {
  const f = props.frame;
  const w = f ? Number(f.width) || 0 : 0;
  const h = f ? Number(f.height) || 0 : 0;
  if (w > 0 && h > 0) {
    const hit = RATIOS.find((r) => Math.abs(r.w / r.h - w / h) < 0.02);
    const label = (hit ? hit.label : '自定义比例') + ' · ' + Math.round(w) + '×' + Math.round(h);
    return { w: w, h: h, key: hit ? hit.key : 'custom', label: label };
  }
  return ratioOf(props.scene && props.scene.ratio);
}

/* ───────────── 画面比率变了：让选中框贴住素材的边 ───────────── */
/* 2026-12 用户（竖屏画布截图）：「直播间画面调整，比如从横屏调整为竖屏，但素材编辑的焦点及虚线
 * 应该紧靠素材边缘线」——图层盒子是百分比，画布比率一换，盒子在像素上就不再是素材的形状，
 * 图片 / 视频 contain 缩在里面，选中框、⋯/×、缩放手柄和参考线就飘在素材外面那圈空框上。
 * 处理：比率变化时按素材真实比例重算盒子高度（宽度与垂直中心不动），改完自动存配置。
 * 只在这一时机动；用户自己拖手柄改大小永远不被回改。 */
const imgEls = new Map();  // layerId -> <img>（取素材真实宽高用；视频那条用 mediaEls）
let refitArmed = false;    // 刚换过比率：等素材 load 完还要补一次
let refitTimer = 0;
function setImgEl(id, el) {
  if (!el) {
    imgEls.delete(id);
    return;
  }
  imgEls.set(id, el);
}
/* 数字人素材的真实画面比例：它的画面在 /wall?preview=1&only=dh 的 iframe 里，画布这边没有
 * <img>/<video> 可量，只能由那个预览页 postMessage 回报（wall.js 的 postDhNatural）。
 * 拿到之后走图片 / 视频同一套 refitLayer，把盒子改成视频的形状——选中框的边、虚线、
 * 四角手柄才贴着视频边，而不是贴着一个空框
 * （2026-12 用户：「四角焦点和边框要在数字人视频边上」）。 */
const dhNatural = reactive({ w: 0, h: 0 });
function dhNaturalAspect() {
  const w = Number(dhNatural.w) || 0;
  const h = Number(dhNatural.h) || 0;
  if (!(w > 0 && h > 0)) return 0;
  return w / h;
}
function mediaAspect(layer) {
  const rot = normalizeRotation(layer && layer.rotation);
  if (layer && layer.type === 'avatar') {
    const a = dhNaturalAspect();
    if (!a) return 0;
    /* 转了 90° / 270° 的数字人视觉宽高也换过来了，口径和下面的图片 / 视频一致 */
    return rot === 90 || rot === 270 ? 1 / a : a;
  }
  const el = layer.type === 'image' ? imgEls.get(layer.id) : mediaEls.get(layer.id);
  if (!el) return 0;
  const w = Number(el.naturalWidth || el.videoWidth) || 0;
  const h = Number(el.naturalHeight || el.videoHeight) || 0;
  if (!(w > 0 && h > 0)) return 0;
  /* 转了 90° / 270° 的素材，视觉宽高已经换过来了：这里必须按「转过之后」的比例返回，
     否则下面重算盒子宽高时会把刚转好的框又掰回去 */
  return rot === 90 || rot === 270 ? h / w : w / h;
}
function refitLayer(layer) {
  const a = mediaAspect(layer);
  if (!a) return false;
  const r = ratio();
  const next = fitLayerToAspect(layer, r.w, r.h, a);
  if (!next) return false;
  layer.w = next.w;
  layer.h = next.h;
  layer.y = next.y;
  return true;
}
function refitAll() {
  let touched = 0;
  shownLayers.value.forEach((l) => {
    /* 数字人也算：它的真实比例来自预览页的 dh-natural 消息（见 mediaAspect） */
    if (l.type !== 'image' && l.type !== 'video' && l.type !== 'avatar') return;
    if (refitLayer(l)) touched += 1;
  });
  if (touched) {
    refitArmed = false;
    emit('change');
  }
  return touched;
}
function onMediaReady(layer) {
  /* 素材加载完才拿得到真实宽高。
     - 刚换过画面比率（refitArmed）：一定要补一次；
     - 没换过比率：也补一次，专门修「以前在别的比率下摆好的场景」——
       那种盒子比素材大一圈，选中框就飘在画面外面（用户报的就是这个）。
       但「铺满方式 = cover」的图层本来就要裁切，盒子比例和素材不一致是正常的，跳过。 */
  if (!refitArmed && layer.fit === 'cover') {
    if (layer.type === 'image' && layer.keyEnabled) nextTick(() => drawImageKey(layer.id));
    return;
  }
  if (refitLayer(layer)) {
    refitArmed = false;
    emit('change');
  }
  /* 图片素材的抠像画面要等图加载完才能画（画布预览 / 图片设置弹窗共用 drawKeyImage） */
  if (layer.type === 'image' && layer.keyEnabled) nextTick(() => drawImageKey(layer.id));
}
/* ── 数字人素材：画面像素在 /wall?preview=1&only=dh 的 iframe 里，这里只管「框 = 视频的形状」── */
/* iframe 挂上（或重载）时问一次真实分辨率：那一帧的 loadedmetadata 可能早于这边的监听 */
function requestDhNatural() {
  const root = boardEl.value;
  if (!root || !root.querySelectorAll) return;
  Array.from(root.querySelectorAll('iframe.mt-layer-avatar, iframe.mt-layer-avatar-cell')).forEach((f) => {
    try {
      f.contentWindow.postMessage({ type: 'dh-request-natural' }, window.location.origin);
    } catch (err) { /* 还没加载好，loadedmetadata 那次还会补 */ }
  });
}
function refitAvatars() {
  let touched = 0;
  shownLayers.value.forEach((l) => {
    /* 铺满方式 = cover 的图层本来就要裁切，盒子比例和视频不一致是正常的，不回改 */
    if (l.type !== 'avatar' || l.fit === 'cover') return;
    if (refitLayer(l)) touched += 1;
  });
  if (touched) emit('change');
  return touched;
}
/* 数字人素材那个框在「连上之前」是空的：LiveTalking 一条 WebRTC 连接就是一个会话，
 * 建会话要预热模型（2~3 秒，见后端 VideoSync.digital_warm 的注释）。以前这段时间画布上
 * 就是一块透明空框，主播以为素材没加上 / 坏了。现在框里先写一句「数字人连接中…」，
 * 预览页一连上（ontrack → dh-preview-ready）就撤掉；连不上就把原因写进去。
 * 注意：这里只影响「画布上这一层的预览」，直播窗口那边有预热（后端 digitalWarm），
 * 素材一摆上去就是现成画面。 */
const dhFrameReady = ref(false);
const dhFrameError = ref('');

function onDhNatural(ev) {
  if (!ev || ev.origin !== window.location.origin) return;
  const d = ev.data || {};
  if (d.type === 'dh-preview-ready') {
    dhFrameReady.value = true;
    dhFrameError.value = '';
    return;
  }
  if (d.type === 'dh-preview-error') {
    /* 空字符串是「连上了、把上一次的红字清掉」（见 wall.js 的 ontrack） */
    dhFrameReady.value = !d.error;
    dhFrameError.value = String(d.error || '');
    return;
  }
  if (d.type !== 'dh-natural') return;
  const w = Number(d.w) || 0;
  const h = Number(d.h) || 0;
  if (w < 16 || h < 16 || w > 8192 || h > 8192) return;
  /* 分辨率没变就不动：同一个分辨率下用户自己拖过的框永远不被回改 */
  if (w === dhNatural.w && h === dhNatural.h) return;
  dhNatural.w = w;
  dhNatural.h = h;
  refitAvatars();
}
function onAvatarReady(layer) {
  /* 换了一层 / 重挂了一次 iframe：新会话又要建（2~3 秒），占位先挂回去 */
  dhFrameReady.value = false;
  dhFrameError.value = '';
  /* iframe 的 load 比数字人视频首帧早，先问一次；这时候比例还不知道就等 dh-natural 回来再重算 */
  requestDhNatural();
  if (!layer || layer.type !== 'avatar' || layer.fit === 'cover') return;
  if (refitLayer(layer)) emit('change');
}
/* 只在「宽高比」真的变了时动手（窗口尺寸变了但比例没变，不该回改用户摆好的图） */
let lastFrameRatio = 0;
watch(
  () => [Number(props.frame && props.frame.width) || 0, Number(props.frame && props.frame.height) || 0],
  async ([w, h]) => {
    const next = w > 0 && h > 0 ? w / h : 0;
    const prev = lastFrameRatio;
    lastFrameRatio = next;
    if (!next || !prev || Math.abs(next - prev) < 0.02) return;
    refitArmed = true;
    clearTimeout(refitTimer);
    refitTimer = setTimeout(() => { refitArmed = false; }, 8000);
    await nextTick();
    refitAll();
  },
  /* immediate 只为把「打开页面时的当前比例」记成基线：
     不加 immediate 的话第一次 frame 变化会被当成「没有上一次比例」，整次跳过（踩过）。 */
  { immediate: true }
);

/* 背景铺法：跟「画面显示」一个口径 */
function bgFitStyle() {
  const fit = (props.bg && props.bg.fit) || 'contain';
  return { objectFit: fit === 'cover' || fit === 'fill' ? fit : 'contain' };
}
const layers = () => (props.scene && props.scene.layers) || [];
/* 隐藏的素材不上画布（2026-12 用户：「其它有隐藏、锁定」） */
const shownLayers = computed(() => layers().filter((l) => !l.hidden));
/* 数字人这一层的显隐（2026-12-03「出现时机」下线后只剩 hidden 与画面就绪两条路），
 * 判定本身在 stage-model.js，和挂件同一份；这里把编排态标成 forceVisible，方便摆位。 */
const avatarRt = computed(() => ({
  forceVisible: props.mode === 'edit',
  avatarReady: true,
  busy: false,
}));
function layerShown(l) {
  if (!l) return false;
  if (l.type !== 'avatar') return !l.hidden;
  return avatarView(l, avatarRt.value).visible;
}

function boardStyle() {
  const r = ratio();
  const s = box.value;
  const style = {
    /* --ar：画面比率（宽 / 高），styles.css 里 .mt-canvas-board 用它算
       width: min(100cqw, 100cqh * var(--ar))，纯 CSS 自适应，JS 没量到也不会失真 */
    '--ar': String(r.w / r.h),
    aspectRatio: r.w + ' / ' + r.h,
    '--u': unit.value + 'px',
  };
  /* 只有「显示比例」选了百分比（box.w > 0）才写死像素；自适应模式一律不写宽高，
     交给 canvas.css 的 min(100cqw, 100cqh * var(--ar)) + aspect-ratio，
     窗口怎么缩都不会失真、也不会停在旧尺寸上。 */
  if (s.w > 0 && s.h > 0) {
    style.width = s.w + 'px';
    style.height = s.h + 'px';
  }
  return style;
}

function layerStyle(l) {
  return {
    left: l.x + '%',
    top: l.y + '%',
    width: l.w + '%',
    height: l.h + '%',
    opacity: l.opacity,
    zIndex: l.z,
  };
}

/* 文字图层：字体 / 字号 / 颜色 / 边框（描边）。描边用 -webkit-text-stroke + paint-order，
 * 让描边画在字下面、不啃字面；粗细和字号一样按 --u（画布宽/1000）缩放，窗口放大不跑偏。 */
function textStyle(l) {
  const width = Math.max(0, Number(l.strokeWidth) || 0);
  const style = {
    color: l.color || '#fff',
    fontSize: 'calc(var(--u) * ' + (l.fontSize || 28) + ')',
    fontFamily: fontCss(l.fontFamily),
  };
  if (width > 0 && l.strokeColor) {
    style.WebkitTextStrokeWidth = 'calc(var(--u) * ' + width + ')';
    style.WebkitTextStrokeColor = l.strokeColor;
    style.paintOrder = 'stroke fill';
  }
  return style;
}

function label(l) {
  return LAYER_LABEL[l.type] || l.type;
}

/* 视频图层的音量（0~100 存配置，<video>.volume 要 0~1） */
function volOf(l) {
  const n = Number(l && l.volume);
  if (!Number.isFinite(n)) return 1;
  return Math.max(0, Math.min(1, n / 100));
}

/* ───────────── 旋转 / 镜像（2026-12 用户：「这个工具栏增加旋转，镜像功能」） ───────────── */
/* 只转画面是不够的：转 90° 之后视觉宽高就换了，画面会溢出框、或者缩在框中间露出空边。
 * 做法是先把画面元素摆成「盒子的高 × 盒子的宽」，再原地转 90°——转完正好铺满盒子，
 * 而盒子本身已经被 turnLayerBox 按像素换过宽高，选中框、⋯/×、缩放手柄继续贴着素材边。
 * 摄像头自带「左右镜像」（设置弹窗里的 mirror 开关），和图层镜像叠加（两次翻转 = 不翻转）。 */
function rotationOf(l) {
  return normalizeRotation(l && l.rotation);
}
function mediaTransform(l) {
  const rot = rotationOf(l);
  const flipX = (l && l.flipX ? -1 : 1) * (l && l.type === 'camera' && l.mirror ? -1 : 1);
  const flipY = l && l.flipY ? -1 : 1;
  const parts = [];
  if (rot) parts.push('rotate(' + rot + 'deg)');
  if (flipX !== 1 || flipY !== 1) parts.push('scale(' + flipX + ',' + flipY + ')');
  return parts.join(' ');
}
function mediaStyle(l) {
  const style = { objectFit: l && l.fit === 'cover' ? 'cover' : 'contain' };
  const rot = rotationOf(l);
  if (rot === 90 || rot === 270) {
    const f = props.frame || {};
    const W = Number(f.width) || 720;
    const H = Number(f.height) || 1280;
    const boxW = (Math.max(1, Number(l.w) || 100) / 100) * W;
    const boxH = (Math.max(1, Number(l.h) || 100) / 100) * H;
    /* 百分比是相对图层框自己算的：宽 = 框高的像素、高 = 框宽的像素 */
    const rw = Math.max(1, Math.min(1000, (boxH / boxW) * 100));
    const rh = Math.max(1, Math.min(1000, (boxW / boxH) * 100));
    style.position = 'absolute';
    style.left = ((100 - rw) / 2).toFixed(3) + '%';
    style.top = ((100 - rh) / 2).toFixed(3) + '%';
    style.width = rw.toFixed(3) + '%';
    style.height = rh.toFixed(3) + '%';
    style.maxWidth = 'none';
    style.maxHeight = 'none';
  }
  const tr = mediaTransform(l);
  if (tr) style.transform = tr;
  return style;
}

/* 蒙版的参考框（画布上的像素宽高）：圆形要按「短边」取直径，必须知道这个框的真实比例。
 * 比例用 ratio()（绿幕窗口真实尺寸，拿不到就按场景比例）——和画布自身同比例，缩放不影响结果。
 * 旋转 90°/270° 时视觉宽高已经换过来（mediaStyle 把宽高百分比对调了），这里同样对调，
 * 否则转过的素材上那道圆会被压成椭圆。 */
function layerBoxPx(l) {
  const r = ratio();
  const cw = Math.max(1, Number(r && r.w) || 16);
  const ch = Math.max(1, Number(r && r.h) || 9);
  let w = (Math.max(1, Number(l.w) || 10) / 100) * cw;
  let h = (Math.max(1, Number(l.h) || 10) / 100) * ch;
  const rot = rotationOf(l);
  if (rot === 90 || rot === 270) {
    const t = w;
    w = h;
    h = t;
  }
  return { w: w, h: h };
}

/* 蒙版的两条 CSS：形状走 clip-path，柔边（羽化 > 0）走 --mt-mask 那条变量
 * （canvas.css 的 .mt-layer > * 把它接到 -webkit-mask-image 上，见那里的注释）。 */
function maskStyleInto(style, l) {
  const fx = maskStyleOf(l, layerBoxPx(l));
  if (fx.clip) style.clipPath = fx.clip;
  if (fx.mask) style['--mt-mask'] = fx.mask;
  return style;
}

/* 素材菜单里的「滤镜效果 / 蒙版」：所有素材类型都认（2026-12 用户：「所有素材选项点击...
 * 都上上图的选项，仅仅是设置弹窗不同」）——图片 / 视频 / 幻灯片 / 文字 / 音频 / 数字人都叠在这一层，
 * 摄像头 / 投屏另走 liveStyle（那边画质 / 美颜 / 滤镜是一套，混在一起会重复叠加，见下）。
 * 滤镜是 CSS filter，蒙版是 CSS clip-path（圆 / 椭圆还能加羽化），对任何元素都成立。 */
function mediaFxStyle(l) {
  const style = mediaStyle(l);
  const filter = filterCssOf(l);
  if (filter) style.filter = filter;
  return maskStyleInto(style, l);
}

/* 摄像头 / 投屏的画面效果（画质 / 美颜 / 滤镜 / 数字变焦）——「摄像头设置」弹窗里调的那套，
 * 预览和这里的画布必须一模一样，所以两边都只走 filterCssOf 这一个出口。
 * 变焦是画面缩放（框不动），超出框的部分按 .mt-layer 的 overflow:hidden 裁掉。 */
function liveStyle(l) {
  const style = mediaStyle(l);
  const k = Math.max(1, Math.min(3, (Number(l && l.lensScale) || 100) / 100));
  if (k !== 1) style.transform = [style.transform, 'scale(' + k + ')'].filter(Boolean).join(' ');
  const filter = filterCssOf(l);
  if (filter) style.filter = filter;
  return style;
}

/* 素材菜单里的「蒙版」对摄像头 / 投屏也要生效（2026-12 用户：「摄像头素材的菜单和视频素材一样」）：
 * 画面元素上的 transform 已经被旋转 / 翻转 / 变焦占了，所以蒙版裁在 .mt-live-fx 这层包裹盒上
 * —— 裁的是整个画面区域，和图片 / 视频裁在自己的像素元素上是一个视觉效果。 */
function liveMaskStyle(l) {
  const style = maskStyleInto({}, l);
  return Object.keys(style).length ? style : null;
}

/* 抠像之后的替换背景图（用户：「上传素材」）：
 * 就是一块 <img>，垫在抠像 canvas 下面——canvas 里人被抠出来的地方是透明的，透过去正好看见它。
 * 只有真开了抠像才铺（没抠像时前景是整幅不透明的实时画面，铺了也看不见）。 */
function keyBgStyle(l) {
  return { objectFit: l.keyBgFit === 'contain' ? 'contain' : 'cover' };
}
function showKeyBg(l) {
  return !!l.keyEnabled && !!keyBgUrl(l);
}

function liveBgStyle(l) {
  const px = Math.max(0, Math.min(60, Number(l && l.bgBlur) || 0));
  return {
    filter: 'blur(' + px + 'px) brightness(0.82)',
    transform: 'scale(1.08)',
    /* 背景虚化那张是同一路流，别让它再吃一次前景的美颜 / 滤镜 */
  };
}

/* ───────────── 手机摄像头：服务端转发的 MJPEG ─────────────
 * 这一层没有 src 落盘（画面在手机那头），取流地址固定是主服务上那一条；两处（预览 / 绿幕窗口）
 * 各自挂一个 <img> 拉它，谁也不抢手机。后端没起来、或连接服务被停了时 <img> 会报 error，
 * 隔 3 秒换一个查询串重试一次——不然删了又加、重建过连接服务之后就一直停在碎图上。 */
const phoneRetry = reactive({});   // layerId -> 重试次数（拼进 URL 的查询串）
const phoneTimers = new Map();     // layerId -> 重试定时器

function phoneSrc(l) {
  return PHONE_STREAM_PATH + '?r=' + (phoneRetry[l.id] || 0);
}

function onPhoneError(l) {
  if (!l || !l.id || phoneTimers.has(l.id)) return;
  phoneTimers.set(l.id, window.setTimeout(() => {
    phoneTimers.delete(l.id);
    phoneRetry[l.id] = (phoneRetry[l.id] || 0) + 1;
  }, 3000));
}

/* ───────────── 摄像头 / 投屏：真流 ───────────── */
const streams = new Map(); // layerId -> MediaStream
const videoEls = new Map(); // layerId -> HTMLVideoElement
const streamDev = new Map(); // layerId -> 开流时用的摄像头设备 id（换设备要重开）

/* 背景虚化那张 <video> 是同一路流的第二个消费者（画面一样、只多一层 CSS 模糊），
 * 所以单独记一份 ref，开流 / 释放时和前景一起挂 / 一起摘。 */
const bgVideoEls = new Map(); // layerId -> HTMLVideoElement（背景虚化那份）

function bindStream(id, el) {
  const stream = streams.get(id);
  if (!stream || !el) return;
  if (el.srcObject !== stream) el.srcObject = stream;
  const p = el.play();
  if (p && typeof p.catch === 'function') p.catch(() => {});
}

function setVideoEl(id, el) {
  if (!el) {
    videoEls.delete(id);
    return;
  }
  videoEls.set(id, el);
  bindStream(id, el);
}

function setBgVideoEl(id, el) {
  if (!el) {
    bgVideoEls.delete(id);
    return;
  }
  bgVideoEls.set(id, el);
  bindStream(id, el);
}

/* 正在申请中的图层：getUserMedia 是异步的，同一层被 watch 触发两次就会同时申请两路流，
   后到的覆盖前一个 key，前一路没人收（摄像头灯不灭）。 */
const pendingStreams = new Set();

async function ensureStream(layer) {
  if (!LIVE_TYPES.includes(layer.type) || streams.has(layer.id)) return;
  if (pendingStreams.has(layer.id)) return;
  const md = typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
  if (!md || typeof md.getUserMedia !== 'function') {
    emit('live-error', '当前环境不支持摄像头 / 投屏（需要桌面客户端，浏览器里要 https 或本机地址）');
    return;
  }
  pendingStreams.add(layer.id);
  const sig = captureSig(layer);
  try {
    /* 摄像头可以指定设备（设置弹窗里挑的：「摄像头 2」之类）和分辨率 / 帧率；
       设备已经拔掉 / 改过名字时退回系统默认，别让整层被撤掉。
       注意这些是 ideal 约束：设备不支持就自己协商到最接近的一档，不会打不开。 */
    const video = layer.type === 'camera' ? cameraConstraintsOf(layer) : true;
    const stream = layer.type === 'camera'
      ? await md.getUserMedia({ video, audio: false })
      /* 画面捕捉（2026-12）：先 capture-pick 指定显示器 / 窗口，主进程的
         setDisplayMediaRequestHandler 才会给出那一路；老「投屏」图层没有 captureMode，走系统选择器 */
      : await openCaptureStream(layer);
    /* 用户在同一次申请里把窗口关掉时，流可能已经结束了 */
    const track = stream.getVideoTracks()[0];
    if (track) {
      track.addEventListener('ended', () => {
        emit('live-error', liveLabel(layer) + '已断开');
        release(layer.id, false);
      });
    }
    /* await 期间图层可能已经被删掉、换了设备或别人已经挂上了流：那时这一路就是野流，
       必须当场停掉——否则 streams 里多一条没人 release 的记录，设备一直占用，
       删掉的图层下次重建还会「复活」成黑框。 */
    const now = layers().find((l) => l.id === layer.id);
    if (!now || !LIVE_TYPES.includes(now.type) || captureSig(now) !== sig || streams.has(layer.id)) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    streams.set(layer.id, stream);
    streamDev.set(layer.id, sig);
    await nextTick();
    bindStream(layer.id, videoEls.get(layer.id));
    bindStream(layer.id, bgVideoEls.get(layer.id));
  } catch (err) {
    const why = err && (err.name === 'NotAllowedError' ? '被拒绝或没有授权' : err.message || String(err));
    emit('live-error', liveLabel(layer) + '打不开：' + why);
    /* 打不开就把这一层撤掉，别在画布上留一个永远黑着的框 */
    emit('remove', layer.id);
  } finally {
    pendingStreams.delete(layer.id);
  }
}

function release(id, emitChange = true) {
  const stream = streams.get(id);
  if (stream) {
    stream.getTracks().forEach((t) => t.stop());
    streams.delete(id);
  }
  streamDev.delete(id);
  const el = videoEls.get(id);
  if (el) el.srcObject = null;
  const bgEl = bgVideoEls.get(id);
  if (bgEl) bgEl.srcObject = null;
  if (emitChange) emit('change');
}

function releaseAll() {
  Array.from(streams.keys()).forEach((id) => release(id, false));
}

/* 画面捕捉图层的人话名字（错误提示 / 素材行摘要用） */
function liveLabel(l) {
  if (!l || l.type === 'camera') return '摄像头';
  if (l.captureMode === 'window') return '窗口捕捉';
  if (l.captureMode === 'screen') return '全屏捕捉';
  return '投屏';
}

/* 开流时的「采集签名」：设备 / 分辨率 / 帧率 / 采集源任何一项变了都得重开一路流，
 * 否则画面还停在旧设备旧分辨率旧显示器上（换设备 / 换屏是硬需求）。
 * 画面捕捉的签名口径在 canvas.js 的 captureKeyOf（绿幕窗口的 media-source.js 是同一份口径）。 */
function captureSig(l) {
  if (!l) return '';
  if (l.type === 'screen') return captureKeyOf(l);
  if (l.type !== 'camera') return l.type;
  return [l.device || '', Number(l.resW) || 0, Number(l.resH) || 0, Number(l.fps) || 0].join(',');
}

/* 图层增删同步：新出现的摄像头/投屏去申请流，消失的把流关掉（摄像头指示灯必须灭） */
watch(
  /* 采集签名也参与 key：设置里换了摄像头 / 分辨率 / 帧率就重开一次流 */
  () => layers().map((l) => l.id + ':' + l.type + ':' + captureSig(l)).join('|'),
  () => {
    const live = new Map(layers().filter((l) => LIVE_TYPES.includes(l.type)).map((l) => [l.id, l]));
    live.forEach((l) => {
      if (streams.has(l.id) && streamDev.get(l.id) !== captureSig(l)) release(l.id, false);
      ensureStream(l);
    });
    Array.from(streams.keys()).forEach((id) => {
      if (!live.has(id)) release(id, false);
    });
    nextTick(attachRo);
  }
);

/* ───────────── 图像幻灯片：状态/心跳/转场抽到 lib/canvas-slides.js ───────────── */
const { slideIdx, slidePrev, slideTotal, slideIndexOf, slideSrc, slideItemAt, slideAnimClass, slideAnimStyle, slideStep, 
  stopSlideTimer, markJustDragged, isJustDragged } = useCanvasSlides({ layers, playing: props.playing, emit });
/* 点画布上的幻灯片：没在播就先播起来看效果；已在播 + 手动模式则翻下一张（刚拖完的那一下不算） */
function onLayerClick(l) {
  if (props.locked) return;  /* 直播中：幻灯片也不许手点翻页 */
  if (!l || l.type !== 'slideshow' || isJustDragged()) return;
  if (!props.playing[l.id]) { emit('play', l.id); return; }
  if (l.slideMode === 'manual') slideStep(l);
}

/* ───────────── 拖动 / 缩放 ───────────── */
let drag = null;

function startDrag(ev, layer, mode) {
  if (props.locked) return;  /* 直播中：位置和大小都不许动 */
  if (ev.button !== undefined && ev.button !== 0) return;
  if (layer.locked) return;  /* 锁定的素材拖不动也改不了大小 */
  emit('select', layer.id);
  const board = boardEl.value;
  if (!board) return;
  const rect = board.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  drag = {
    mode,
    layer,
    rect,
    startX: ev.clientX,
    startY: ev.clientY,
    x0: layer.x,
    y0: layer.y,
    w0: layer.w,
    h0: layer.h,
    moved: false,
  };
  window.addEventListener('pointermove', onDragMove);
  window.addEventListener('pointerup', onDragEnd);
  window.addEventListener('pointercancel', onDragEnd);
  ev.preventDefault();
}

function clamp(v, lo, hi) {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

function onDragMove(ev) {
  if (!drag) return;
  const dx = ((ev.clientX - drag.startX) / drag.rect.width) * 100;
  const dy = ((ev.clientY - drag.startY) / drag.rect.height) * 100;
  if (Math.abs(dx) > 0.2 || Math.abs(dy) > 0.2) drag.moved = true;
  const l = drag.layer;
  if (drag.mode === 'move') {
    /* 允许一点点出界（-10% ~ 90%），贴边裁切的构图很常见；完全拖出画布就抓不回来了 */
    l.x = Math.round(clamp(drag.x0 + dx, -10, 95) * 100) / 100;
    l.y = Math.round(clamp(drag.y0 + dy, -10, 95) * 100) / 100;
  } else {
    l.w = Math.round(clamp(drag.w0 + dx, 3, 130) * 100) / 100;
    l.h = Math.round(clamp(drag.h0 + dy, 3, 130) * 100) / 100;
  }
}

function onDragEnd() {
  window.removeEventListener('pointermove', onDragMove);
  window.removeEventListener('pointerup', onDragEnd);
  window.removeEventListener('pointercancel', onDragEnd);
  if (drag && drag.moved) {
    /* 拖完浏览器还会补一个 click，别让它顺手把幻灯片翻页 */
    markJustDragged();
    emit('change');
  }
  drag = null;
}

/* 点空白处取消选中（但要放过点在图层上的事件） */
function onBoardDown() {
  if (props.locked) return;
  emit('select', '');
}

/* ───────── 选中参考线 + 像素尺寸 ───────── */
/* 选中一个素材时，穿过它中心的水平 / 垂直红线（画布主界面截图里那两条），
   线的端头标出素材在绿幕窗口里的真实像素宽 / 高，改尺寸时数字跟着变。 */
function selLayer() {
  return layers().find((l) => l.id === props.selectedId && layerShown(l)) || null;
}

/* ───────────── 视频素材的播放 / 停止（素材行上的 ▶ / ■）───────────── */
const mediaEls = new Map();  // layerId -> HTMLVideoElement（只给视频素材）

function setMediaEl(id, el) {
  if (!el) {
    mediaEls.delete(id);
    return;
  }
  mediaEls.set(id, el);
  applyPlaying(id);
}

function applyPlaying(id) {
  const el = mediaEls.get(id);
  if (!el) return;
  if (props.playing && props.playing[id]) {
    el.__livestreamStarted = true;
    const p = el.play();
    if (p && typeof p.catch === 'function') p.catch(() => {});
  } else if (el.__livestreamStarted) {
    /* 只在「确实是我们开播过的」元素上 pause：新挂上来的 <video> 本来就没在播，
       无脑 pause() 在 jsdom（以及某些内核）会刷 "Not implemented: pause()" 噪音。 */
    el.__livestreamStarted = false;
    try { el.pause(); } catch (e) { /* 还没加载好 */ }
  }
}

/* ───────────── 视频素材的绿幕抠像（高级视频设置）───────────── */
const keyCanvases = new Map();   // layerId -> canvas
const keyLoops = new Map();      // layerId -> { raf, drawn }

function setKeyCanvas(id, el) {
  if (!el) {
    keyCanvases.delete(id);
    stopKeyLoop(id);
    return;
  }
  keyCanvases.set(id, el);
  const layer = layers().find((x) => x.id === id);
  if (layer && layer.type === 'image') {
    /* 图片是静态的：画一次就够，不挂 rAF（参数 / 尺寸变了由 imageKeySig 的 watch 重画） */
    nextTick(() => drawImageKey(id));
    return;
  }
  startKeyLoop(id);
}

/* ───────────── 图片素材的绿幕抠图（2026-12 用户：图片设置也要有绿幕抠图）─────────────
 * <img> 只负责解码，画面按抠像参数画到 canvas 上；静态图不用每帧跑，只在
 * 「图加载完 / 抠像参数变 / 画布尺寸变 / 图层框变了」时重画一次。 */
function drawImageKey(id) {
  const canvas = keyCanvases.get(id);
  const img = imgEls.get(id);
  const layer = layers().find((x) => x.id === id);
  if (!canvas || !img || !layer || layer.type !== 'image' || !layer.keyEnabled) return false;
  const frame = props.frame || {};
  const W = Number(frame.width) || 720;
  const H = Number(frame.height) || 1280;
  return drawKeyImage(layer, canvas, img,
    Math.max(1, (W * Number(layer.w || 10)) / 100),
    Math.max(1, (H * Number(layer.h || 10)) / 100));
}
function drawAllImageKeys() {
  layers().forEach((l) => {
    if (l && l.type === 'image' && l.keyEnabled) drawImageKey(l.id);
  });
}
/* 抠像参数 / 画布尺寸 / 图层框一变就重画（只算图片，别让视频每帧变化触发） */
const imageKeySig = computed(() => {
  const f = props.frame || {};
  const boxes = layers()
    .filter((l) => l && l.type === 'image' && l.keyEnabled)
    .map((l) => [l.id, l.w, l.h, l.fit, l.keyMode, l.keyColor, l.keySimilarity, l.keySmoothness,
      l.keyContrast, l.keyBrightness, l.keySpill, l.keyOpacity, l.keyDetail].join(':'))
    .join('|');
  return (Number(f.width) || 0) + 'x' + (Number(f.height) || 0) + '#' + boxes;
});
watch(imageKeySig, () => nextTick(drawAllImageKeys));

function stopKeyLoop(id) {
  const it = keyLoops.get(id);
  if (it && it.raf) cancelAnimationFrame(it.raf);
  keyLoops.delete(id);
}


function startKeyLoop(id) {
  if (keyLoops.has(id)) return;
  const loop = { raf: 0, drawn: false };
  keyLoops.set(id, loop);
  const step = () => {
    const canvas = keyCanvases.get(id);
    /* 视频素材的 <video> 在 mediaEls，摄像头 / 投屏的在 videoEls——两处都要能抠 */
    const video = mediaEls.get(id) || videoEls.get(id);
    const layer = layers().find((x) => x.id === id);
    if (!canvas || !video || !layer || !layer.keyEnabled) {
      keyLoops.delete(id);
      return;
    }
    /* 摄像头 / 投屏是实时的，没有「播放 / 停止」这回事，每帧都得画 */
    const live = !!layer && LIVE_TYPES.includes(layer.type);
    const playing = live || !!(props.playing && props.playing[id]);
    if (playing || !loop.drawn) {
      /* 画布上的这一层有多大，就按多大的像素画（抠像内部封顶 480 宽） */
      const frame = props.frame || {};
      const W = Number(frame.width) || 720;
      const H = Number(frame.height) || 1280;
      const boxW = Math.max(1, W * Number(layer.w || 10) / 100);
      const boxH = Math.max(1, H * Number(layer.h || 10) / 100);
      if (drawKeyFrame(layer, canvas, video, boxW, boxH)) loop.drawn = true;
    }
    loop.raf = requestAnimationFrame(step);
  };
  loop.raf = requestAnimationFrame(step);
}

/* 播放状态一变（或换了素材）就同步；素材被删 / 隐藏时把声音停掉 */
watch(
  () => [props.playing, layers().map((l) => l.id + ':' + (l.hidden ? 1 : 0)).join('|')],
  () => {
    layers().forEach((l) => {
      if (l.hidden && props.playing && props.playing[l.id]) {
        /* 隐藏了的素材不该还在响：交给父组件把状态关掉（这里只 pause，避免改 props） */
        const el = mediaEls.get(l.id);
        if (el && el.__livestreamStarted) {
          el.__livestreamStarted = false;
          try { el.pause(); } catch (e) { /* 忽略 */ }
        }
        return;
      }
      applyPlaying(l.id);
    });
  },
  { deep: true }
);
/* 开播那一刻：勾了「开启导播后同步直播画面时视频重新播放」的视频从头放一遍。
 * 浏览器里没有「导播」这个对象，能对齐的就是「开播」这个时机。 */
function replayAllOnLive() {
  layers().forEach((l) => {
    if (!l || l.type !== 'video' || l.replayOnLive === false) return;
    const el = mediaEls.get(l.id);
    if (!el) return;
    try {
      el.currentTime = 0;
      if (props.playing && props.playing[l.id]) {
        const p = el.play();
        if (p && p.catch) p.catch(() => {});
      }
    } catch (e) { /* 忽略：元素还没元数据 */ }
  });
}
watch(
  () => !!props.liveOn,
  (on) => {
    if (on) nextTick(replayAllOnLive);
  }
);

const guide = computed(() => {
  const l = selLayer();
  if (!l) return null;
  const f = props.frame || {};
  const W = Number(f.width) || 0;
  const H = Number(f.height) || 0;
  return {
    cx: l.x + l.w / 2,
    cy: l.y + l.h / 2,
    wpx: W > 0 ? Math.round((W * l.w) / 100) : 0,
    hpx: H > 0 ? Math.round((H * l.h) / 100) : 0,
  };
});

/* 2026-12 用户：「选中的不要自动播放，也不要这个播放进度条」——
 * 原来选中视频素材时画布下方有一条播放控制条（播放/暂停 + 进度 + 时间），
 * 并且素材视频是 autoplay。现在整块删掉：画布上视频图层只静态停在第一帧（preload=metadata），
 * 不自动播、不出进度条；要看出声的视频在「素材库」里试听，要真播就在绿幕窗口看。 */

/* 挂载就先量一次：没素材时下面那个 watch 不会触发，不量的话文字字号会停在上一次的默认值 */
onMounted(() => nextTick(() => attachRo()));
/* 数字人预览页（/wall?only=dh）把视频真实分辨率回报到这里，见 onDhNatural */
if (typeof window !== 'undefined') window.addEventListener('message', onDhNatural);

defineExpose({ measure: attachRo });
</script>

<template>
  <div ref="wrapEl" class="mt-stage-wrap">
    <!-- 显示比例 > 自适应时画布会超出可视区，滚条就出现在这一层（左右 + 上下） -->
    <div ref="scrollEl" class="mt-stage-scroll">
    <div
      ref="boardEl"
      class="mt-canvas-board"
      :class="['r-' + String(scene.ratio || '16:9').replace(':', '-'), { locked }]"
      :style="boardStyle()"
      @pointerdown.self="onBoardDown"
      @click.self="onBoardDown"
    >
      <!-- 背景（真配置 video_sync.background_*）：铺在最底层，图层全在它上面 -->
      <!-- 透明背景（2026-12 用户：「画布背景色 黑色、白色、透明等」）：画布铺棋盘格，
           和 /wall 预览同一套观感，一眼看得出这里是透明、不是白色；真窗口仍保持透明 -->
      <div v-if="bg && bg.mode === 'transparent'" class="mt-canvas-bg mt-canvas-bg-checker" aria-hidden="true"></div>
      <div v-else-if="bg && bg.mode === 'color'" class="mt-canvas-bg" :style="{ background: bg.color }"></div>
      <img v-else-if="bg && bg.mode === 'image'" class="mt-canvas-bg" :src="bg.imageUrl" :style="bgFitStyle()" alt="" draggable="false" />
      <video
        v-else-if="bg && bg.mode === 'video' && bg.videoUrl"
        class="mt-canvas-bg"
        :src="bg.videoUrl"
        :style="bgFitStyle()"
        muted
        loop
        autoplay
        playsinline
      ></video>

      <div
        v-for="l in shownLayers"
        v-show="layerShown(l)"
        :key="l.id"
        class="mt-layer"
        :class="[l.type, transClassOf(l), { sel: l.id === selectedId, live: l.type === 'camera' || l.type === 'screen', locked: l.locked }]"
        :style="layerStyle(l)"
        :title="label(l) + (l.locked ? '（已锁定）' : '')"
        @pointerdown.stop="startDrag($event, l, 'move')"
        @click.stop="onLayerClick(l)"
        @contextmenu.prevent.stop="$emit('menu', l.id, $event)"
      >
        <template v-if="l.type === 'image'">
          <img
            :ref="(el) => setImgEl(l.id, el)"
            :src="mediaUrl(l)"
            :style="l.keyEnabled ? [mediaFxStyle(l), { display: 'none' }] : mediaFxStyle(l)"
            alt=""
            draggable="false"
            @load="onMediaReady(l)"
          />
          <!-- 图片素材也能绿幕抠图：<img> 只负责解码，画面画到 canvas 上（和视频素材同一套参数） -->
          <canvas
            v-if="l.keyEnabled"
            :ref="(el) => setKeyCanvas(l.id, el)"
            class="mt-layer-key"
            :style="mediaFxStyle(l)"
          ></canvas>
        </template>
        <!-- 图像幻灯片：只挂当前这张（:key 带序号，序号一变元素重挂，转场动画重播一次）；
             换图由上面的心跳 / 点画面推进，转场速度按图层的「转场速度(毫秒)」 -->
        <template v-else-if="l.type === 'slideshow'">
          <img
            v-if="slideSrc(l)"
            :key="l.id + ':' + slideIndexOf(l)"
            :src="slideSrc(l)"
            class="mt-slide-anim"
            :class="slideAnimClass(l)"
            :style="[mediaFxStyle(l), slideAnimStyle(l)]"
            alt=""
            draggable="false"
            @load="onMediaReady(l)"
          />
          <!-- 上一张垫在底下：转场时两张同时在场才是「淡入淡出」，
               只挂一层的话新图一挂上旧图就没了，看着是背景闪一下 -->
          <img
            v-if="slidePrev[l.id]"
            class="mt-slide-base"
            :src="slidePrev[l.id]"
            :style="mediaFxStyle(l)"
            alt=""
            draggable="false"
          />
          <div v-if="!slideSrc(l)" class="mt-layer-empty">这组幻灯片还没有图片<br />素材行「⋯ › 设置」里加图</div>
        </template>
        <!-- 数字人（2026-12 用户：「添加素材弹窗，增加一个数字人」）：
             这一层是个取景框——画面源用 /wall?preview=1&only=dh 的预览页（只显示数字人那一层），
             上播时 /wall 按这一层的 x/y/w/h/fit/rotation/flip 把数字人放上去。 -->
        <!-- 多路同屏（2026-12 用户：「增加一个启用的数字人列表，列表也是复选，能通过多个数字人
             通道播放」）：这一层勾了两家以上就按网格各嵌一路 /wall?preview=1&only=dh&provider=…，
             每路自己连一家数字人服务；只勾一家（或没勾 = 跟已启用通道走）时还是原来那一个 iframe。 -->
        <div
          v-else-if="l.type === 'avatar' && dhChannelsOf(l).length > 1"
          class="mt-layer-avatar-grid"
          :style="mediaFxStyle(l)"
        >
          <iframe
            v-for="k in dhChannelsOf(l)"
            :key="k"
            class="mt-layer-avatar-cell"
            :src="avatarSrcOf(l, k)"
            :title="'数字人实时画面：' + k"
            scrolling="no"
            frameborder="0"
            @load="onAvatarReady(l)"
          ></iframe>
        </div>
        <iframe
          v-else-if="l.type === 'avatar'"
          class="mt-layer-avatar"
          :src="avatarSrcOf(l, dhChannelsOf(l)[0])"
          :style="mediaFxStyle(l)"
          title="数字人实时画面"
          scrolling="no"
          frameborder="0"
          @load="onAvatarReady(l)"
        ></iframe>
        <!-- 数字人还没连上时框里写一句话（不然是一块透明空框，像是素材没加上） -->
        <div v-if="l.type === 'avatar' && !dhFrameReady" class="mt-layer-dh-wait" aria-live="polite">
          {{ dhFrameError || '数字人连接中…' }}
        </div>
        <!-- 2026-12 用户：「选中的不要自动播放」——不 autoplay，只预热元数据停在第一帧 -->
        <template v-else-if="l.type === 'video'">
          <video
            :ref="(el) => setMediaEl(l.id, el)"
            :src="mediaUrl(l)"
            :style="l.keyEnabled ? { display: 'none' } : mediaFxStyle(l)"
            :loop="l.loop"
            :muted="l.muted || l.keyEnabled"
            :volume="l.keyEnabled ? 0 : volOf(l)"
            :preload="l.keyEnabled ? 'auto' : 'metadata'"
            playsinline
            @loadedmetadata="onMediaReady(l)"
            @ended="$emit('media-ended', l.id)"
          ></video>
          <!-- 绿幕抠图：画面每帧画到 canvas 上抠掉底色（2026-12 用户：「视频素材要能绿屏抠图」） -->
          <canvas
            v-if="l.keyEnabled"
            :ref="(el) => setKeyCanvas(l.id, el)"
            class="mt-layer-key"
            :style="mediaFxStyle(l)"
          ></canvas>
        </template>
        <div v-else-if="l.type === 'text'" class="mt-layer-text" :style="Object.assign(textStyle(l), mediaFxStyle(l))">{{ l.text || '双击这里改文字' }}</div>
        <div v-else-if="l.type === 'audio'" class="mt-layer-audio" :style="mediaFxStyle(l)">
          <span class="ico">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="7" cy="17" r="3"/><circle cx="18" cy="15" r="3"/><path d="M10 17V8l11-2v9"/></svg>
          </span>
          <span class="nm">{{ (l.name || '音频').slice(0, 16) }}</span>
        </div>
        <!-- 手机摄像头（2026-12 方案 B）：画面是主服务转发的 MJPEG，这里只是一个 <img>
             一直挂着（.src 不变），帧由浏览器自己刷。手机没连上时那一条连接会挂住等第一帧，
             所以不会出现碎图；要提示的是「等手机」这件事，靠父组件轮询 phoneOnline。 -->
        <template v-else-if="l.type === 'phone'">
          <img
            class="mt-layer-phone"
            :src="phoneSrc(l)"
            :style="mediaFxStyle(l)"
            alt=""
            draggable="false"
            @error="onPhoneError(l)"
          />
          <div v-if="!phoneOnline" class="mt-layer-dh-wait" aria-live="polite">
            手机摄像头还没连上<br />素材行「⋯ › 设置」里扫码
          </div>
        </template>
        <!-- 摄像头 / 投屏：真流。背景虚化时同一个流再挂一张模糊副本垫在后面；
             开了绿幕抠图就把画面藏起来，改画到 canvas 上（与视频素材同一套抠像参数） -->
        <template v-else-if="l.type === 'camera' || l.type === 'screen'">
          <!-- 这层包裹盒留着（蒙版裁在这里，不裁 <video> 自己），运镜已经随镜头特效整节删掉 -->
          <div class="mt-live-fx" :style="liveMaskStyle(l)">
            <video
              v-if="l.bgMode === 'blur'"
              :ref="(el) => setBgVideoEl(l.id, el)"
              class="mt-layer-live-bg"
              :style="liveBgStyle(l)"
              autoplay
              muted
              playsinline
            ></video>
            <div v-else-if="l.bgMode === 'color'" class="mt-layer-live-bg" :style="{ background: l.bgColor || '#00FF00' }"></div>
            <!-- 抠像之后的替换背景（素材库里选/上传的图），垫在 canvas 下面透气 -->
            <img v-if="showKeyBg(l)" class="mt-layer-key-bg" :src="keyBgUrl(l)" :style="keyBgStyle(l)" alt="" />
            <video
              :ref="(el) => setVideoEl(l.id, el)"
              class="mt-layer-live"
              :style="l.keyEnabled ? { display: 'none' } : liveStyle(l)"
              autoplay
              muted
              playsinline
            ></video>
            <canvas v-if="l.keyEnabled" :ref="(el) => setKeyCanvas(l.id, el)" class="mt-layer-key" :style="liveStyle(l)"></canvas>
          </div>
        </template>

        <span v-if="l.id === selectedId && !locked" class="mt-layer-tag">{{ label(l) }}<template v-if="l.type !== 'text'"> · {{ Math.round(l.w) }}×{{ Math.round(l.h) }}</template><template v-if="rotationOf(l)"> · {{ rotationOf(l) }}°</template><template v-if="l.flipX || l.flipY">{{ l.flipX && l.flipY ? ' · 镜像↔↕' : l.flipX ? ' · 镜像↔' : ' · 镜像↕' }}</template></span>
        <!-- 素材操作菜单（2026-12：设置改成弹出面板，不再在画布下方常驻一条属性栏） -->
        <button
          v-if="l.id === selectedId && !locked"
          class="mt-layer-more"
          title="素材操作：设置 / 位置重置 / 重命名 / 复制 / 粘贴 / 删除素材"
          aria-label="素材操作"
          @pointerdown.stop
          @click.stop="$emit('menu', l.id, $event)"
        >⋯</button>
        <button
          v-if="l.id === selectedId && !l.locked && !locked"
          class="mt-layer-del"
          title="从画布移除这个素材（素材文件本身不删）"
          @pointerdown.stop
          @click.stop="$emit('remove', l.id)"
        >×</button>
        <span
          v-if="l.id === selectedId && !l.locked && !locked"
          class="mt-layer-handle"
          title="拖动缩放这个素材"
          @pointerdown.stop="startDrag($event, l, 'resize')"
        ></span>
      </div>

      <!-- 选中素材的红色参考线 + 它在绿幕窗口里的真实像素尺寸（对标画布主界面） -->
      <template v-if="guide && !locked">
        <div class="mt-guide mt-guide-h" :style="{ top: guide.cy + '%' }"></div>
        <div class="mt-guide mt-guide-v" :style="{ left: guide.cx + '%' }"></div>
        <span v-if="guide.wpx" class="mt-guide-px w" :style="{ top: guide.cy + '%' }">{{ guide.wpx }} px</span>
        <span v-if="guide.hpx" class="mt-guide-px h" :style="{ left: guide.cx + '%' }">{{ guide.hpx }} px</span>
      </template>

      <button v-if="!shownLayers.length" class="mt-canvas-empty" @click="$emit('add')">
        <span class="plus">＋</span>
        <span class="t">添加直播画面</span>
      </button>
    </div>
    </div>
    <!-- 播放进度条整条删掉（2026-12 用户：「选中的不要自动播放，也不要这个播放进度条」） -->

    <div ref="footEl" class="mt-stage-foot">
      <!-- 2026-12 用户（截图圈住「画布 场景二」）：「箭头指向的文本去掉」——
           场景名在左栏场景磁贴里已经标着，这里只留画面比率和素材数。 -->
      <span class="v">{{ ratio().label }}</span>
      <span class="sep"></span>
      <span class="v">{{ layers().length }} 个素材</span>
      <span class="grow"></span>
      <span class="tip">拖动素材改位置，拖右下角改大小</span>
    </div>
  </div>
</template>
