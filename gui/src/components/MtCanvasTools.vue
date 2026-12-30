<script setup>
/* 预览区右侧的「工具箱」浮窗（2026-12 用户：「选中素材后，右侧的渲染快捷操作，悬浮窗口有标题（工具箱），
 * 下面操作按钮（图标+文字）展现方式」——原来是竖排一列纯图标，光看图不知道按的是啥，要悬停才看 title）
 * 2026-12 用户：「点击素材，快速编辑素材的工具箱要在预览区右侧」——贴预览区右边、按钮竖排一列
 * （样式全在 canvas.css 的 .mt-canvas-tools；画布居中，右边那条空白正好放工具，压不到画面）
 *   - 只发动作，不改数据：所有改动都由 DigitalHumanView 落到当前场景的图层上并写回 cfg；
 *   - 没选中素材时除「撤销」外都禁用，避免点了没反应还不知道为什么；
 *   - 旋转只给 0 / 90 / 180 / 270（2026-12 用户：「这个工具栏增加旋转，镜像功能」）：
 *     转 90° 时 DigitalHumanView 那边的 onTool 会同时把盒子的宽高按像素换一遍，保证选中框还贴着素材边；
 *     镜像（左右 / 上下）只翻转画面本身，不动尺寸；
 *   - 图标 + 文字一列网格：分组之间用一条横线分隔，一列竖排从头到尾。
 *
 * 2026-12 用户（截图圈住这条浮窗）：「选中素材，右侧的悬浮工具栏宽度变窄一些，而且这个工具栏能够拖拽」：
 *   - 宽度交给 canvas.css（132 → 104），图标 / 字号 / 内边距一起收，少压画布右边缘那一条；
 *   - 按住标题栏（「工具箱」那行）拖动整条浮窗，位置记在 localStorage 'livestream.canvasTools.pos'，
 *     下次选中素材还停在那；拖动范围夹在预览卡片里，窗口缩小时也不会被挤到看不见；
 *   - 双击标题栏复位：退回 CSS 默认的「贴右居中」。
 *   只有标题栏能拖，按钮区不参与——不然点「左对齐」手一抖就变成拖着浮窗跑。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

const props = defineProps({
  has: { type: Boolean, default: false },
  canUndo: { type: Boolean, default: false },
  /* 选中素材的翻转 / 旋转状态：镜像按钮按下去要保持高亮，不然看不出现在是镜像着的 */
  flip: { type: Boolean, default: false },
  flipY: { type: Boolean, default: false },
});
defineEmits(['tool']);

/* 拖过的位置：相对预览卡片左上角的像素（JSON）。没存过就走 CSS 的贴右居中。 */
const POS_KEY = 'livestream.canvasTools.pos';
const MARGIN = 6;                       /* 离卡片边缘至少留这么多，别贴到点不着 */
const root = ref(null);
const pos = ref(null);
const dragging = ref(false);
let drag = null;                        /* { id, ox, oy, bx, by }，拖动中的起点 */

const S = (d) =>
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';

const TOOLS = [
  { id: 'fit', key: 'fit', label: '适应画面', title: '适应画面：整块素材完整放进画布并居中', needSel: true, svg: S('<path d="M4 4l6 6M20 4l-6 6M20 20l-6-6M4 20l6-6"/><rect x="9" y="9" width="6" height="6" rx="1"/>') },
  { id: 'fill', key: 'fill', label: '等比铺满', title: '等比铺满：保持比例放大到铺满画布', needSel: true, svg: S('<path d="M9 4H4v5M15 4h5v5M15 20h5v-5M9 20H4v-5"/>') },
  { id: 's1', sep: true },
  { id: 'xleft', key: 'x:left', label: '左对齐', title: '左对齐画布', needSel: true, svg: S('<path d="M4 4v16"/><rect x="7" y="7" width="9" height="10" rx="1"/>') },
  { id: 'xcenter', key: 'x:center', label: '水平居中', title: '水平居中', needSel: true, svg: S('<path d="M12 3v18"/><rect x="7" y="7" width="10" height="10" rx="1"/>') },
  { id: 'xright', key: 'x:right', label: '右对齐', title: '右对齐画布', needSel: true, svg: S('<path d="M20 4v16"/><rect x="8" y="7" width="9" height="10" rx="1"/>') },
  { id: 'ytop', key: 'y:top', label: '顶部对齐', title: '顶部对齐画布', needSel: true, svg: S('<path d="M4 4h16"/><rect x="7" y="7" width="10" height="9" rx="1"/>') },
  { id: 'ymiddle', key: 'y:middle', label: '垂直居中', title: '垂直居中', needSel: true, svg: S('<path d="M3 12h18"/><rect x="7" y="7" width="10" height="10" rx="1"/>') },
  { id: 'ybottom', key: 'y:bottom', label: '底部对齐', title: '底部对齐画布', needSel: true, svg: S('<path d="M4 20h16"/><rect x="7" y="8" width="10" height="9" rx="1"/>') },
  { id: 's2', sep: true },
  { id: 'rotl', key: 'rot:left', label: '左转 90°', title: '逆时针转 90°（选中框会跟着素材一起转，宽高按像素重算，还是贴边）', needSel: true, svg: S('<path d="M4.5 12a7.5 7.5 0 1 1 2.6 5.7"/><path d="M4 5.5V12h6.5"/>') },
  { id: 'rotr', key: 'rot:right', label: '右转 90°', title: '顺时针转 90°（选中框会跟着素材一起转，宽高按像素重算，还是贴边）', needSel: true, svg: S('<path d="M19.5 12a7.5 7.5 0 1 0-2.6 5.7"/><path d="M20 5.5V12h-6.5"/>') },
  { id: 'mirror', key: 'mirror', label: '左右镜像', title: '左右镜像（画面水平翻转，再点一次还原）', needSel: true, on: 'flip', svg: S('<path d="M12 3v18"/><path d="M9 7L4 12l5 5V7z"/><path d="M15 7l5 5-5 5V7z"/>') },
  { id: 'mirrory', key: 'mirror:y', label: '上下镜像', title: '上下镜像（画面垂直翻转，再点一次还原）', needSel: true, on: 'flipY', svg: S('<path d="M3 12h18"/><path d="M7 9l5-5 5 5H7z"/><path d="M7 15l5 5 5-5H7z"/>') },
  { id: 's3', sep: true },
  { id: 'front', key: 'front', label: '置顶', title: '置顶（放到最上层）', needSel: true, svg: S('<path d="M4 4h16"/><path d="M12 20V8"/><path d="M7 12l5-5 5 5"/>') },
  { id: 'back', key: 'back', label: '置底', title: '置底（放到最下层）', needSel: true, svg: S('<path d="M4 20h16"/><path d="M12 4v12"/><path d="M7 12l5 5 5-5"/>') },
  { id: 's4', sep: true },
  { id: 'undo', key: 'undo', label: '撤销', title: '撤销上一步编排', needSel: false, svg: S('<path d="M4 10h9a5 5 0 0 1 0 10H8"/><path d="M8 6l-4 4 4 4"/>') },
  { id: 'remove', key: 'remove', label: '移除', title: '从画布移除选中的素材（素材文件不删）', needSel: true, danger: true, svg: S('<path d="M4 7h16"/><path d="M9.5 7V4.5h5V7"/><path d="M6.5 7l1 12.5h9L17.5 7"/>') },
];

/* 常亮类按钮（镜像）：正在翻转时保持高亮，避免「我到底按没按下」 */
function lit(t) {
  if (!t.on) return false;
  return t.on === 'flipY' ? !!props.flipY : !!props.flip;
}

function disabled(t) {
  if (t.sep) return false;
  if (t.key === 'undo') return !props.canUndo;
  return t.needSel && !props.has;
}

/* ───────── 位置：拖标题栏移动，夹在预览卡片里 ───────── */
/* 坐标系就是父节点（DigitalHumanView 里的 .dh-stage-host，position: relative），
   不用 offsetParent：jsdom 里它恒为 null，自检脚本会拖不动。 */
function hostEl() {
  const el = root.value;
  return el ? el.parentElement : null;
}

/* 夹在卡片内：四边各留 MARGIN。还没上屏 / jsdom 没布局（clientWidth 为 0）时原样返回，
   别把坐标算成 0——真机上第一帧也不会因为这个把位置吃掉。 */
function clampPos(x, y) {
  const el = root.value;
  const host = hostEl();
  if (!el || !host || !host.clientWidth || !host.clientHeight) return { x, y };
  const maxX = Math.max(MARGIN, host.clientWidth - el.offsetWidth - MARGIN);
  const maxY = Math.max(MARGIN, host.clientHeight - el.offsetHeight - MARGIN);
  return {
    x: Math.min(Math.max(x, MARGIN), maxX),
    y: Math.min(Math.max(y, MARGIN), maxY),
  };
}

function readSaved() {
  try {
    const v = JSON.parse(localStorage.getItem(POS_KEY) || 'null');
    if (v && isFinite(v.x) && isFinite(v.y)) return { x: Number(v.x), y: Number(v.y) };
  } catch (e) { /* 坏数据当没存过 */ }
  return null;
}

/* 按下去那一刻就把「贴右居中」换算成 left / top：CSS 的 right + translateY 和拖动用的
   像素坐标不是一套，先落成像素再叠加位移，第一次拖才不会跳一下。 */
function onHeadDown(ev) {
  if (typeof ev.button === 'number' && ev.button !== 0) return;
  const el = root.value;
  const host = hostEl();
  if (!el || !host) return;
  ev.preventDefault();
  ev.stopPropagation();
  if (!pos.value) {
    const er = el.getBoundingClientRect();
    const hr = host.getBoundingClientRect();
    pos.value = clampPos(er.left - hr.left, er.top - hr.top);
  }
  drag = { id: ev.pointerId, ox: ev.clientX, oy: ev.clientY, bx: pos.value.x, by: pos.value.y };
  dragging.value = true;
  window.addEventListener('pointermove', onMove);
  window.addEventListener('pointerup', onUp);
  window.addEventListener('pointercancel', onUp);
}

function onMove(ev) {
  if (!drag) return;
  /* 多指 / 别的指针混进来时只认按下的那一根；测试里用 MouseEvent 派发时没有 pointerId，照收 */
  if (ev.pointerId !== undefined && ev.pointerId !== drag.id) return;
  pos.value = clampPos(drag.bx + (ev.clientX - drag.ox), drag.by + (ev.clientY - drag.oy));
}

function onUp(ev) {
  if (!drag) return;
  if (ev && ev.pointerId !== undefined && ev.pointerId !== drag.id) return;
  drag = null;
  dragging.value = false;
  window.removeEventListener('pointermove', onMove);
  window.removeEventListener('pointerup', onUp);
  window.removeEventListener('pointercancel', onUp);
  try { localStorage.setItem(POS_KEY, JSON.stringify(pos.value)); } catch (e) { /* 隐私模式忽略 */ }
}

/* 双击标题栏：忘掉拖过的位置，回到「贴右居中」 */
function resetPos() {
  pos.value = null;
  try { localStorage.removeItem(POS_KEY); } catch (e) { /* 忽略 */ }
}

/* 窗口变大变小：已拖出来的位置重新夹一次，别让它被挤出可视区 */
function onResize() {
  if (pos.value) pos.value = clampPos(pos.value.x, pos.value.y);
}

onMounted(() => {
  const saved = readSaved();
  if (saved) pos.value = clampPos(saved.x, saved.y);
  window.addEventListener('resize', onResize);
});

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize);
  onUp();  /* 拖动中途被卸载（切场景 / 取消选中）也要把 window 上的监听摘掉 */
});

/* 拖过之后用像素定位；否则 style 为 null，走 CSS。
   transform 必须清掉：默认那条 top:50% + translateY(-50%) 会和 left/top 叠加。 */
const panelStyle = computed(() => (pos.value
  ? { left: pos.value.x + 'px', top: pos.value.y + 'px', right: 'auto', transform: 'none' }
  : null));
</script>

<template>
  <div ref="root" class="mt-canvas-tools" :class="{ dragging }" :style="panelStyle" role="toolbar" aria-label="画布工具">
    <div
      class="tb-head"
      title="按住这里拖动工具箱；双击复位（回到贴右居中）"
      @pointerdown="onHeadDown"
      @dblclick="resetPos"
    >
      <span class="tb-title">工具箱</span>
      <svg class="tb-grip" viewBox="0 0 8 14" aria-hidden="true" fill="currentColor">
        <circle cx="2" cy="3" r="1.15" /><circle cx="6" cy="3" r="1.15" />
        <circle cx="2" cy="7" r="1.15" /><circle cx="6" cy="7" r="1.15" />
        <circle cx="2" cy="11" r="1.15" /><circle cx="6" cy="11" r="1.15" />
      </svg>
    </div>
    <div class="tb-grid">
      <template v-for="t in TOOLS" :key="t.id">
        <span v-if="t.sep" class="sep" :aria-hidden="true"></span>
        <button
          v-else
          class="tb"
          :class="{ danger: t.danger, on: lit(t) }"
          type="button"
          :title="t.title"
          :disabled="disabled(t)"
          @click="$emit('tool', t.key)"
        >
          <span class="ico" v-html="t.svg"></span>
          <span class="lbl">{{ t.label }}</span>
        </button>
      </template>
    </div>
  </div>
</template>
