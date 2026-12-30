<script setup>
/* 图像幻灯片设置（2026-12 用户：「幻灯片素材弹窗，左侧菜单去掉，右侧页面内容仅保留图片列表」）。
 *
 * 单页、没有左侧分节：
 *   顶部工具栏 —— 添加文件 / 选择文件夹 / 清空、张数，以及全局项（幻灯片模式 / 循环播放）
 *   左边 —— 图片卡片列表（缩略图 + 标题），点一张选中；
 *   右边 —— 预览（始终完整显示）+ 这一张的标题 / 轮播 / 转场 / 速度 / 更改 / 上移下移 / 删除。
 * 壳子仍是视频 / 图片设置那张（.mt-cam-dlg，880×620）。
 * 图片本体走 /api/video/background 存进素材库（data/视频/背景），图层里只记相对路径；
 * 每张自己的参数存在 slideItems，画布预览和绿幕窗口都按行播。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import {
  MAX_SLIDES,
  SLIDE_MAX_BYTES,
  SLIDE_TRANS,
  filterCssOf,
  normalizeRotation,
  normalizeSlideFields,
  slideItemsOf,
  slideTitleOf,
} from '../lib/canvas.js';
import { uploadImage } from '../lib/media.js';
import { imagePreviewOf } from '../lib/previewCache.js';
import SlideTransSelect from './SlideTransSelect.vue';
import UiIcon from './UiIcon.vue';

const props = defineProps({
  open: { type: Boolean, default: false },
  /* create = 从「添加素材 → 图像幻灯片」进来；edit = 素材行「⋯ › 设置」改已有幻灯片 */
  mode: { type: String, default: 'create' },
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close', 'apply']);

const IMG_EXT = ['jpg', 'jpeg', 'png', 'bmp'];
/* 新加第一张时的默认参数（后面几张沿用上一张，不用每张重选） */
const DEFAULT_INTERVAL = 5;
const DEFAULT_TRANS = 'fade';
const DEFAULT_SPEED = 500;

const items = ref([]);
const slideMode = ref('auto');
const slideLoop = ref(true);
const busy = ref(0);
const tip = ref('');
const activeIndex = ref(0);
/* 预览：按轮播顺序在右侧快速预演（每张最多等 3 秒），点按钮开 / 关 */
const previewing = ref(false);
let previewTimer = 0;

const isEdit = computed(() => props.mode === 'edit');
const canSave = computed(() => items.value.length > 0 || isEdit.value);
const title = computed(() => '图像幻灯片设置 - ' + (props.sceneName || '场景一'));
const activeItem = computed(() => items.value[activeIndex.value] || items.value[0] || null);

function thumb(rel) {
  /* 本次会话刚上传/刚加上来的图用本地预览（见 lib/previewCache.js），不用等接口再取 */
  return imagePreviewOf(String(rel || '')) || ('/api/video/wall/background?name=' + encodeURIComponent(rel));
}
function errText(err) {
  return err && err.message ? err.message : String(err);
}

function load() {
  const l = props.layer;
  const raw = l ? slideItemsOf(l) : [];
  items.value = (Array.isArray(raw) ? raw : []).slice(0, MAX_SLIDES).map((it) => ({
    src: it.src,
    title: it.title,
    interval: it.interval,
    trans: it.trans,
    speed: it.speed,
  }));
  slideMode.value = l && l.slideMode === 'manual' ? 'manual' : 'auto';
  slideLoop.value = !(l && l.slideLoop === false);
  activeIndex.value = 0;
  tip.value = '';
  busy.value = 0;
  stopPreview();
}

watch(() => [props.open, props.layer && props.layer.id], () => { if (props.open) load(); }, { immediate: true });

function close() {
  stopPreview();
  emit('close');
}

function onKey(ev) {
  if (!props.open) return;
  if (ev && ev.key === 'Escape') close();
}
window.addEventListener('keydown', onKey);
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey);
  stopPreview();
});

/* 数值兜底：手填 0 / 空 / 9999 时当场纠正，和 normalizeSlideFields 的上限一致 */
function clampInt(value, low, high, fallback) {
  const n = Math.round(Number(value));
  if (!Number.isFinite(n)) return fallback;
  return Math.min(high, Math.max(low, n));
}
function fixItem(it) {
  if (!it) return;
  it.interval = clampInt(it.interval, 1, 600, DEFAULT_INTERVAL);
  it.speed = clampInt(it.speed, 0, 3000, DEFAULT_SPEED);
}

/* 一张一张传：后端接口是单个文件，串行才拿得到每张的相对路径，也方便逐张报错 */
async function addMany(files) {
  const arr = Array.from(files || []);
  if (!arr.length) return;
  const skipped = [];
  let ok = 0;
  for (let i = 0; i < arr.length; i += 1) {
    const f = arr[i];
    if (items.value.length >= MAX_SLIDES) {
      skipped.push('最多 ' + MAX_SLIDES + ' 张，多出来的没有加');
      break;
    }
    const ext = String(f.name || '').split('.').pop().toLowerCase();
    const isImg = IMG_EXT.includes(ext) || /^image\/(jpeg|png|bmp)$/.test(String(f.type || ''));
    if (!isImg) {
      skipped.push(String(f.name || '') + ' 不是 jpg / jpeg / png / bmp');
      continue;
    }
    if (Number(f.size) > SLIDE_MAX_BYTES) {
      skipped.push(String(f.name || '') + ' 超过 10M');
      continue;
    }
    busy.value += 1;
    try {
      const saved = await uploadImage(f);
      if (saved && saved.rel) {
        const last = items.value[items.value.length - 1];
        items.value.push({
          src: saved.rel,
          title: slideTitleOf(saved.rel),
          interval: last ? last.interval : DEFAULT_INTERVAL,
          trans: last ? last.trans : DEFAULT_TRANS,
          speed: last ? last.speed : DEFAULT_SPEED,
        });
        if (items.value.length === 1) activeIndex.value = 0;
        ok += 1;
      }
    } catch (err) {
      skipped.push(String(f.name || '') + ' 上传失败：' + errText(err));
    } finally {
      busy.value -= 1;
    }
  }
  if (skipped.length) {
    tip.value = '加了 ' + ok + ' 张；没加的：' + skipped.slice(0, 4).join('；')
      + (skipped.length > 4 ? ' 等 ' + skipped.length + ' 项' : '');
  } else if (ok) {
    tip.value = '已加入 ' + ok + ' 张图片（存到素材库 视频/背景 里，别的素材也能用）';
  }
}

async function onAddFiles(ev) {
  const el = ev.target;
  await addMany(el.files);
  el.value = '';
}

/* 选文件夹：webkitdirectory 会把子目录里的文件也一起带进来，这里只挑图片，其它静默跳过 */
async function onAddFolder(ev) {
  const el = ev.target;
  const files = Array.from(el.files || []).filter((f) =>
    IMG_EXT.includes(String(f.name || '').split('.').pop().toLowerCase()));
  if (!files.length) {
    tip.value = '这个文件夹里没有 jpg / jpeg / png / bmp 图片';
    el.value = '';
    return;
  }
  await addMany(files);
  el.value = '';
}

function clearAll() {
  if (!items.value.length) return;
  stopPreview();
  const n = items.value.length;
  items.value = [];
  activeIndex.value = 0;
  tip.value = '已清空 ' + n + ' 张（点「取消」还能退回去）';
}

function removeAt(i) {
  if (i < 0 || i >= items.value.length) return;
  stopPreview();
  items.value.splice(i, 1);
  if (activeIndex.value >= items.value.length) activeIndex.value = Math.max(0, items.value.length - 1);
  tip.value = '已删除 1 张';
}

/* 换掉某一张：保留这一张的轮播 / 转场 / 速度，只换图片和标题 */
async function onReplace(i, ev) {
  stopPreview();
  const el = ev && ev.target;
  const f = el && el.files ? el.files[0] : null;
  if (el) el.value = '';
  if (!f || i < 0 || i >= items.value.length) return;
  const ext = String(f.name || '').split('.').pop().toLowerCase();
  if (!IMG_EXT.includes(ext) && !/^image\/(jpeg|png|bmp)$/.test(String(f.type || ''))) {
    tip.value = String(f.name || '') + ' 不是 jpg / jpeg / png / bmp';
    return;
  }
  if (Number(f.size) > SLIDE_MAX_BYTES) {
    tip.value = String(f.name || '') + ' 超过 10M';
    return;
  }
  busy.value += 1;
  try {
    const saved = await uploadImage(f);
    if (saved && saved.rel) {
      const it = items.value[i];
      it.src = saved.rel;
      it.title = slideTitleOf(saved.rel);
      activeIndex.value = i;
      tip.value = '第 ' + (i + 1) + ' 张已换成 ' + slideTitleOf(saved.rel);
    }
  } catch (err) {
    tip.value = '更换失败：' + errText(err);
  } finally {
    busy.value -= 1;
  }
}

function move(i, dir) {
  const j = i + dir;
  if (i < 0 || j < 0 || j >= items.value.length) return;
  const row = items.value[i];
  items.value.splice(i, 1);
  items.value.splice(j, 0, row);
  activeIndex.value = j;
}

/* ───────── 预览：右侧按轮播顺序预演 ───────── */
function stopPreview() {
  previewing.value = false;
  if (previewTimer) {
    window.clearTimeout(previewTimer);
    previewTimer = 0;
  }
}

function previewGapMs(item) {
  /* 预览是「看效果」，不是真播：60 秒一张的配置也最多等 3 秒，不然按钮像没反应 */
  const sec = Math.max(1, Number(item && item.interval) || 5);
  return Math.min(sec, 3) * 1000;
}

function previewStep() {
  if (!previewing.value) return;
  const n = items.value.length;
  if (n < 2) { stopPreview(); return; }
  const cur = items.value[activeIndex.value] || {};
  previewTimer = window.setTimeout(() => {
    previewTimer = 0;
    if (!previewing.value) return;
    const next = activeIndex.value + 1;
    if (next >= n) {
      if (slideLoop.value === false) { stopPreview(); return; }
      activeIndex.value = 0;
    } else {
      activeIndex.value = next;
    }
    previewStep();
  }, previewGapMs(cur));
}

function togglePreview() {
  if (previewing.value) { stopPreview(); return; }
  if (!items.value.length) return;
  previewing.value = true;
  previewStep();
}

/* 点卡片 = 停止预览并选中这一张（预览会把选中项往下翻，编辑时别被带着跑） */
function selectCard(i) {
  stopPreview();
  activeIndex.value = i;
}

/* 预览时给图片挂上「这一张自己的转场」：animationName 直接用 keyframes 名（和画布同一套） */
const previewAnimStyle = computed(() => {
  if (!previewing.value) return {};
  const item = items.value[activeIndex.value];
  if (!item) return {};
  const t = SLIDE_TRANS.find((x) => x.key === (item.trans || 'fade'));
  if (!t || !t.cls) return {};
  return {
    animationName: t.cls,
    animationDuration: Math.max(80, Number(item.speed) || 500) + 'ms',
    animationTimingFunction: 'ease',
  };
});

/* 预览：始终完整显示（contain），编辑时把图层自己的滤镜 / 旋转 / 镜像也套上（和画布一致）。 */
function previewStyle() {
  const l = props.layer;
  const st = {};
  if (l) {
    const rot = normalizeRotation(l.rotation);
    const fx = l.flipX ? -1 : 1;
    const fy = l.flipY ? -1 : 1;
    const parts = [];
    if (rot) parts.push('rotate(' + rot + 'deg)');
    if (fx !== 1 || fy !== 1) parts.push('scale(' + fx + ',' + fy + ')');
    if (parts.length) st.transform = parts.join(' ');
    const f = filterCssOf(l);
    if (f) st.filter = f;
  }
  st.objectFit = 'contain';
  return st;
}

function confirm() {
  if (busy.value > 0) return;
  items.value.forEach(fixItem);
  if (!canSave.value) {
    tip.value = '先加至少一张图片';
    return;
  }
  const first = items.value[0] || {};
  const settings = normalizeSlideFields({
    slides: items.value.map((it) => it.src),
    slideItems: items.value.map((it) => ({ ...it })),
    slideMode: slideMode.value,
    slideInterval: first.interval == null ? DEFAULT_INTERVAL : first.interval,
    slideTrans: first.trans || DEFAULT_TRANS,
    slideSpeed: first.speed == null ? DEFAULT_SPEED : first.speed,
    slideLoop: slideLoop.value,
  });
  emit('apply', settings);
  close();
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-cam-dlg mt-slidedlg" role="dialog" :aria-label="title">
      <div class="mt-dlg-head">
        <div class="t">{{ title }}</div>
        <span class="grow"></span>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="close">×</button>
      </div>

      <div class="mt-dlg-body cam-body">
        <section class="cam-main">
          <header class="cam-sec-head">
            <span class="t">图片列表</span>
            <span class="sl-count">共 {{ items.length }}/{{ MAX_SLIDES }} 张</span>
            <span class="grow"></span>
          </header>

          <div class="cam-cols">
            <div class="cam-form">
              <div class="sl-toolbar">
                <label class="btn small primary file" :class="{ dis: busy > 0 }">
                  {{ busy > 0 ? '上传中…' : '添加文件' }}
                  <input
                    type="file"
                    multiple
                    accept=".jpg,.jpeg,.png,.bmp,image/jpeg,image/png,image/bmp"
                    :disabled="busy > 0"
                    @change="onAddFiles"
                  />
                </label>
                <label class="btn small file" :class="{ dis: busy > 0 }" title="选一个文件夹，把里面的图片一次加进来">
                  {{ busy > 0 ? '上传中…' : '选择文件夹' }}
                  <input
                    type="file"
                    webkitdirectory
                    directory
                    multiple
                    :disabled="busy > 0"
                    @change="onAddFolder"
                  />
                </label>
                <button class="btn small" type="button" :disabled="!items.length || busy > 0" @click="clearAll">清空</button>
                <button
                  class="btn small"
                  type="button"
                  :disabled="!items.length"
                  :title="previewing ? '停止预览' : '按轮播顺序在右侧快速预演转场（每张最多等 3 秒）'"
                  @click="togglePreview"
                >{{ previewing ? '停止预览' : '预览' }}</button>
                <span class="grow"></span>
                <label class="sl-opt" title="自动 = 按每张自己的轮播秒数翻页；手动 = 点画布 / 直播窗口里的幻灯片翻下一张">
                  模式
                  <select v-model="slideMode">
                    <option value="auto">自动</option>
                    <option value="manual">手动</option>
                  </select>
                </label>
                <label class="sl-opt" title="走到最后一张再回第一张；关掉就停在最后一张">
                  <input v-model="slideLoop" type="checkbox" />循环
                </label>
              </div>

              <div class="sl-cards">
                <button
                  v-for="(it, i) in items"
                  :key="it.src + ':' + i"
                  type="button"
                  class="sl-card"
                  :class="{ on: i === activeIndex }"
                  :title="(it.title || '未命名') + '\n' + it.src"
                  @click="selectCard(i)"
                >
                  <span class="sl-card-no">{{ i + 1 }}</span>
                  <img class="sl-card-thumb" :src="thumb(it.src)" :alt="it.title" draggable="false" />
                  <span class="sl-card-title">{{ it.title || '未命名' }}</span>
                </button>
              </div>
              <p v-if="tip" class="insp-note">{{ tip }}</p>
            </div>

            <aside class="cam-side sl-side">
              <div class="sl-preview-row">
                <div class="cam-prev sl-prev">
                  <img
                  v-if="activeItem"
                  :key="'p' + activeIndex"
                  class="sl-prev-img"
                  :class="{ 'sl-anim': previewing }"
                  :src="thumb(activeItem.src)"
                  :style="[previewStyle(), previewAnimStyle]"
                  alt=""
                  draggable="false"
                />
                  <div v-else class="cam-prev-msg">还没有图片</div>
                </div>
                <!-- 选中图片的四个操作：图标，竖着一列贴在预览图右侧（2026-12 用户） -->
                <div v-if="activeItem" class="sl-img-ops">
                  <label class="sl-ico" :class="{ dis: busy > 0 }" title="更改这张图（保留轮播 / 转场 / 速度）">
                    <UiIcon name="edit" />
                    <input
                      type="file"
                      accept=".jpg,.jpeg,.png,.bmp,image/jpeg,image/png,image/bmp"
                      style="position:absolute;width:1px;height:1px;opacity:0;overflow:hidden"
                      :disabled="busy > 0"
                      @change="onReplace(activeIndex, $event)"
                    />
                  </label>
                  <button class="sl-ico" type="button" title="上移" :disabled="activeIndex === 0 || busy > 0" @click="move(activeIndex, -1)">
                    <UiIcon name="chevron-up" />
                  </button>
                  <button class="sl-ico" type="button" title="下移" :disabled="activeIndex >= items.length - 1 || busy > 0" @click="move(activeIndex, 1)">
                    <UiIcon name="chevron-down" />
                  </button>
                  <button class="sl-ico danger" type="button" title="删除这张" :disabled="busy > 0" @click="removeAt(activeIndex)">
                    <UiIcon name="trash" />
                  </button>
                </div>
              </div>
              <p class="cam-prev-info">
                {{ activeItem ? (activeIndex + 1) + ' / ' + items.length : '0 张' }}
              </p>

              <template v-if="activeItem">
                <div class="sl-detail">
                  <div class="ly-sec">这张图片的设置</div>
                  <div class="insp-row">
                    <span class="k">标题</span>
                    <input v-model="activeItem.title" type="text" maxlength="40" :title="activeItem.src" />
                  </div>
                  <div class="insp-row">
                    <span class="k">轮播</span>
                    <input
                      v-model.number="activeItem.interval"
                      type="number"
                      min="1"
                      max="600"
                      step="1"
                      :disabled="slideMode !== 'auto'"
                      title="这一张停留几秒（自动模式）"
                      @change="fixItem(activeItem)"
                    />
                    <span class="val">秒</span>
                  </div>
                  <div class="insp-row">
                    <span class="k">转场</span>
                    <SlideTransSelect v-model="activeItem.trans" :options="SLIDE_TRANS" />
                  </div>
                  <div class="insp-row">
                    <span class="k">速度</span>
                    <input
                      v-model.number="activeItem.speed"
                      type="number"
                      min="0"
                      max="3000"
                      step="50"
                      :disabled="activeItem.trans === 'none'"
                      title="这一张的转场时长（毫秒）"
                      @change="fixItem(activeItem)"
                    />
                    <span class="val">ms</span>
                  </div>
                </div>
                <p class="cam-prev-tip">轮播 / 转场 / 速度只影响这一张；自动模式下按它的秒数翻页。</p>
              </template>
              <p v-else class="cam-prev-tip">
                预览始终完整显示这张图。
              </p>
            </aside>
          </div>
        </section>
      </div>

      <div class="mt-dlg-foot">
        <span class="grow"></span>
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn primary" type="button" :disabled="busy > 0 || !canSave" @click="confirm">
          {{ isEdit ? '保存' : '添加到画布' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped src="./MtSlideDialog.css"></style>
