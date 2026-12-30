<script setup>
/* 截屏（2026-12 用户：「画面捕捉…截屏（截取屏幕某个区域）」）。
 *
 * **现在只是浏览器版 / 老外壳的兜底**：桌面外壳里点「截屏」走的是主进程的全透明覆盖层，
 * 加的是**实时区域捕捉**（画面跟着屏幕变，不是截图；见 electron/snip.html 与
 * lib/screenCapture.js 的 canNativeSnip / cropRegionStream）；只有没有 electronAPI.snip 时才开这张弹窗。
 *
 * 和直播伴侣的截屏同一个用法：先拍一张整屏（客户端版走主进程 desktopCapturer，不弹选择器；
 * 浏览器版取一帧屏幕流、会弹一次系统选择器），在这张图上拖一个框，确定后把框里那块
 * 裁成 PNG 上传到素材库（POST /api/video/background → data/视频/背景），画布上就是一张图片素材。
 * 所以截屏没有自己的图层类型：它就是 image，后续用「图片设置」那套滤镜 / 绿幕抠图照常生效。
 *
 * 截图本身不含鼠标指针（desktopCapturer 不拍指针），这一点写在下方的提示里；
 * 截屏是**静态**的，画面之后怎么变都不会跟着变（要跟着变得用「全屏 / 窗口」）。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { toast } from '../lib/store.js';
import { cropToFile, displayLabelOf, listDisplays, snapshotDisplay, snipFileName } from '../lib/screenCapture.js';
import { uploadImage } from '../lib/media.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close', 'apply']);

const displays = ref([]);
const displayId = ref(0);
const shot = ref(null);      /* { dataUrl, width, height }：整屏那一张 */
const rect = ref(null);      /* 选区，坐标是**素材像素**（和 shot.width / height 同一坐标系） */
const busy = ref('');        /* '' | 'shot' | 'up' */
const err = ref('');
const tip = ref('');
const stageEl = ref(null);
let drag = null;

const curDisplay = computed(() => displays.value.find((d) => Number(d.id) === Number(displayId.value)) || displays.value[0] || null);
const hasShot = computed(() => !!(shot.value && shot.value.dataUrl));

function resText(d) {
  return d && d.width && d.height ? d.width + '×' + d.height : '分辨率未知';
}
function pct(v, total) {
  const t = Number(total) || 0;
  if (t <= 0) return 0;
  return Math.max(0, Math.min(100, (Number(v) || 0) / t * 100));
}
const boxStyle = computed(() => {
  const s = shot.value;
  const r = rect.value;
  if (!s || !r) return { display: 'none' };
  return {
    left: pct(r.x, s.width) + '%',
    top: pct(r.y, s.height) + '%',
    width: pct(r.w, s.width) + '%',
    height: pct(r.h, s.height) + '%',
  };
});
const rectText = computed(() => {
  const r = rect.value;
  return r ? Math.max(1, Math.round(r.w)) + '×' + Math.max(1, Math.round(r.h)) : '—';
});
const canAdd = computed(() => !!shot.value && !!rect.value && rect.value.w >= 2 && rect.value.h >= 2 && !busy.value);

async function refreshDisplays() {
  displays.value = await listDisplays();
  if (!displayId.value && displays.value.length) {
    const primary = displays.value.find((d) => d.primary) || displays.value[0];
    displayId.value = Number(primary.id) || 0;
  }
}

async function grab() {
  busy.value = 'shot';
  err.value = '';
  tip.value = '';
  try {
    await refreshDisplays();
    const s = await snapshotDisplay(curDisplay.value);
    shot.value = s;
    rect.value = { x: 0, y: 0, w: s.width, h: s.height };
  } catch (e) {
    shot.value = null;
    rect.value = null;
    err.value = '截不到屏幕：' + (e && e.message ? e.message : e);
  } finally {
    busy.value = '';
  }
}

watch(
  () => props.open,
  (open) => {
    if (!open) {
      shot.value = null;
      rect.value = null;
      drag = null;
      err.value = '';
      tip.value = '';
      busy.value = '';
      return;
    }
    displayId.value = 0;
    grab();
  },
  { immediate: true }
);

onBeforeUnmount(() => {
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

function close() {
  emit('close');
}

/* ───────────── 框选：把指针位置折成 0~1，再乘回素材像素 ───────────── */
function stagePoint(ev) {
  const el = stageEl.value;
  const s = shot.value;
  if (!el || !s) return null;
  const r = el.getBoundingClientRect ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
  const w = Number(r.width) || Number(el.clientWidth) || 0;
  const h = Number(r.height) || Number(el.clientHeight) || 0;
  if (!(w > 0) || !(h > 0)) return null;
  const x = ((Number(ev.clientX) || 0) - (Number(r.left) || 0)) / w;
  const y = ((Number(ev.clientY) || 0) - (Number(r.top) || 0)) / h;
  return { x: Math.max(0, Math.min(1, x)), y: Math.max(0, Math.min(1, y)) };
}
function setRect(x1, y1, x2, y2) {
  const s = shot.value;
  if (!s) return;
  rect.value = {
    x: Math.min(x1, x2) * s.width,
    y: Math.min(y1, y2) * s.height,
    w: Math.abs(x2 - x1) * s.width,
    h: Math.abs(y2 - y1) * s.height,
  };
}
function onDown(ev) {
  if (!hasShot.value || busy.value) return;
  const p = stagePoint(ev);
  if (!p) return;
  if (ev.preventDefault) ev.preventDefault();
  drag = { x: p.x, y: p.y };
  if (ev.currentTarget && ev.currentTarget.setPointerCapture && ev.pointerId !== undefined) {
    try { ev.currentTarget.setPointerCapture(ev.pointerId); } catch (e) { /* 没有指针捕获也能拖 */ }
  }
  setRect(p.x, p.y, p.x, p.y);
}
function onMove(ev) {
  if (!drag) return;
  const p = stagePoint(ev);
  if (!p) return;
  setRect(drag.x, drag.y, p.x, p.y);
}
function onUp() {
  if (!drag) return;
  drag = null;
  const s = shot.value;
  const r = rect.value;
  /* 只是点了一下（框不到 2px）：当「整屏」处理，别让人以为点坏了 */
  if (s && (!r || r.w < 2 || r.h < 2)) {
    rect.value = { x: 0, y: 0, w: s.width, h: s.height };
    tip.value = '没框到区域，已按整块屏幕算（在画面上拖一下可以重新框）';
  }
}
function selectAll() {
  const s = shot.value;
  if (!s) return;
  rect.value = { x: 0, y: 0, w: s.width, h: s.height };
  tip.value = '';
}

/* ───────────── 确定：裁图 → 上传素材库 → 交给直播间加一层图片素材 ───────────── */
async function confirm() {
  if (!canAdd.value) return;
  busy.value = 'up';
  tip.value = '';
  try {
    const file = await cropToFile(shot.value, rect.value, snipFileName());
    const saved = await uploadImage(file);
    emit('apply', { src: saved.rel, name: saved.name });
  } catch (e) {
    const msg = e && e.message ? e.message : String(e);
    toast('截屏没存上：' + msg, 'err');
    tip.value = '截屏没存上：' + msg;
  } finally {
    busy.value = '';
  }
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-snip-dlg" role="dialog" aria-label="截取屏幕区域">
      <header class="mt-dlg-head">
        <span class="t">截取屏幕区域</span>
        <span class="grow"></span>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="close">×</button>
      </header>

      <div class="mt-dlg-body cap-snip-body">
        <div class="cap-snip-bar">
          <select v-if="displays.length > 1" v-model.number="displayId" title="从哪块屏幕截" @change="grab">
            <option v-for="(d, i) in displays" :key="d.id" :value="Number(d.id)">{{ displayLabelOf(d, i) }} · {{ resText(d) }}</option>
          </select>
          <span v-else class="cap-snip-src">{{ curDisplay ? displayLabelOf(curDisplay, 0) + ' · ' + resText(curDisplay) : '正在取屏幕…' }}</span>
          <span class="grow"></span>
          <button class="mini" type="button" :disabled="!!busy" title="重新拍一张整屏" @click="grab">
            {{ busy === 'shot' ? '截取中…' : '重新截取' }}
          </button>
          <button class="mini" type="button" :disabled="!hasShot" title="把选区拉回整块屏幕" @click="selectAll">整屏</button>
        </div>

        <div
          ref="stageEl"
          class="cap-snip-stage"
          :class="{ empty: !hasShot }"
          @pointerdown="onDown"
          @pointermove="onMove"
          @pointerup="onUp"
          @pointercancel="onUp"
        >
          <img v-if="hasShot" class="cap-snip-img" :src="shot.dataUrl" alt="屏幕快照" draggable="false" />
          <div v-if="hasShot" class="cap-snip-box" :style="boxStyle">
            <span class="cap-snip-size">{{ rectText }}</span>
          </div>
          <div v-if="!hasShot" class="cap-snip-msg">{{ err || (busy === 'shot' ? '正在截取屏幕…' : '还没有画面') }}</div>
        </div>

        <p class="cap-snip-tip">
          在画面上按住拖一个框，框里的内容会存成图片素材（PNG，落 data/视频/背景），之后用「图片设置」照常改大小 / 滤镜 / 抠像。
          截图不含鼠标指针，也不会跟着屏幕变化（要跟着变得用「全屏 / 窗口」）。
        </p>
        <p v-if="tip" class="insp-note">{{ tip }}</p>
      </div>

      <div class="mt-dlg-foot">
        <span class="cap-snip-read">选区 {{ rectText }}</span>
        <span class="grow"></span>
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn primary" type="button" :disabled="!canAdd" @click="confirm">
          {{ busy === 'up' ? '保存中…' : '添加到画布' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mt-snip-dlg { width: min(760px, 100%); }
.cap-snip-body { display: flex; flex-direction: column; gap: 10px; }
.cap-snip-bar { display: flex; align-items: center; gap: 8px; }
.cap-snip-bar select {
  height: 26px; padding: 0 8px; border: 1px solid var(--border); border-radius: 7px;
  background: var(--field); color: var(--text); font: inherit; font-size: 11.5px;
}
.cap-snip-src { color: var(--muted); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.cap-snip-bar .grow { flex: 1; }
/* 舞台：宽 100%、高度跟着图片比例；框选时不能选中文字 / 拖出图片 */
.cap-snip-stage {
  position: relative; overflow: hidden; cursor: crosshair; user-select: none;
  border: 1px solid var(--border); border-radius: 8px; background: #0b0d12;
  touch-action: none;
}
.cap-snip-stage.empty { min-height: 180px; display: grid; place-items: center; cursor: default; }
.cap-snip-img { display: block; width: 100%; height: auto; pointer-events: none; }
/* 选区：box-shadow 把框外压暗（比铺四块遮罩简单，也没有缝隙） */
.cap-snip-box {
  position: absolute; box-sizing: border-box; border: 1px solid #ff3b6b; pointer-events: none;
  box-shadow: 0 0 0 9999px rgba(0, 0, 0, .45);
}
.cap-snip-size {
  position: absolute; left: 1px; top: 1px; padding: 1px 6px; border-radius: 4px;
  background: #ff3b6b; color: #fff; font-size: 10.5px; font-variant-numeric: tabular-nums; white-space: nowrap;
}
.cap-snip-msg { color: var(--muted); font-size: 12px; padding: 20px; text-align: center; }
.cap-snip-tip { margin: 0; color: var(--muted); font-size: 11px; line-height: 1.55; }
.cap-snip-read { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
</style>
