<script setup>
/* 数字人设置弹窗（2026-12 用户：「数字人设置要参考摄像头设置，能够对数字人处理，比如模糊周边」）。
 *
 * 壳子照 MtCameraDialog：左边竖排分节、右边表单、最右一块实时预览、底栏「恢复默认 / 取消 / 保存」。
 * 只摆真生效的东西（这是这一页的规矩：做不到就写明白，不放假开关）：
 *   基础设置 —— 数字人通道（单选，只列已启用的服务商）/ 直播播报 · 回复播报 /
 *               水平 · 垂直翻转 / 旋转 0~270° / 铺满方式 / 不透明度 / 层级
 *   滤镜设置 —— 和画布、绿幕窗口同一份 filterCssOf（26 套色卡 + 强度 + 画质四轴）
 *   人像处理 —— 人物周边模糊：抠像后把 alpha 羽化（per-layer edgeBlur，0~12px）
 *   绿幕抠图 —— 无 / 绿幕抠图 + 七个参数（口径和视频素材、摄像头完全一致）
 * 预览是 /wall?preview=1&only=dh&layer=1 的 iframe：和上播是同一路流、同一套抠像，
 * 滤镜 / 翻转 / 旋转由这里套在 iframe 上（和画布给取景框套的是同一份 mediaFxStyle 口径）。
 * 改一格就写回画布那一层（700ms 自动保存）；「取消 / × / Esc」把打开时的快照写回去。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  CAMERA_FILTERS, avatarSrcOf, dhChannelsOf, filterCssOf, normalizeRotation,
} from '../lib/canvas.js';
import { api } from '../lib/http';
import { touch } from '../lib/scenes.js';
import { flushSave, state, toast } from '../lib/store.js';
import { setPath } from '../lib/util';
import { raiseLayer } from '../lib/layerMenu.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  /* 画布上那一层（canvas_layout.layers 里的 reactive 对象，就地改，自动保存照旧） */
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close']);

const SECTIONS = [
  { key: 'basic', label: '基础设置' },
  { key: 'filter', label: '滤镜设置' },
  { key: 'person', label: '人像处理' },
  { key: 'chroma', label: '绿幕抠图', dot: true },
];
const section = ref('basic');
const help = ref(false);

const isOpen = computed(() => !!(props.open && props.layer && props.layer.type === 'avatar'));
const title = computed(() => '数字人设置 - ' + (props.sceneName || '场景一'));
const sectionLabel = computed(() => (SECTIONS.find((s) => s.key === section.value) || SECTIONS[0]).label);

/* 改一格就写回配置（v-model 已经改了图层对象，这里只负责触发落库） */
function onChange() {
  touch();
}

/* ───────── 取消 = 把打开时的快照写回去 ─────────
 * 这个弹窗是「边改边预览」的（预览 iframe 说的就是当前配置），所以不能像摄像头那样活在草稿里；
 * 取消时把打开那一刻的值抄回去，再落一次盘，就等于没改过（中途那几次自动保存会被这次覆盖）。 */
const EDIT_KEYS = [
  'dhChannels', 'dhScript', 'dhReply',
  'flipX', 'flipY', 'rotation', 'fit', 'opacity',
  'filterKey', 'filterStrength', 'qBright', 'qContrast', 'qSaturate', 'qWarm',
  'edgeBlur',
  'keyEnabled', 'keyMode', 'keyColor', 'keySimilarity', 'keySmoothness',
  'keyContrast', 'keyBrightness', 'keySpill', 'keyOpacity',
];
let snap = '';
function takeSnapshot() {
  if (!props.layer) return;
  const out = {};
  EDIT_KEYS.forEach((k) => { out[k] = props.layer[k]; });
  snap = JSON.stringify(out);
}
function restoreSnapshot() {
  if (!props.layer || !snap) return;
  const data = JSON.parse(snap);
  EDIT_KEYS.forEach((k) => { if (Object.prototype.hasOwnProperty.call(data, k)) props.layer[k] = data[k]; });
  touch();
}

/* ───────── 数字人通道 ─────────
 * 2026-12-03 用户：「这个是单选」——这一层只走一路，换一家会把「当前使用」一起切过去
 * （窗口按 digital_human.provider 连流，播报音频也按它分发，两边必须是一家）。 */
const providers = ref([]);
const providersLoading = ref(false);
const dhChannels = computed(() => {
  const picked = dhChannelsOf(props.layer);
  if (picked.length) return picked;
  const keys = providers.value.map((p) => p.key);
  const main = String((state.cfg.digital_human && state.cfg.digital_human.provider) || '');
  if (keys.indexOf(main) >= 0) return [main];
  return keys.length ? [keys[0]] : [];
});
const channelLabel = computed(() => {
  const key = dhChannels.value[0] || '';
  const hit = providers.value.find((p) => p.key === key);
  return hit ? hit.label : (key || '跟已启用的通道走');
});

async function loadProviders() {
  if (providersLoading.value) return;
  providersLoading.value = true;
  try {
    const res = await api('GET', '/digital-human');
    const st = (res && res.status) || {};
    const services = (state.cfg.digital_human && state.cfg.digital_human.services) || {};
    const out = [];
    (Array.isArray(st.providers) ? st.providers : []).forEach((p) => {
      const key = String((p && p.key) || '').trim();
      if (!key) return;
      const box = services[key] || {};
      if (!box.enabled) return;
      out.push({ key, label: String(p.label || key) });
    });
    /* 后端还是老版本（不带 providers）时用配置兜底 */
    if (!out.length) {
      Object.keys(services).forEach((k) => {
        if (services[k] && services[k].enabled) out.push({ key: k, label: k });
      });
    }
    providers.value = out;
  } catch (err) {
    providers.value = [];
  } finally {
    providersLoading.value = false;
  }
  normalizeChannel();
}

function currentProvider() {
  return String((state.cfg.digital_human && state.cfg.digital_human.provider) || '');
}
function setCurrentProvider(key) {
  if (!key || currentProvider() === key) return;
  setPath(state.cfg, 'digital_human.provider', key);
}
/* 老配置的多路 / 空数组收敛成一路（空数组以前表示「跟已启用的全部走」） */
function normalizeChannel() {
  const l = props.layer;
  if (!l || l.type !== 'avatar') return;
  const keys = providers.value.map((p) => p.key);
  if (!keys.length) return;
  const stored = dhChannelsOf(l);
  const kept = stored.filter((k) => keys.indexOf(k) >= 0);
  const main = currentProvider();
  const next = kept.indexOf(main) >= 0 ? main : (kept[0] || (keys.indexOf(main) >= 0 ? main : keys[0]));
  if (!next) return;
  if (stored.length === 1 && stored[0] === next && main === next) return;
  l.dhChannels = [next];
  if (main !== next) setCurrentProvider(next);
  onChange();
}
function pickChannel(key) {
  const l = props.layer;
  const k = String(key || '').trim();
  if (!l || !k) return;
  if (dhChannels.value.length === 1 && dhChannels.value[0] === k) return;
  l.dhChannels = [k];
  setCurrentProvider(k);
  onChange();
}

/* 直播播报 / 回复播报（2026-12-03 用户：「增加2个开关组件」）：缺省 true，老配置行为不变 */
function setDhFlag(key, on) {
  if (!props.layer) return;
  props.layer[key] = !!on;
  onChange();
}

/* 翻转 / 旋转 / 铺满 */
function toggleFlip(key) {
  if (!props.layer) return;
  props.layer[key] = !props.layer[key];
  onChange();
}
function setRotate(deg) {
  if (!props.layer) return;
  props.layer.rotation = normalizeRotation(props.layer.rotation) === deg ? 0 : deg;
  onChange();
}
/* 层级：直接改 z（raiseLayer 里已经 touch()） */
function onRaise(dir) {
  if (!props.layer) return;
  raiseLayer(props.layer.id, dir);
}

/* ───────── 滤镜 / 画质（和摄像头、素材同一套色卡与 filterCssOf） ───────── */
const FILTER_GRID = computed(() => CAMERA_FILTERS.filter((f) => !f.legacy && f.key !== 'none'));
function swatchStyle(style) {
  if (!style.c1) return {};
  return { background: 'linear-gradient(135deg, ' + style.c1 + ', ' + style.c2 + ')' };
}
function filterActive(f) {
  return (props.layer && (props.layer.filterKey || 'none')) === f.key;
}
function setFilter(key) {
  if (!props.layer) return;
  props.layer.filterKey = key;
  onChange();
}
function resetQuality() {
  if (!props.layer) return;
  props.layer.qBright = 100;
  props.layer.qContrast = 100;
  props.layer.qSaturate = 100;
  props.layer.qWarm = 0;
  onChange();
}

/* ───────── 人像处理：人物周边模糊 ─────────
 * edgeBlur 是抠像 alpha 的羽化半径（0 = 关，1~12px）：绿幕窗口 keyGreen 里用 featherAlpha 跑，
 * 和全局 video_sync.person_blur 是同一套算法，只是这一层能单独调、调多大。 */
const blurOn = computed(() => Number(props.layer && props.layer.edgeBlur) > 0);
const blurStrength = computed({
  get() {
    const n = Number(props.layer && props.layer.edgeBlur);
    return n > 0 ? n : 3;
  },
  set(v) {
    if (!props.layer) return;
    const n = Math.round(Number(v) || 0);
    props.layer.edgeBlur = Math.max(0, Math.min(12, n));
    onChange();
  },
});
function setBlur(on) {
  if (!props.layer) return;
  props.layer.edgeBlur = on ? (Number(props.layer.edgeBlur) > 0 ? props.layer.edgeBlur : 3) : 0;
  onChange();
}

/* ───────── 绿幕抠图（参数口径和视频素材完全一致） ───────── */
const KEY_DEFAULTS = {
  keyColor: '#00FF00',
  keySimilarity: 400,
  keySmoothness: 400,
  keyContrast: 0,
  keyBrightness: 0,
  keySpill: 100,
  keyOpacity: 255,
};
function setKeyEnabled(on) {
  if (!props.layer) return;
  props.layer.keyEnabled = !!on;
  props.layer.keyMode = on ? 'chroma' : 'none';
  onChange();
}
function resetKey() {
  if (!props.layer) return;
  Object.assign(props.layer, KEY_DEFAULTS);
  onChange();
}

/* ───────── 预览：和上播同一路 /wall 取景框 ───────── */
const previewSrc = computed(() => {
  if (!isOpen.value) return '';
  return avatarSrcOf(props.layer, dhChannels.value[0] || '');
});
/* 预览 iframe 连不上 / 正在连时要有句话（2026-12-23 用户：设置弹窗里没有数字人预览，
   只剩一块空白）。子页面会 postMessage dh-preview-ready / dh-preview-error；
   只认**这个 iframe** 发来的消息（画布上还有一个取景框 iframe，别串了）。 */
const previewEl = ref(null);
const previewState = ref('loading'); // loading | ready | error
const previewError = ref('');
function onPreviewMessage(e) {
  if (!e || e.origin !== window.location.origin) return;
  if (!previewEl.value || e.source !== previewEl.value.contentWindow) return;
  const d = e.data || {};
  if (d.type === 'dh-preview-ready') {
    previewState.value = 'ready';
    previewError.value = '';
  } else if (d.type === 'dh-preview-error') {
    previewError.value = String(d.error || '');
    previewState.value = previewError.value ? 'error' : 'loading';
  }
}
function resetPreviewState() {
  previewState.value = 'loading';
  previewError.value = '';
}
watch(previewSrc, resetPreviewState);
/* 滤镜 / 翻转 / 旋转套在 iframe 上（和画布给取景框套的是同一份口径；抠像与羽化在 /wall 里） */
const previewStyle = computed(() => {
  const l = props.layer;
  if (!l) return {};
  const st = {};
  const rot = normalizeRotation(l.rotation);
  const fx = l.flipX ? -1 : 1;
  const fy = l.flipY ? -1 : 1;
  const parts = [];
  if (rot) parts.push('rotate(' + rot + 'deg)');
  if (fx !== 1 || fy !== 1) parts.push('scale(' + fx + ',' + fy + ')');
  if (parts.length) st.transform = parts.join(' ');
  const f = filterCssOf(l);
  if (f) st.filter = f;
  return st;
});

/* ───────── 打开 / 关闭 ───────── */
function resetAll() {
  const l = props.layer;
  if (!l) return;
  Object.assign(l, {
    flipX: false, flipY: false, rotation: 0, fit: 'contain', opacity: 1,
    filterKey: 'none', filterStrength: 100,
    qBright: 100, qContrast: 100, qSaturate: 100, qWarm: 0,
    edgeBlur: 0,
    keyEnabled: true, keyMode: 'chroma', ...KEY_DEFAULTS,
  });
  onChange();
  toast('已恢复默认（通道 / 播报开关 / 位置没动）', 'ok');
}

async function onSave() {
  if (!props.layer) return;
  touch();
  try {
    await flushSave();
    toast('数字人设置已保存', 'ok');
  } catch (err) {
    toast('保存失败：' + (err && err.message ? err.message : err), 'err');
  }
  emit('close');
}

function onCancel() {
  restoreSnapshot();
  flushSave().catch(() => { /* 失败由 store 统一提示 */ });
  emit('close');
}

function onKey(e) {
  if (e.key === 'Escape' && isOpen.value) onCancel();
}
onMounted(() => {
  window.addEventListener('keydown', onKey);
  window.addEventListener('message', onPreviewMessage);
});
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey);
  window.removeEventListener('message', onPreviewMessage);
});

/* 只在「打开」或「换了一层」时重置分节 / 拍快照：
   注意别直接用 [props.open, props.layer.id] 这种数组——每次保存回包都会把 state.cfg 换成新对象，
   图层对象换了但 id 没变，数组每次都不同，watch 会误判成「又打开了」，分节被弹回基础设置、
   快照也被重拍（「取消」就退不回打开时的样子了）。拼成字符串按值比较。 */
watch(
  () => (props.open ? '1' : '0') + '|' + String((props.layer && props.layer.id) || ''),
  (key) => {
    if (!props.open) return;
    section.value = 'basic';
    help.value = false;
    resetPreviewState();
    takeSnapshot();
    loadProviders();
  },
  { immediate: true }
);
</script>

<template>
  <div v-if="isOpen" class="mt-mask">
    <div class="mt-dlg mt-cam-dlg mt-avdlg" role="dialog" :aria-label="title">
      <div class="mt-dlg-head">
        <div class="t">{{ title }}</div>
        <span class="grow"></span>
        <button class="cam-hbtn" type="button" :class="{ on: help }" title="这个弹窗里哪些是真生效的" @click="help = !help">?</button>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="onCancel">×</button>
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
            <i v-if="s.dot && layer && !layer.keyEnabled" class="dot" title="绿幕抠图还没开"></i>
          </button>
        </nav>

        <section class="cam-main">
          <header class="cam-sec-head">
            <span class="t">{{ sectionLabel }}</span>
          </header>

          <div class="cam-cols">
            <div class="cam-form">
              <!-- ── 基础设置 ── -->
              <template v-if="section === 'basic'">
                <div class="insp-row">
                  <span class="k">数字人通道</span>
                  <span class="avd-chs">
                    <label v-for="p in providers" :key="p.key" class="chk">
                      <input
                        type="radio"
                        name="mt-avd-channel"
                        :value="p.key"
                        :checked="dhChannels[0] === p.key"
                        @change="pickChannel(p.key)"
                      />{{ p.label }}
                    </label>
                    <span v-if="!providers.length" class="avd-empty">{{
                      providersLoading ? '正在读取已启用的数字人…' : '还没有启用的数字人：先去「设置 › 数字人管理」打开「启用服务商」'
                    }}</span>
                  </span>
                </div>
                <p class="insp-note">单选：这一层的画面只走选中的那一家，播报声音也从它出；换一家会把「当前使用」一起切过去。</p>

                <div class="ly-sec">播报</div>
                <div class="insp-row">
                  <span class="k">直播播报</span>
                  <label class="chk">
                    <input type="checkbox" :checked="layer.dhScript !== false" @change="setDhFlag('dhScript', $event.target.checked)" />
                    实时话术播报时出数字人
                  </label>
                </div>
                <div class="insp-row">
                  <span class="k">回复播报</span>
                  <label class="chk">
                    <input type="checkbox" :checked="layer.dhReply !== false" @change="setDhFlag('dhReply', $event.target.checked)" />
                    关键词 / 礼物 / AI 回复时出数字人
                  </label>
                </div>
                <p class="insp-note">两个都不开：队列播报一律不交给数字人（本机扬声器出声、画面里不出人）；队列空闲时这一层仍照常显示。</p>

                <div class="ly-sec">镜头方向</div>
                <div class="cam-btns">
                  <button type="button" class="cam-btn" :class="{ on: layer.flipX }" title="左右翻转画面（等于照镜子）" @click="toggleFlip('flipX')">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M9 7 4 12l5 5z"/><path d="M15 7l5 5-5 5z"/></svg>
                    水平翻转
                  </button>
                  <button type="button" class="cam-btn" :class="{ on: layer.flipY }" title="上下翻转画面" @click="toggleFlip('flipY')">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h18"/><path d="M7 9 12 4l5 5z"/><path d="M7 15l5 5 5-5z"/></svg>
                    垂直翻转
                  </button>
                </div>

                <div class="insp-row">
                  <span class="k">旋转角度</span>
                  <div class="seg">
                    <button
                      v-for="deg in [0, 90, 180, 270]"
                      :key="deg"
                      type="button"
                      :class="{ on: normalizeRotation(layer.rotation) === deg }"
                      @click="setRotate(deg)"
                    >{{ deg }}°</button>
                  </div>
                </div>

                <div class="insp-row">
                  <span class="k">铺满方式</span>
                  <select v-model="layer.fit" @change="onChange">
                    <option value="contain">留边完整显示</option>
                    <option value="cover">裁剪铺满</option>
                  </select>
                </div>

                <div class="ly-sec">图层</div>
                <div class="insp-row">
                  <span class="k">不透明度</span>
                  <input v-model.number="layer.opacity" type="range" min="0.1" max="1" step="0.05" @input="onChange" />
                  <span class="val">{{ Math.round(Number(layer.opacity || 1) * 100) }}%</span>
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
                <p class="insp-note">不透明度、翻转、旋转、铺满方式都实时生效（画布与绿幕窗口同一份配置）；层级按钮点一下立刻动。</p>
              </template>

              <!-- ── 滤镜设置 ── -->
              <template v-else-if="section === 'filter'">
                <div class="cam-swatch-grid">
                  <button type="button" class="cam-swatch" :class="{ on: filterActive({ key: 'none' }) }" @click="setFilter('none')">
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
                    @click="setFilter(f.key)"
                  >
                    <span class="dot" :style="swatchStyle(f)"></span>
                    <span class="lb">{{ f.label }}</span>
                  </button>
                </div>
                <div class="insp-row">
                  <span class="k">强度</span>
                  <input
                    v-model.number="layer.filterStrength"
                    type="range"
                    min="0"
                    max="100"
                    step="1"
                    :disabled="(layer.filterKey || 'none') === 'none'"
                    @input="onChange"
                  />
                  <span class="val">{{ layer.filterStrength }}%</span>
                </div>

                <div class="ly-sec">画质</div>
                <div class="insp-row">
                  <span class="k">亮度</span>
                  <input v-model.number="layer.qBright" type="range" min="40" max="200" step="1" @input="onChange" />
                  <span class="val">{{ layer.qBright }}%</span>
                </div>
                <div class="insp-row">
                  <span class="k">对比度</span>
                  <input v-model.number="layer.qContrast" type="range" min="40" max="200" step="1" @input="onChange" />
                  <span class="val">{{ layer.qContrast }}%</span>
                </div>
                <div class="insp-row">
                  <span class="k">饱和度</span>
                  <input v-model.number="layer.qSaturate" type="range" min="0" max="200" step="1" @input="onChange" />
                  <span class="val">{{ layer.qSaturate }}%</span>
                </div>
                <div class="insp-row">
                  <span class="k">色温</span>
                  <input v-model.number="layer.qWarm" type="range" min="-100" max="100" step="1" @input="onChange" />
                  <span class="val">{{ layer.qWarm > 0 ? '暖 ' + layer.qWarm : layer.qWarm < 0 ? '冷 ' + -layer.qWarm : '中性' }}</span>
                </div>
                <div class="insp-btns">
                  <button type="button" class="mini" @click="resetQuality">画质复位</button>
                </div>
                <p class="insp-note">
                  这 26 套是按直播伴侣的滤镜名做的，实现是 CSS 色彩矩阵（亮度 / 对比 / 饱和 / 棕褐 / 色相 / 灰度），
                  不是它那批调好的 LUT 图；强度和画质四轴与画布、绿幕窗口走同一份 filterCssOf，两边不会对不上。
                </p>
              </template>

              <!-- ── 人像处理 ── -->
              <template v-else-if="section === 'person'">
                <div class="insp-row">
                  <span class="k">周边模糊</span>
                  <label class="chk">
                    <input type="checkbox" :checked="blurOn" @change="setBlur($event.target.checked)" />
                    抠像后把人物边缘做羽化
                  </label>
                </div>
                <div class="insp-row">
                  <span class="k">模糊强度</span>
                  <input
                    type="range"
                    min="0"
                    max="12"
                    step="1"
                    :value="blurStrength"
                    :disabled="!blurOn"
                    @input="blurStrength = $event.target.value"
                  />
                  <span class="val">{{ blurOn ? blurStrength + ' px' : '关' }}</span>
                </div>
                <p class="insp-note">
                  羽化的是抠像后的 alpha 通道：人物边缘那一圈做成半透明渐变，头发丝 / 肩膀的毛边和背景过渡得更自然，
                  不是把整块画面做虚化。绿幕窗口每帧按这个半径跑一次盒式模糊（featherAlpha），和全局的
                  「人物周边模糊」是同一套算法，只是这一层可以单独调、调多大。
                </p>
                <p v-if="layer && !layer.keyEnabled" class="insp-note">
                  现在抠像是「无」：边缘羽化没有可作用的对象，先到左边「绿幕抠图」里切成「绿幕抠图」。
                </p>
              </template>

              <!-- ── 绿幕抠图 ── -->
              <template v-else-if="section === 'chroma'">
                <div class="insp-row">
                  <span class="k">抠像</span>
                  <label class="chk"><input type="radio" name="mt-avd-key" :checked="!layer.keyEnabled" @change="setKeyEnabled(false)" />无</label>
                  <label class="chk"><input type="radio" name="mt-avd-key" :checked="!!layer.keyEnabled" @change="setKeyEnabled(true)" />绿幕抠图</label>
                </div>
                <template v-if="layer.keyEnabled">
                  <div class="insp-row">
                    <span class="k">颜色</span>
                    <input v-model="layer.keyColor" type="color" @input="onChange" />
                    <span class="v mono">{{ layer.keyColor }}</span>
                    <span class="grow"></span>
                    <button class="mini" type="button" title="把抠像参数恢复成默认值" @click="resetKey">⟲ 重置效果</button>
                  </div>
                  <div class="insp-row">
                    <span class="k">相似度</span>
                    <input v-model.number="layer.keySimilarity" type="range" min="0" max="1000" step="10" @input="onChange" />
                    <span class="val">{{ layer.keySimilarity }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">平滑度</span>
                    <input v-model.number="layer.keySmoothness" type="range" min="0" max="1000" step="10" @input="onChange" />
                    <span class="val">{{ layer.keySmoothness }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">对比度</span>
                    <input v-model.number="layer.keyContrast" type="range" min="-100" max="100" step="1" @input="onChange" />
                    <span class="val">{{ layer.keyContrast }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">亮度</span>
                    <input v-model.number="layer.keyBrightness" type="range" min="-100" max="100" step="1" @input="onChange" />
                    <span class="val">{{ layer.keyBrightness }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">溢出比</span>
                    <input v-model.number="layer.keySpill" type="range" min="0" max="200" step="1" @input="onChange" />
                    <span class="val">{{ layer.keySpill }}</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">透明度</span>
                    <input
                      v-model.number="layer.keyOpacity"
                      type="range"
                      min="1"
                      max="255"
                      step="1"
                      title="整体不透明度：255 = 完全不透明；调小是让整条画面变半透明，不是抠背景"
                      @input="onChange"
                    />
                    <span class="val">{{ layer.keyOpacity }}</span>
                  </div>
                  <p class="insp-note">
                    抠的是数字人实时流的底色：和「颜色」足够接近的像素被抠成透明，露出后面的画布图层；
                    相似度管判多宽，平滑度管过渡，对比度 / 亮度管抠像后的画面，溢出比把残留在人身上的绿色压掉。
                    实景形象 / 服务商已经给了透明底时选「无」。
                  </p>
                </template>
                <p v-else class="insp-note">没开抠像：画面上就是服务商直出的原画（实景 / 自带透明底的形象用这一档）。</p>
              </template>

              <p v-if="help" class="insp-note cam-help">
                真生效：数字人通道、直播 / 回复播报开关、水平 / 垂直翻转、旋转、铺满方式、不透明度、层级、
                滤镜与画质、人物周边模糊（per-layer 边缘羽化）、绿幕抠图七参数。
                做不到：人像分割（前景抠图，要模型）、美颜 / 美型 / 美妆（要人脸关键点），这里不摆假开关。
              </p>
            </div>

            <aside class="cam-side">
              <div class="cam-prev">
                <iframe
                  v-if="previewSrc"
                  ref="previewEl"
                  :key="previewSrc"
                  class="avd-prev"
                  :src="previewSrc"
                  :style="previewStyle"
                  title="数字人实时画面预览"
                  scrolling="no"
                  frameborder="0"
                ></iframe>
                <div v-if="previewSrc && previewState !== 'ready'" class="cam-prev-msg" aria-live="polite">{{
                  previewState === 'error' ? (previewError || '数字人预览不可用') : '数字人连接中…'
                }}</div>
                <div v-if="!providers.length" class="cam-prev-msg">{{
                  providersLoading ? '正在读取已启用的数字人…' : '还没有启用的数字人：先去「设置 › 数字人管理」打开「启用服务商」'
                }}</div>
              </div>
              <p class="cam-prev-info">通道：{{ channelLabel }}</p>
              <p class="cam-prev-tip">预览就是上播那一层：抠像 / 周边模糊 / 滤镜 / 翻转都在这上面；改完 1~3 秒生效。</p>
            </aside>
          </div>
        </section>
      </div>

      <div class="mt-dlg-foot">
        <button class="btn" type="button" @click="resetAll">恢复默认</button>
        <span class="grow"></span>
        <button class="btn" type="button" @click="onCancel">取消</button>
        <button class="btn primary" type="button" @click="onSave">保存</button>
      </div>
    </div>
  </div>
</template>
