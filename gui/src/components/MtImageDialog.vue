<script setup>
/* 图片素材设置弹窗（2026-12 用户：「添加图片素材，设置时要参考视频设置，也有基本设置 / 滤镜设置 / 绿幕抠图」）。
 *
 * 和 MtVideoDialog / MtCameraDialog / MtAvatarDialog 同一张壳：左边竖排分节、右边表单、最右预览、
 * 底栏恢复默认 / 取消 / 保存。图片是静态的，只摆真生效的：
 *   基础设置 —— 文件地址 / 铺满方式 / 不透明度 / 层级 / 位置（没有播放、音频：图片不会动也不会出声）
 *   滤镜设置 —— 26 套色卡 + 强度 + 画质四轴（和画布、绿幕窗口同一份 filterCssOf）
 *   绿幕抠图 —— 无 / 绿幕抠图 + 颜色 + 七个参数（和视频 / 摄像头 / 数字人同一套口径）
 * 预览就是这张图；抠像开着时画到 canvas 上（drawKeyImage，和视频帧共用同一份像素算法）。
 * 改一格直接写回图层（700ms 自动保存）；「取消 / × / Esc」把打开时的快照写回去。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  CAMERA_FILTERS, filterCssOf, mediaUrl, normalizeRotation,
} from '../lib/canvas.js';
import { drawKeyImage } from '../lib/keying.js';
import { touch } from '../lib/scenes.js';
import { flushSave, toast } from '../lib/store.js';
import { raiseLayer } from '../lib/layerMenu.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close']);

const SECTIONS = [
  { key: 'basic', label: '基础设置' },
  { key: 'filter', label: '滤镜设置' },
  { key: 'chroma', label: '绿幕抠图', dot: true },
];
const section = ref('basic');
const help = ref(false);

const isOpen = computed(() => !!(props.open && props.layer && props.layer.type === 'image'));
const title = computed(() => '图片设置 - ' + (props.sceneName || '场景一'));
const sectionLabel = computed(() => (SECTIONS.find((s) => s.key === section.value) || SECTIONS[0]).label);

function onChange() {
  touch();
}

/* ───────── 取消 = 打开时的快照写回去（同视频 / 数字人设置弹窗）───────── */
const EDIT_KEYS = [
  'fit', 'opacity',
  'filterKey', 'filterStrength', 'qBright', 'qContrast', 'qSaturate', 'qWarm',
  'keyEnabled', 'keyMode', 'keyColor', 'keySimilarity', 'keySmoothness',
  'keyContrast', 'keyBrightness', 'keySpill', 'keyOpacity', 'keyDetail',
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

/* 层级：直接改 z（raiseLayer 里已经 touch()） */
function onRaise(dir) {
  if (!props.layer) return;
  raiseLayer(props.layer.id, dir);
}

/* ───────── 滤镜 / 画质 ───────── */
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
  const l = props.layer;
  if (!l) return;
  l.qBright = 100;
  l.qContrast = 100;
  l.qSaturate = 100;
  l.qWarm = 0;
  onChange();
}

/* ───────── 绿幕抠图 ───────── */
const KEY_MODES = [
  { value: 'none', label: '无' },
  { value: 'foreground', label: '前景抠图', soon: true },
  { value: 'chroma', label: '绿幕抠图' },
];
const KEY_DEFAULTS = {
  keyColor: '#00FF00',
  keySimilarity: 400,
  keySmoothness: 400,
  keyContrast: 0,
  keyBrightness: 0,
  keySpill: 100,
  keyOpacity: 255,
};
const keyMode = computed(() => {
  const l = props.layer || {};
  if (l.keyMode === 'chroma') return 'chroma';
  if (l.keyMode === 'pro') return 'chroma';   // 图片没有空场景可采，高级模式按普通抠像显示
  return l.keyEnabled ? 'chroma' : 'none';
});
function keyModeSet(mode) {
  const l = props.layer;
  if (!l || mode === 'foreground') return;
  l.keyMode = mode === 'chroma' ? 'chroma' : 'none';
  l.keyEnabled = mode === 'chroma';
  onChange();
}
function resetKey() {
  if (!props.layer) return;
  Object.assign(props.layer, KEY_DEFAULTS);
  onChange();
}

/* ───────── 预览：这张图（抠像时画在 canvas 上）───────── */
const imgEl = ref(null);
const canvasEl = ref(null);
const meta = ref({ w: 0, h: 0 });

function previewStyle() {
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
}

function drawFrame() {
  const l = props.layer;
  const img = imgEl.value;
  if (!l || !img || !l.keyEnabled) return;   // 没开抠像时直接看 <img>，不用画 canvas
  const c = canvasEl.value;
  if (!c) return;
  /* 预览盒子固定 208 见方：按 contain 铺进去（和 /wall 的取景框同一个观感） */
  drawKeyImage(l, c, img, 208, 208);
}

function onImgLoad() {
  const img = imgEl.value;
  if (!img) return;
  meta.value = { w: img.naturalWidth || 0, h: img.naturalHeight || 0 };
  nextTick(drawFrame);
}

/* 抠像参数 / 铺满方式一变就重画这张图 */
const keySig = computed(() => {
  const l = props.layer || {};
  return [l.keyEnabled, l.fit, l.keyColor, l.keySimilarity, l.keySmoothness,
    l.keyContrast, l.keyBrightness, l.keySpill, l.keyOpacity, l.keyDetail].join('|');
});
watch(keySig, () => nextTick(drawFrame));

/* ───────── 恢复默认 / 保存 / 取消 ───────── */
function resetAll() {
  const l = props.layer;
  if (!l) return;
  Object.assign(l, {
    fit: 'contain', opacity: 1,
    filterKey: 'none', filterStrength: 100,
    qBright: 100, qContrast: 100, qSaturate: 100, qWarm: 0,
    keyEnabled: false, keyMode: 'none', ...KEY_DEFAULTS,
  });
  onChange();
  toast('已恢复默认（文件 / 位置没动）', 'ok');
}

async function onSave() {
  if (!props.layer) return;
  touch();
  try {
    await flushSave();
    toast('图片设置已保存', 'ok');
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
onMounted(() => window.addEventListener('keydown', onKey));
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));

watch(
  () => (props.open ? '1' : '0') + '|' + String((props.layer && props.layer.id) || ''),
  () => {
    if (!props.open) return;
    section.value = 'basic';
    help.value = false;
    takeSnapshot();
    /* 图片可能是缓存里的，@load 不一定再触发：打开时按当前元素补一次 */
    nextTick(() => {
      if (imgEl.value && imgEl.value.complete) onImgLoad();
      else nextTick(drawFrame);
    });
  },
  { immediate: true }
);
</script>

<template>
  <div v-if="isOpen" class="mt-mask">
    <div class="mt-dlg mt-cam-dlg mt-vddlg mt-imgdlg" role="dialog" :aria-label="title">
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
                  <span class="k">文件地址</span>
                  <input class="mono" type="text" :value="layer.src || '（还没有选素材）'" readonly :title="layer.src || ''" />
                </div>

                <div class="ly-sec">画面</div>
                <div class="insp-row">
                  <span class="k">铺满方式</span>
                  <select v-model="layer.fit" @change="onChange">
                    <option value="contain">留边完整显示</option>
                    <option value="cover">裁剪铺满</option>
                  </select>
                </div>
                <p class="insp-note">图片是静态的：没有播放 / 音频设置；滤镜和绿幕抠图在左边两节里调。</p>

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
                <div class="insp-row">
                  <span class="k">位置</span>
                  <span class="val mono">{{ Math.round(layer.x) }}%, {{ Math.round(layer.y) }}% · {{ Math.round(layer.w) }}×{{ Math.round(layer.h) }}</span>
                </div>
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
                  这 26 套是按直播伴侣的滤镜名做的，实现是 CSS 色彩矩阵；强度和画质四轴与画布、绿幕窗口
                  走同一份 filterCssOf，改完预览 / 画布 / 上播窗口是同一个色调。
                </p>
              </template>

              <!-- ── 绿幕抠图 ── -->
              <template v-else-if="section === 'chroma'">
                <div class="cam-radios">
                  <label
                    v-for="m in KEY_MODES"
                    :key="m.value"
                    class="cam-radio"
                    :class="{ on: keyMode === m.value, off: m.soon }"
                  >
                    <input
                      type="radio"
                      name="mt-img-key-mode"
                      :value="m.value"
                      :checked="keyMode === m.value"
                      :disabled="m.soon"
                      @change="keyModeSet(m.value)"
                    />
                    <i class="dot"></i>
                    <span class="lb">{{ m.label }}</span>
                    <span v-if="m.soon" class="cam-soon-badge">需人像分割</span>
                  </label>
                </div>
                <template v-if="keyMode === 'chroma'">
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
                      title="整体不透明度：255 = 完全不透明；调小是让整张图变半透明，不是抠背景"
                      @input="onChange"
                    />
                    <span class="val">{{ layer.keyOpacity }}</span>
                  </div>
                  <p class="insp-note">
                    抠的是图片的底色：和「颜色」足够接近的像素被抠成透明，露出后面的画布图层。参数口径与视频 /
                    摄像头 / 数字人完全一致；预览里开着抠像时，右上方看到的就是抠完之后的样子。
                  </p>
                </template>
                <template v-else>
                  <p class="insp-note">没开抠像：画面上就是这张图的原样（自带透明底的 PNG / 不需要去底的图用这一档）。</p>
                </template>
                <p class="insp-note">「前景抠图」要把人从背景里分割出来（人像分割模型），浏览器里没有这个能力，所以置灰不摆假开关。</p>
              </template>

              <p v-if="help" class="insp-note cam-help">
                真生效：铺满方式 / 不透明度 / 层级、滤镜与画质、绿幕抠图七参数。
                做不到：前景抠图（人像分割）；图片是静态的，没有播放 / 音量设置。
              </p>
            </div>

            <aside class="cam-side">
              <div class="cam-prev">
                <img
                  ref="imgEl"
                  class="vd-media"
                  :src="mediaUrl(layer)"
                  :style="[previewStyle(), { visibility: layer.keyEnabled ? 'hidden' : 'visible' }]"
                  alt=""
                  draggable="false"
                  @load="onImgLoad"
                />
                <canvas v-if="layer.keyEnabled" ref="canvasEl" class="vd-key" :style="previewStyle()"></canvas>
              </div>
              <p class="cam-prev-info">{{ meta.w && meta.h ? meta.w + '×' + meta.h : '读取中…' }}</p>
              <p class="cam-prev-tip">
                预览就是画布上这张图；抠像开着时画在透明底上，滤镜 / 翻转 / 旋转都在这上面。
              </p>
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
