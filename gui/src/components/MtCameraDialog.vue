<script setup>
/* 摄像头设置（2026-12 用户：「参考直播伴侣实现添加摄像头素材的所有功能和界面」）。
 *
 * 对标直播伴侣那张「摄像头设置 - 场景X」：左边竖排分节，右边表单，底栏保存 / 取消。
 * 但**只做浏览器真能给的那部分**，做不到的一律在界面上写明白，不摆一个点了没反应的开关：
 *   真生效：设备 / 分辨率 / 帧率（getUserMedia 约束）、画质四轴、滤镜、背景纯色与虚化、
 *           数字变焦、水平垂直翻转、旋转档位、绿幕抠图（canvas 实时抠像，和视频素材同一套参数）
 *   做不到：视频格式 MJPG / 色彩空间 / 色彩范围（UVC 驱动层协商，浏览器无接口）→ 下拉置灰 + 注明
 * 2026-12 用户：「摄像头设置上面圈起来的功能去掉」——「美型设置」「美妆设置」「特效道具」「镜头特效」
 * 四个分节整块删掉（滤镜设置里的色调是整套色偏，和「磨皮美白 / 美妆贴图 / 运镜 / 氛围粒子」不是一回事，
 * 保留）；镜头特效里唯一真功能「数字变焦」搬进基础设置的镜头方向那块。
 * 2026-12 用户：「特效镜头实现参考上面2个图，同时处理去掉"导入导出"菜单和功能」——原来那个「导入导出」
 * 分节（把设置存成 JSON / 再导回来）整块删掉了，底部「恢复默认」保留。
 * 2026-12 用户：「摄像头素材的菜单和视频素材一样，设置弹窗即使添加摄像头时的那个弹窗」——素材 ⋯ 菜单的
 * 「设置」对摄像头也走这里（edit 模式），因此原来通用素材设置里的「不透明度 / 层级」搬到基础设置末尾，
 * 改不透明度要点底栏「保存」才生效，层级按钮是点了立刻生效（和通用弹窗里一样）。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import {
  CAMERA_FILTERS,
  CAMERA_SETTING_KEYS,
  LIVE_FPS,
  LIVE_RESOLUTIONS,
  cameraConstraintsOf,
  cameraSettingsOf,
  filterCssOf,
  normalizeLiveFields,
  normalizeRotation,
} from '../lib/canvas.js';
/* 背景素材：图片从素材库来、往素材库传（2026-12 用户：「上传素材」） */
import { listImages, uploadImage } from '../lib/media.js';
import { imagePreviewOf } from '../lib/previewCache.js';
/* 层级按钮直接改图层（上移 / 下移 / 置顶 / 置底），和素材设置弹窗里那几个按钮同一个出口 */
import { raiseLayer } from '../lib/layerMenu.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  /* create = 从「添加素材 → 摄像头」进来，确认后新建一个图层；edit = 对已有摄像头图层改设置 */
  mode: { type: String, default: 'create' },
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close', 'apply']);

const SECTIONS = [
  { key: 'basic', label: '基础设置' },
  { key: 'filter', label: '滤镜设置' },
  { key: 'chroma', label: '绿幕抠图', dot: true },
];

const section = ref('basic');
const help = ref(false);
const quality = ref(false);
const draft = ref(cameraSettingsOf(null));
const devices = ref([]);
const camError = ref('');
const liveInfo = ref('');
const importTip = ref('');
const videoEl = ref(null);
/* 绿幕模式与倒计时这几个 ref 必须在这里先声明：下面 watch(props.open) 是 immediate 的，
 * 打开前就会调一次 stopCountdown()，声明太晚（放在绿幕注释那块）会踩 TDZ。 */
const KEY_MODES = [
  { value: 'none', label: '无' },
  { value: 'foreground', label: '前景抠图', soon: true },
  { value: 'chroma', label: '绿幕抠图' },
  { value: 'pro', label: '绿幕抠图(高级)' },
];
/* 参数模板：模板1 是偏保守的默认，模板2 边更硬、去泛绿更狠（干净绿幕 + 头发丝多的时候用） */
const KEY_TEMPLATES = {
  1: { keySimilarity: 400, keyDetail: 0, keySmoothness: 400, keySpill: 100, keyContrast: 0, keyBrightness: 0, keyOpacity: 255 },
  2: { keySimilarity: 240, keyDetail: 35, keySmoothness: 180, keySpill: 160, keyContrast: 12, keyBrightness: 0, keyOpacity: 255 },
};
const keyTpl = ref(1);
const keyTips = ref(false);
const counting = ref(0);      /* 倒计时秒数，0 = 没在倒计时 */
const keyShot = ref(0);       /* 采过几张空场景，给说明文案用 */
/* 背景素材（2026-12 用户截图里那个「上传素材」框）：抠像之后贴到另一张背景上。
 * 图来自素材库（GET /api/video/images 列 data/视频 下的所有图片，和图片素材同一个取图接口），
 * 上传走 POST /api/video/background 落到 data/视频/背景；图层里只存相对路径（keyBgSrc），配置不会被撑大。 */
const bgTab = ref('bg');
const bgList = ref([]);
const bgBusy = ref(false);
const bgTip = ref('');
let countTimer = 0;
const hasEyeDropper = typeof window !== 'undefined' && typeof window.EyeDropper === 'function';

const isEdit = computed(() => props.mode === 'edit' && !!props.layer);
const title = computed(() => (isEdit.value ? '摄像头设置' : '添加摄像头') + ' - ' + (props.sceneName || '场景一'));
const sectionLabel = computed(() => (SECTIONS.find((s) => s.key === section.value) || SECTIONS[0]).label);
const previewAspect = computed(() => {
  const w = Number(draft.value.resW) || 0;
  const h = Number(draft.value.resH) || 0;
  return w > 0 && h > 0 ? w / h : 16 / 9;
});
const previewStyle = computed(() => {
  const d = draft.value;
  const rot = normalizeRotation(d.rotation);
  const k = Math.max(1, Math.min(3, (Number(d.lensScale) || 100) / 100));
  const flipX = (d.mirror ? -1 : 1) * (d.flipX ? -1 : 1);
  const flipY = d.flipY ? -1 : 1;
  const part = [];
  if (rot) part.push('rotate(' + rot + 'deg)');
  if (flipX !== 1 || flipY !== 1) part.push('scale(' + flipX + ',' + flipY + ')');
  if (k !== 1) part.push('scale(' + k + ')');
  const style = { transform: part.join(' ') };
  const filter = filterCssOf(d);
  if (filter) style.filter = filter;
  return style;
});

/* 分辨率在设置里是 w×h 两个数，界面上是一个下拉 */
const resValue = computed({
  get() {
    const w = Number(draft.value.resW) || 0;
    const h = Number(draft.value.resH) || 0;
    if (!w || !h) return '0x0';
    const hit = LIVE_RESOLUTIONS.find((r) => r.w === w && r.h === h);
    return hit ? hit.value : w + 'x' + h;
  },
  set(v) {
    const hit = LIVE_RESOLUTIONS.find((r) => r.value === v);
    draft.value.resW = hit ? hit.w : 0;
    draft.value.resH = hit ? hit.h : 0;
  },
});

/* ───────────── 摄像头预览（和画布同一套约束，看到的就是要上播的那路流）───────────── */
let stream = null;
let openId = 0;

function stopPreview() {
  if (stream) {
    try { stream.getTracks().forEach((t) => t.stop()); } catch (e) { /* 忽略 */ }
    stream = null;
  }
  const el = videoEl.value;
  if (el) el.srcObject = null;
}

async function openPreview() {
  const my = ++openId;
  stopPreview();
  camError.value = '';
  liveInfo.value = '';
  const md = typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
  if (!md || typeof md.getUserMedia !== 'function') {
    camError.value = '当前环境打不开摄像头（需要桌面客户端，浏览器里要 https 或本机地址）';
    return;
  }
  try {
    const got = await md.getUserMedia({ video: cameraConstraintsOf(draft.value), audio: false });
    /* 期间又改了设备 / 分辨率：这一路是废的，立刻停掉（否则摄像头指示灯一直亮着） */
    if (my !== openId) {
      try { got.getTracks().forEach((t) => t.stop()); } catch (e) { /* 忽略 */ }
      return;
    }
    stream = got;
    const el = videoEl.value;
    if (el) {
      el.srcObject = got;
      const p = el.play();
      if (p && typeof p.catch === 'function') p.catch(() => {});
    }
    const tracks = typeof got.getVideoTracks === 'function' ? got.getVideoTracks() : [];
    const track = tracks && tracks[0];
    const s = track && typeof track.getSettings === 'function' ? track.getSettings() : null;
    if (s && s.width) {
      liveInfo.value = '实际采集 ' + s.width + '×' + s.height + (s.frameRate ? ' · ' + Math.round(s.frameRate) + ' FPS' : '');
    } else {
      liveInfo.value = '已连接摄像头';
    }
  } catch (err) {
    const why = err && (err.name === 'NotAllowedError' ? '被拒绝或没有授权' : err.message || String(err));
    camError.value = '摄像头打不开：' + why;
  }
}

async function loadDevices() {
  const md = typeof navigator !== 'undefined' ? navigator.mediaDevices : null;
  if (!md || typeof md.enumerateDevices !== 'function') return;
  try {
    const list = await md.enumerateDevices();
    devices.value = (list || [])
      .filter((d) => d && d.kind === 'videoinput')
      .map((d, i) => ({ id: d.deviceId || '', label: d.label || '摄像头 ' + (i + 1) }));
  } catch (e) {
    devices.value = [];
  }
}

watch(
  () => props.open,
  (v) => {
    if (!v) {
      stopPreview();
      stopCountdown();
      openId += 1;
      return;
    }
    draft.value = cameraSettingsOf(props.layer);
    /* 不透明度不在 CAMERA_SETTING_KEYS 里（它属于摆放属性），编辑模式下单独带进来 */
    if (props.mode === 'edit' && props.layer) {
      draft.value.opacity = Number(props.layer.opacity) || 1;
    }
    section.value = 'basic';
    help.value = false;
    quality.value = false;
    importTip.value = '';
    camError.value = '';
    loadDevices();
    loadBgList();
    bgTab.value = 'bg';
    bgTip.value = '';
    nextTick(openPreview);
  },
  { immediate: true }
);

/* 换设备 / 改分辨率 / 改帧率都得重开一路流——和设备被拔掉时画布那边的做法一致 */
watch(
  () => [draft.value.device, draft.value.resW, draft.value.resH, draft.value.fps],
  () => {
    if (props.open) openPreview();
  }
);

onBeforeUnmount(() => {
  stopPreview();
  stopCountdown();
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKey);
});

function onKey(ev) {
  if (!props.open) return;
  if (ev.key === 'Escape') {
    ev.stopPropagation();
    close();
  }
}
if (typeof window !== 'undefined') window.addEventListener('keydown', onKey);

/* ───────────── 操作 ───────────── */
function close() {
  stopPreview();
  stopCountdown();
  emit('close');
}

function confirm() {
  const settings = {};
  CAMERA_SETTING_KEYS.forEach((k) => {
    if (Object.prototype.hasOwnProperty.call(draft.value, k)) settings[k] = draft.value[k];
  });
  /* 不透明度是摆在那层上的属性，不进设置字段，编辑时随这次保存一起带回去 */
  if (isEdit.value) settings.opacity = draft.value.opacity;
  emit('apply', normalizeLiveFields(settings));
  close();
}

function resetAll() {
  const keep = draft.value.device;
  draft.value = cameraSettingsOf(null);
  draft.value.device = keep;
  importTip.value = '已恢复默认（设备没动）';
}

function resetQuality() {
  draft.value.qBright = 100;
  draft.value.qContrast = 100;
  draft.value.qSaturate = 100;
  draft.value.qWarm = 0;
}

function toggleMirror() {
  draft.value.mirror = !draft.value.mirror;
}
function toggleFlipY() {
  draft.value.flipY = !draft.value.flipY;
}
function setRotate(deg) {
  draft.value.rotation = normalizeRotation(draft.value.rotation) === deg ? 0 : deg;
}
/* 层级：直接改那个图层的 z（raiseLayer 里已经有 touch()，自动保存照旧） */
function onRaise(dir) {
  if (!props.layer) return;
  raiseLayer(props.layer.id, dir);
}

function swatchStyle(style) {
  if (!style.c1) return {};
  return { background: 'linear-gradient(135deg, ' + style.c1 + ', ' + style.c2 + ')' };
}

/* 滤镜：截图里是一整面圆形色卡（无 / 原生 / 焕肤 / 冷白皮 … 曲奇），旧的 legacy 档不再列出 */
const FILTER_GRID = computed(() => CAMERA_FILTERS.filter((f) => !f.legacy && f.key !== 'none'));
function filterActive(f) {
  return (draft.value.filterKey || 'none') === f.key;
}

function keyColorSet(v) {
  if (!/^#[0-9a-fA-F]{6}$/.test(String(v || ''))) return;
  draft.value.keyColor = String(v).toUpperCase();
}

/* ───────────── 绿幕抠图（2026-12 用户：「摄像头素材，图2是绿幕抠图 图1是高级绿幕抠图」）─────────────
 * 真做的：①绿幕抠图 = 按底色做色度抠像（画布那边逐像素算，见 MtCanvasStage 的 drawKeyFrame）；
 * ②绿幕抠图(高级) = 采一帧空场景当参考，跟它比色差来抠，不用挂绿幕；③取色的吸管 / 自动取色 / 参数模板。
 * 做不到的：前景抠图要人像分割；安全区是直播伴侣自家 SDK 的遮罩语义；背景素材 / AI素材 要素材包 + 人像分割。
 * 这三处界面上如实写「暂不支持」，不摆点不动的滑杆。 */

/* 存的是 0~1000（老字段口径），界面上显示 0~100 */
function pctOf(v, max) {
  const n = Number(v) || 0;
  return Math.max(0, Math.round(n / max * 100));
}
function keyModeSet(v) {
  draft.value.keyMode = KEY_MODES.some((m) => m.value === v && !m.soon) ? v : 'none';
  draft.value.keyEnabled = draft.value.keyMode !== 'none';
}
function applyKeyTemplate(n) {
  keyTpl.value = n;
  Object.assign(draft.value, KEY_TEMPLATES[n] || KEY_TEMPLATES[1]);
}
/* 从预览 <video> 里抓一帧（自动取色和一键抠图都靠它）；预览没画面就返回 null，绝不造假帧 */
function grabFrame(maxW) {
  const v = videoEl.value;
  if (!v || !v.videoWidth || !v.videoHeight) return null;
  const w = Math.max(8, Math.min(maxW || 160, v.videoWidth));
  const h = Math.max(1, Math.round(w * v.videoHeight / v.videoWidth));
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const cx = c.getContext('2d');
  if (!cx) return null;
  cx.drawImage(v, 0, 0, w, h);
  return { canvas: c, ctx: cx, w, h };
}
/* 自动取色：把这一帧量化成 16 级的小直方图，取占比最大的那一格的平均色 */
function autoKeyColor() {
  const fr = grabFrame(48);
  if (!fr) {
    importTip.value = '预览还没有画面，等摄像头出图再取色';
    return;
  }
  let img;
  try { img = fr.ctx.getImageData(0, 0, fr.w, fr.h); } catch (e) {
    importTip.value = '这一帧读不出像素（画布被安全策略挡住了）';
    return;
  }
  const d = img.data;
  const bins = new Map();
  for (let i = 0; i < d.length; i += 4) {
    const k = (d[i] >> 4) + '-' + (d[i + 1] >> 4) + '-' + (d[i + 2] >> 4);
    let b = bins.get(k);
    if (!b) { b = { n: 0, r: 0, g: 0, b: 0 }; bins.set(k, b); }
    b.n += 1;
    b.r += d[i];
    b.g += d[i + 1];
    b.b += d[i + 2];
  }
  let best = null;
  bins.forEach((v) => { if (!best || v.n > best.n) best = v; });
  if (!best) {
    importTip.value = '取色失败：这一帧没有可用像素';
    return;
  }
  const hex = '#' + [best.r, best.g, best.b].map((s) => {
    const v = Math.max(0, Math.min(255, Math.round(s / best.n)));
    return (v < 16 ? '0' : '') + v.toString(16);
  }).join('').toUpperCase();
  keyColorSet(hex);
  /* 取到灰 / 黑 / 白时如实说一句（2026-12 用户：「摄像头绿屏抠图后，也像视频一样透明度有问题」）：
   * 摄像头对着办公室，画面里占比最大的是天花板，自动取色给出了 #141519。绿幕抠图是按**色相**
   * 认底色的，灰黑白的色相是量化噪声，认不出「人」和「底色」的界限——抠出来要么发灰要么切碎，
   * 只有「采一帧空场景」才分得清。这里不假装能抠，直接把下一步说清楚。 */
  const sat = Math.max(best.r, best.g, best.b) / best.n - Math.min(best.r, best.g, best.b) / best.n;
  importTip.value = sat < 24
    ? '已自动取色 ' + hex + '（画面里占比最大的颜色）。这是灰/黑/白，绿幕抠图只认彩色底色——摄像头前面没有绿幕的话，请改用「绿幕抠图(高级)」并点「一键抠图」采一帧空场景'
    : '已自动取色 ' + hex + '（画面里占比最大的颜色）';
}
/* 吸管：Chromium 的 EyeDropper 能取屏幕任意位置的颜色；没有这个 API 的环境按钮直接置灰 */
async function pickScreenColor() {
  if (!hasEyeDropper) return;
  try {
    const res = await new window.EyeDropper().open();
    const hex = res && res.sRGBHex ? String(res.sRGBHex) : '';
    if (/^#[0-9a-fA-F]{6}$/.test(hex)) {
      keyColorSet(hex);
      importTip.value = '已吸取屏幕颜色 ' + hex.toUpperCase();
    }
  } catch (e) {
    /* 用户按了 Esc 取消，不用提示 */
  }
}
function stopCountdown() {
  if (countTimer) {
    clearInterval(countTimer);
    countTimer = 0;
  }
  counting.value = 0;
}
/* 一键抠图：3 秒倒计时（让人走出画面），然后抓一帧存成参考图 */
function captureKey() {
  if (counting.value) return;
  if (!grabFrame(8)) {
    importTip.value = '预览还没有画面，等摄像头出图再一键抠图';
    return;
  }
  counting.value = 3;
  countTimer = setInterval(() => {
    counting.value -= 1;
    if (counting.value > 0) return;
    clearInterval(countTimer);
    countTimer = 0;
    counting.value = 0;
    shootKey();
  }, 1000);
}
function shootKey() {
  const fr = grabFrame(160);
  if (!fr) {
    importTip.value = '采集失败：画面没了，再点一次';
    return;
  }
  let url = '';
  try { url = fr.canvas.toDataURL('image/jpeg', 0.6); } catch (e) { url = ''; }
  if (!/^data:image\//.test(url)) {
    importTip.value = '这一帧存不下来（画布被安全策略挡住了）';
    return;
  }
  draft.value.keyRef = url;
  draft.value.keyMode = 'pro';
  draft.value.keyEnabled = true;
  keyShot.value += 1;
  keyTpl.value = 1;
  autoKeyColor();
  importTip.value = '已采集空场景参考图（' + Math.max(1, Math.round(url.length / 1024)) + ' KB）';
}
/* 重置只动抠像参数，模式和空场景参考图保留（重采一次比重新调一遍划算） */
function resetKey() {
  const dft = cameraSettingsOf(null);
  ['keyColor', 'keySimilarity', 'keyDetail', 'keySmoothness', 'keySpill', 'keyContrast', 'keyBrightness', 'keyOpacity']
    .forEach((k) => { draft.value[k] = dft[k]; });
  keyTpl.value = 1;
  importTip.value = '绿幕参数已恢复默认（模式与空场景参考图没动）';
}

/* ───────────── 背景素材：上传 / 选择替换背景（2026-12 用户：「上传素材」） ───────────── */
function bgThumb(rel) {
  /* 本次会话刚传的背景素材用本地预览，不等接口 */
  return imagePreviewOf(String(rel || '')) || ('/api/video/wall/background?name=' + encodeURIComponent(String(rel || '')));
}

/* 列素材库里的图片（data/视频 下所有图片，和「素材库 › 图片」是同一份） */
async function loadBgList() {
  try {
    bgList.value = await listImages();
  } catch (e) {
    bgList.value = [];
  }
}

/* 选中一张；选「无」就清掉。没开抠像时提醒一句——不然选了也看不见 */
function pickBg(rel) {
  draft.value.keyBgSrc = rel || '';
  if (!rel) {
    bgTip.value = '';
    return;
  }
  const name = String(rel).split('/').pop();
  bgTip.value = draft.value.keyMode === 'none'
    ? '已选「' + name + '」，但抠像模式还是「无」：选成绿幕抠图 / 绿幕抠图(高级) 才看得见背景。'
    : '已设成抠像背景：' + name;
}

/* 上传：走素材库那个真接口（原始字节直传，落 data/视频/背景），成功后自动选中 */
async function onUploadBg(ev) {
  const input = ev && ev.target;
  const file = input && input.files && input.files[0];
  if (!file) return;
  bgBusy.value = true;
  bgTip.value = '正在上传 ' + file.name + ' …';
  try {
    const saved = await uploadImage(file);
    await loadBgList();
    draft.value.keyBgSrc = saved.rel;
    bgTip.value = '已上传并设成抠像背景：' + saved.name;
  } catch (e) {
    bgTip.value = '上传失败：' + (e && e.message ? e.message : String(e));
  } finally {
    bgBusy.value = false;
    if (input) input.value = '';
  }
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-cam-dlg" role="dialog" :aria-label="title">
      <div class="mt-dlg-head">
        <div class="t">{{ title }}</div>
        <span class="grow"></span>
        <button class="cam-hbtn" type="button" :class="{ on: help }" title="这个弹窗里哪些是真生效的" @click="help = !help">?</button>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="close">×</button>
      </div>

      <div class="mt-dlg-body cam-body">
        <nav class="cam-nav">
          <button
            v-for="s in SECTIONS"
            :key="s.key"
            type="button"
            class="cam-nav-item"
            :class="{ on: section === s.key }"
            @click="section = s.key"
          >
            <span class="lb">{{ s.label }}</span>
            <i v-if="s.dot && draft.keyMode === 'none'" class="dot" title="绿幕抠图还没开"></i>
          </button>
        </nav>

        <section class="cam-main">
          <header class="cam-sec-head">
            <span class="t">{{ sectionLabel }}</span>
            <span class="grow"></span>
            <button v-if="section === 'basic'" type="button" class="cam-link" @click="quality = !quality">
              {{ quality ? '收起画质' : '调整画质' }}
            </button>
          </header>

          <div class="cam-cols">
            <div class="cam-form">
              <!-- 基础设置 -->
              <template v-if="section === 'basic'">
                <div class="insp-row">
                  <span class="k">摄像头</span>
                  <select v-model="draft.device" title="接在本机的哪个摄像头">
                    <option value="">系统默认</option>
                    <option v-for="d in devices" :key="d.id" :value="d.id">{{ d.label }}</option>
                  </select>
                  <button class="mini" type="button" title="重新枚举本机摄像头" @click="loadDevices">刷新</button>
                </div>
                <div class="insp-row">
                  <span class="k">分辨率</span>
                  <select v-model="resValue" title="向摄像头申请的采集分辨率（设备不支持时自动取最接近的一档）">
                    <option v-for="r in LIVE_RESOLUTIONS" :key="r.value" :value="r.value">{{ r.label }}</option>
                  </select>
                </div>
                <div class="insp-row">
                  <span class="k">FPS</span>
                  <select v-model.number="draft.fps" title="向摄像头申请的帧率（设备不支持时自动取最接近的一档）">
                    <option v-for="f in LIVE_FPS" :key="f.value" :value="f.value">{{ f.label }}</option>
                  </select>
                </div>
                <div class="insp-row">
                  <span class="k">视频格式</span>
                  <select v-model="draft.videoFormat" disabled title="浏览器没有切换到 MJPG / YUY2 的接口，由摄像头驱动自己协商">
                    <option value="default">默认（由驱动协商）</option>
                  </select>
                </div>
                <div class="insp-row">
                  <span class="k">色彩空间</span>
                  <select v-model="draft.colorSpace" disabled title="同上：色彩空间是 UVC 驱动层的协商结果，网页改不了">
                    <option value="default">默认</option>
                  </select>
                </div>
                <div class="insp-row">
                  <span class="k">色彩范围</span>
                  <select v-model="draft.colorRange" disabled title="同上：有限 / 全范围由驱动决定，网页改不了">
                    <option value="default">默认</option>
                  </select>
                </div>
                <p class="insp-note">
                  视频格式 / 色彩空间 / 色彩范围这三项浏览器没有接口，置灰是故意的——真要固定格式，请在摄像头自带的软件里设，
                  这里只把它们的值存档（导出设置时一起带上）。
                </p>

                <template v-if="quality">
                  <div class="ly-sec">画质</div>
                  <div class="insp-row">
                    <span class="k">亮度</span>
                    <input v-model.number="draft.qBright" type="range" min="40" max="200" step="1" />
                    <span class="val">{{ draft.qBright }}%</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">对比度</span>
                    <input v-model.number="draft.qContrast" type="range" min="40" max="200" step="1" />
                    <span class="val">{{ draft.qContrast }}%</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">饱和度</span>
                    <input v-model.number="draft.qSaturate" type="range" min="0" max="200" step="1" />
                    <span class="val">{{ draft.qSaturate }}%</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">色温</span>
                    <input v-model.number="draft.qWarm" type="range" min="-100" max="100" step="1" />
                    <span class="val">{{ draft.qWarm > 0 ? '暖 ' + draft.qWarm : draft.qWarm < 0 ? '冷 ' + -draft.qWarm : '中性' }}</span>
                  </div>
                  <div class="insp-btns">
                    <button class="mini" type="button" @click="resetQuality">画质复位</button>
                  </div>
                </template>

                <div class="ly-sec">镜头方向</div>
                <div class="cam-btns">
                  <button type="button" class="cam-btn" :class="{ on: draft.mirror }" title="左右翻转画面（等于照镜子）" @click="toggleMirror">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M9 7 4 12l5 5z"/><path d="M15 7l5 5-5 5z"/></svg>
                    水平翻转
                  </button>
                  <button type="button" class="cam-btn" :class="{ on: draft.flipY }" title="上下翻转画面" @click="toggleFlipY">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h18"/><path d="M7 9 12 4l5 5z"/><path d="M7 15l5 5 5-5z"/></svg>
                    垂直翻转
                  </button>
                </div>

                <div class="insp-row">
                  <span class="k">旋转角度</span>
                  <div class="seg">
                    <button v-for="deg in [0, 90, 180, 270]" :key="deg" type="button" :class="{ on: normalizeRotation(draft.rotation) === deg }" @click="setRotate(deg)">{{ deg }}°</button>
                  </div>
                </div>

                <!-- 数字变焦原来在「镜头特效」那一节的最后一块；那节整个删掉后，它挪到这里 -->
                <div class="insp-row">
                  <span class="k">数字变焦</span>
                  <input v-model.number="draft.lensScale" type="range" min="100" max="300" step="1" />
                  <span class="val">{{ draft.lensScale }}%</span>
                </div>
                <p class="insp-note">变焦是放大画面本身（框不动），超出框的部分会被裁掉；想要小窗就回画布拖边框。</p>

                <div class="ly-sec">背景设置</div>
                <div class="insp-row">
                  <span class="k">背景</span>
                  <select v-model="draft.bgMode">
                    <option value="none">无（保留画面底色）</option>
                    <option value="color">纯色</option>
                    <option value="blur">虚化</option>
                  </select>
                </div>
                <div v-if="draft.bgMode === 'color'" class="insp-row">
                  <span class="k">颜色</span>
                  <input v-model="draft.bgColor" type="color" />
                  <span class="val">{{ draft.bgColor }}</span>
                </div>
                <div v-if="draft.bgMode === 'blur'" class="insp-row">
                  <span class="k">虚化强度</span>
                  <input v-model.number="draft.bgBlur" type="range" min="0" max="60" step="1" />
                  <span class="val">{{ draft.bgBlur }}px</span>
                </div>
                <p v-if="draft.bgMode !== 'none'" class="insp-note">
                  背景是同一路摄像头的副本做出来的（不是把人抠出来换背景）：纯色 / 虚化都只是把背景效果叠在画面后面。
                  要把人单独抠出来放到画面上，用左边的「绿幕抠图」。
                </p>

                <!-- 图层：编辑已有摄像头时才有（菜单「设置」也走这个弹窗，原来这两项在通用素材设置里） -->
                <template v-if="isEdit">
                  <div class="ly-sec">图层</div>
                  <div class="insp-row">
                    <span class="k">不透明度</span>
                    <input v-model.number="draft.opacity" type="range" min="0.1" max="1" step="0.05" />
                    <span class="val">{{ Math.round((Number(draft.opacity) || 1) * 100) }}%</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">层级</span>
                    <div class="insp-btns">
                      <button type="button" class="mini" @click="onRaise(1)">上移</button>
                      <button type="button" class="mini" @click="onRaise(-1)">下移</button>
                      <button type="button" class="mini" @click="onRaise('top')">置顶</button>
                      <button type="button" class="mini" @click="onRaise('bottom')">置底</button>
                    </div>
                  </div>
                  <p class="insp-note">不透明度点底栏「保存」才生效；层级按钮点一下立刻动，不用保存。</p>
                </template>
              </template>
              <!-- 滤镜设置（对照直播伴侣的圆形色卡墙） -->
              <template v-else-if="section === 'filter'">
                <div class="cam-swatch-grid">
                  <button type="button" class="cam-swatch" :class="{ on: filterActive({ key: 'none' }) }" @click="draft.filterKey = 'none'">
                    <span class="dot none">
                      <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"></circle><path d="M6.4 17.6 17.6 6.4"></path></svg>
                    </span>
                    <span class="lb">无</span>
                  </button>
                  <button
                    v-for="f in FILTER_GRID"
                    :key="f.key"
                    type="button"
                    class="cam-swatch"
                    :class="{ on: filterActive(f) }"
                    :title="f.label"
                    @click="draft.filterKey = f.key"
                  >
                    <span class="dot" :style="swatchStyle(f)"></span>
                    <span class="lb">{{ f.label }}</span>
                  </button>
                </div>
                <div class="insp-row">
                  <span class="k">强度</span>
                  <input v-model.number="draft.filterStrength" type="range" min="0" max="100" step="1" :disabled="draft.filterKey === 'none'" />
                  <span class="val">{{ draft.filterStrength }}%</span>
                </div>
                <p class="insp-note">
                  这 26 套是按直播伴侣的滤镜名做的，但实现是 CSS 色彩矩阵（亮度 / 对比 / 饱和 / 棕褐 / 色相 / 灰度），
                  不是它那批调好的 LUT 图，所以同名的色调不会一模一样；强度 0 等于关掉滤镜。
                  色卡上的渐变色块只代表这一档的色偏方向（截图里那些模特缩略图本程序没有）。
                </p>
              </template>

              <!-- 绿幕抠图（2026-12 用户：「图2是绿幕抠图 图1是高级绿幕抠图」） -->
              <template v-else-if="section === 'chroma'">
                <div class="cam-radios">
                  <label
                    v-for="m in KEY_MODES"
                    :key="m.value"
                    class="cam-radio"
                    :class="{ on: draft.keyMode === m.value, off: m.soon }"
                  >
                    <input
                      type="radio"
                      name="mt-key-mode"
                      :value="m.value"
                      :checked="draft.keyMode === m.value"
                      :disabled="m.soon"
                      @change="keyModeSet(m.value)"
                    />
                    <i class="dot"></i>
                    <span class="lb">{{ m.label }}</span>
                    <span v-if="m.soon" class="cam-soon-badge">需人像分割</span>
                  </label>
                </div>

                <!-- 取色 / 采集的提示都落在这：提示文字本身就在分节里，不另开 toast 免得盖住预览 -->
                <p v-if="importTip" class="insp-note">{{ importTip }}</p>

                <!-- 高级：先采一帧空场景当参考，之后跟它比色差来抠 -->
                <div v-if="draft.keyMode === 'pro'" class="cam-keycard">
                  <div class="cam-steps">
                    <span class="cam-step" :class="{ on: !draft.keyRef }"><i>1</i>空背景抠图</span>
                    <span class="cam-step-line"></span>
                    <span class="cam-step" :class="{ on: !!draft.keyRef }"><i>2</i>效果预览</span>
                  </div>
                  <p class="cam-keycard-lead">
                    点击一键抠图，则在 3 秒倒计时后，采集摄像头画面（此时请离开画面）
                    <button type="button" class="cam-link" @click="keyTips = !keyTips">调试建议</button>
                  </p>
                  <p v-if="keyTips" class="insp-note">
                    ① 采集时画面里不能有人、不能有会动的东西，椅子、灯架也请先挪开；② 室内光线别在这几秒里变（别开灯、别拉窗帘）；
                    ③ 采完之后人再进画面：跟空场景一样的地方被抠掉，不一样的地方留下；④ 抠得毛糙时先调相似度，再调边缘平滑与细节。
                  </p>
                  <div class="cam-keyhints">
                    <div class="hint ok"><i class="mark">✓</i><span>绿幕 / 蓝幕干净</span></div>
                    <div class="hint no"><i class="mark">✗</i><span>不能有人</span></div>
                    <div class="hint no"><i class="mark">✗</i><span>不能有杂物</span></div>
                  </div>
                  <button class="cam-key-btn" type="button" :disabled="counting > 0" @click="captureKey">
                    {{ counting > 0 ? '倒计时 ' + counting + ' 秒…' : (draft.keyRef ? '重新采集空场景' : '已确认空场景，一键抠图') }}
                  </button>
                  <p v-if="draft.keyRef" class="insp-note">
                    已采集空场景（第 {{ keyShot || 1 }} 张）。抠图时每一帧都跟这张空场景比：跟它一样的地方抠掉，人进来后不一样的地方留下。
                    光线一变、墙上有影子就会误判——浏览器里绕不过这一条，先把这个限制说在这里。
                  </p>
                </div>

                <!-- 绿幕抠图：取色 + 参数模板 -->
                <template v-if="draft.keyMode === 'chroma'">
                  <div class="cam-pickrow">
                    <span class="k">取色</span>
                    <input :value="draft.keyColor" type="color" @input="keyColorSet($event.target.value)" />
                    <span class="hex">{{ draft.keyColor }}</span>
                    <button
                      type="button"
                      class="cam-eyedrop"
                      :disabled="!hasEyeDropper"
                      :title="hasEyeDropper ? '吸管：从屏幕上任意位置点一个颜色' : '这个环境没有吸管 API（Electron 客户端里有）'"
                      @click="pickScreenColor"
                    >
                      吸管
                    </button>
                    <button type="button" class="cam-auto" @click="autoKeyColor">自动取色</button>
                    <button type="button" class="cam-reset" title="参数恢复默认" @click="resetKey">⟲</button>
                  </div>
                  <div class="cam-tplrow">
                    <span class="k">参数模板</span>
                    <button type="button" class="cam-tpl" :class="{ on: keyTpl === 1 }" @click="applyKeyTemplate(1)">模板1</button>
                    <button type="button" class="cam-tpl" :class="{ on: keyTpl === 2 }" @click="applyKeyTemplate(2)">模板2</button>
                  </div>
                </template>

                <!-- 参数：绿幕抠图与高级共用一套（口径还是视频素材那一套） -->
                <template v-if="draft.keyMode === 'chroma' || draft.keyMode === 'pro'">
                  <div class="insp-row">
                    <span class="k">相似度</span>
                    <input type="range" min="0" max="100" step="1" :value="pctOf(draft.keySimilarity, 1000)" @input="draft.keySimilarity = Number($event.target.value) * 10" />
                    <span class="val">{{ pctOf(draft.keySimilarity, 1000) }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">细节</span>
                    <input v-model.number="draft.keyDetail" type="range" min="0" max="100" step="1" />
                    <span class="val">{{ draft.keyDetail }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">边缘平滑</span>
                    <input type="range" min="0" max="100" step="1" :value="pctOf(draft.keySmoothness, 1000)" @input="draft.keySmoothness = Number($event.target.value) * 10" />
                    <span class="val">{{ pctOf(draft.keySmoothness, 1000) }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">去泛绿</span>
                    <input type="range" min="0" max="100" step="1" :value="pctOf(draft.keySpill, 200)" @input="draft.keySpill = Number($event.target.value) * 2" />
                    <span class="val">{{ pctOf(draft.keySpill, 200) }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">对比度</span>
                    <input type="range" min="0" max="200" step="1" :value="100 + Number(draft.keyContrast || 0)" @input="draft.keyContrast = Number($event.target.value) - 100" />
                    <span class="val">{{ 100 + Number(draft.keyContrast || 0) }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">亮度</span>
                    <input v-model.number="draft.keyBrightness" type="range" min="-100" max="100" step="1" />
                    <span class="val">{{ draft.keyBrightness }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">透明度</span>
                    <input type="range" min="0" max="100" step="1" :value="pctOf(draft.keyOpacity, 255)" @input="draft.keyOpacity = Math.round(Number($event.target.value) * 255 / 100)" />
                    <span class="val">{{ pctOf(draft.keyOpacity, 255) }}</span>
                  </div>
                  <div class="cam-soon-row">
                    <button type="button" class="cam-btn" disabled>安全区设置</button>
                    <span class="cam-soon-badge">暂不支持</span>
                  </div>
                  <p class="insp-note">
                    抠的是底色：画面里跟「取色」这个颜色足够接近的像素被抠成透明（相似度管判多宽，边缘平滑管过渡，细节管边有多硬，
                    去泛绿把残留在人身上的绿色压掉），露出后面的图层。安全区是直播伴侣自家 SDK 的遮罩范围，
                    本程序拿不到那层语义，也不去猜，所以只留说明、不摆滑杆。
                  </p>
                </template>
                <p v-if="draft.keyMode === 'none'" class="insp-note">没开抠像：画布里就是摄像头原样。</p>
                <p v-if="draft.keyMode === 'foreground'" class="insp-note">
                  前景抠图要先把人从背景里分割出来（人像分割模型），浏览器没有这个能力，这里不给假开关。
                </p>

                <!-- 背景素材 / AI素材 两个 tab；右上角「上传素材」（2026-12 用户截图里那个红框） -->
                <div class="cam-tabs row">
                  <button type="button" class="cam-tab" :class="bgTab === 'bg' ? 'on' : 'off'" @click="bgTab = 'bg'">背景素材</button>
                  <button type="button" class="cam-tab" :class="bgTab === 'ai' ? 'on' : 'off'" @click="bgTab = 'ai'">AI素材</button>
                  <span v-if="bgTab === 'ai'" class="cam-soon-badge">暂不支持</span>
                  <span class="grow"></span>
                  <label v-if="bgTab === 'bg'" class="mini primary file" :class="{ dis: bgBusy }" title="把本机图片上传到素材库，并设成抠像背景">
                    {{ bgBusy ? '上传中…' : '上传素材' }}
                    <input type="file" accept="image/*" :disabled="bgBusy" @change="onUploadBg" />
                  </label>
                </div>
                <template v-if="bgTab === 'bg'">
                  <div class="cam-bg-grid">
                    <button type="button" class="cam-bg-item" :class="{ on: !draft.keyBgSrc }" @click="pickBg('')">
                      <span class="none">
                        <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><circle cx="12" cy="12" r="8.5" /><path d="M6 18L18 6" /></svg>
                      </span>
                      <span class="lb">无</span>
                    </button>
                    <button
                      v-for="it in bgList"
                      :key="it.wall"
                      type="button"
                      class="cam-bg-item"
                      :class="{ on: draft.keyBgSrc === it.wall }"
                      :title="it.wall"
                      @click="pickBg(it.wall)"
                    >
                      <img :src="bgThumb(it.wall)" :alt="it.name" loading="lazy" />
                      <span class="lb">{{ it.name }}</span>
                    </button>
                  </div>
                  <div v-if="draft.keyBgSrc" class="insp-row">
                    <span class="k">适配</span>
                    <div class="seg">
                      <button type="button" :class="{ on: draft.keyBgFit !== 'contain' }" @click="draft.keyBgFit = 'cover'">铺满</button>
                      <button type="button" :class="{ on: draft.keyBgFit === 'contain' }" @click="draft.keyBgFit = 'contain'">完整</button>
                    </div>
                  </div>
                  <p v-if="!bgList.length" class="insp-note">素材库里还没有图片：点右上「上传素材」加一张（图片存到 data/视频/背景，和画布图片素材同一个库）。</p>
                  <p v-if="bgTip" class="insp-note">{{ bgTip }}</p>
                  <p class="insp-note">
                    背景素材是真生效的：开了抠像之后，人物贴在选中的这张图上（抠像 canvas 里人被抠出来的地方是透明的，透过去正好是这张图）。
                    这里列的就是素材库里的图片，上传走的是素材库那个接口，不会往配置里塞图片本体。
                  </p>
                </template>
                <p v-else class="insp-note">
                  AI素材是「用 AI 生成一张背景，或把人像分割后合成到新场景里」：本程序既没有生成模型、也没有人像分割，
                  所以只留这个名字与说明，不摆假缩略图。
                </p>
              </template>

              <p v-if="help" class="insp-note cam-help">
                真生效：摄像头 / 分辨率 / FPS、画质四轴、滤镜、背景纯色与虚化、数字变焦、翻转与旋转、绿幕抠图。
                做不到：视频格式 / 色彩空间 / 色彩范围（驱动层），以及美颜（美白 / 磨皮 / 清晰锐化）、美型（整形 / 美体）、
                美妆、特效道具、运镜与氛围——这些都要人脸或人体关键点，浏览器里没有（绿幕窗口也不做人脸识别），
                本弹窗按用户要求已经把这几节整块去掉，要用请装摄像头自带软件或虚拟摄像头。
              </p>
            </div>

            <aside class="cam-side">
              <div class="cam-prev" :style="{ aspectRatio: String(previewAspect) }">
                <video ref="videoEl" class="cam-prev-v" :style="previewStyle" autoplay muted playsinline></video>
                <div v-if="camError" class="cam-prev-msg">{{ camError }}</div>
              </div>
              <p class="cam-prev-info">{{ liveInfo || (camError ? ' ' : '正在打开摄像头…') }}</p>
              <p class="cam-prev-tip">预览就是上播那一层的样子（滤镜 / 旋转 / 翻转 / 变焦都在这上面）。</p>
            </aside>
          </div>
        </section>
      </div>

      <div class="mt-dlg-foot">
        <button class="btn" type="button" @click="resetAll">恢复默认</button>
        <span class="grow"></span>
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn primary" type="button" @click="confirm">{{ isEdit ? '保存' : '添加到画布' }}</button>
      </div>
    </div>
  </div>
</template>
