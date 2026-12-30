/* 所有弹窗都能拖着走（2026-12 用户：「项目中所有弹窗都能拖拽移动」）。
 *
 * 为什么不做成 Vue 指令：弹窗散在十几个组件里（.modal / .mt-dlg / .msd / .mps-add-dialog …），
 * 逐个加 v-drag 一定会漏。这里只在 document 捕获期监听一次 pointerdown：
 * 从「标题栏」往上找父节点，那个父节点就是弹窗盒子，直接改它自己的 transform。
 *
 * 规则：
 *   - 只认标题栏（.modal-head / .msd-head / .mt-dlg-head / .mps-add-head），正文里拖不动；
 *   - 标题栏里的按钮 / 输入框不参与拖拽（点关闭、输入名称照旧）；
 *   - 平移做钳制：弹窗至少留 80×40 px 在窗口里，不会被拖丢；
 *   - 不碰配置、不碰任何弹窗自己的开关逻辑，纯视觉位移。
 */
const HEAD_SELECTOR = '.modal-head, .msd-head, .mt-dlg-head, .mps-add-head';
const NO_DRAG = 'button, input, select, textarea, a, label, [contenteditable="true"]';
const KEEP_X = 80;
const KEEP_Y = 40;

let drag = null;
let installed = false;

function translateOf(box) {
  const m = /translate3d\((-?[\d.]+)px,\s*(-?[\d.]+)px/.exec(box.style.transform || '');
  return m ? { x: Number(m[1]), y: Number(m[2]) } : { x: 0, y: 0 };
}

function onDown(ev) {
  if (ev.button !== 0 || drag) return;
  const target = ev.target;
  if (!target || typeof target.closest !== 'function') return;
  const head = target.closest(HEAD_SELECTOR);
  if (!head || target.closest(NO_DRAG)) return;
  const box = head.parentElement;
  if (!box) return;
  /* 弹窗是 flex 居中的（没有 transform 定位），先量一次未平移时的位置，拖动时按它钳制 */
  const rect = box.getBoundingClientRect();
  const base = translateOf(box);
  drag = {
    box,
    head,
    px: ev.clientX,
    py: ev.clientY,
    base,
    left: rect.left - base.x,
    top: rect.top - base.y,
    w: rect.width,
    h: rect.height,
    id: ev.pointerId,
  };
  box.classList.add('is-dragging');
  try { head.setPointerCapture(ev.pointerId); } catch (err) { /* 老外壳没有这个 API */ }
  ev.preventDefault();
  document.addEventListener('pointermove', onMove, true);
  document.addEventListener('pointerup', onUp, true);
  document.addEventListener('pointercancel', onUp, true);
}

function onMove(ev) {
  if (!drag) return;
  const dx = ev.clientX - drag.px;
  const dy = ev.clientY - drag.py;
  /* 至少留 KEEP_X / KEEP_Y 在窗口里：左边缘最多到 -(w-KEEP_X)，右边缘最多到 innerWidth-KEEP_X */
  const minX = KEEP_X - drag.w - drag.left;
  const maxX = window.innerWidth - KEEP_X - drag.left;
  const minY = KEEP_Y - drag.h - drag.top;
  const maxY = window.innerHeight - KEEP_Y - drag.top;
  const x = Math.min(maxX, Math.max(minX, drag.base.x + dx));
  const y = Math.min(maxY, Math.max(minY, drag.base.y + dy));
  drag.box.style.transform = 'translate3d(' + Math.round(x) + 'px, ' + Math.round(y) + 'px, 0)';
}

function onUp() {
  if (!drag) return;
  drag.box.classList.remove('is-dragging');
  try { drag.head.releasePointerCapture(drag.id); } catch (err) { /* 忽略 */ }
  drag = null;
  document.removeEventListener('pointermove', onMove, true);
  document.removeEventListener('pointerup', onUp, true);
  document.removeEventListener('pointercancel', onUp, true);
}

export function installDialogDrag() {
  if (installed) return;
  installed = true;
  document.addEventListener('pointerdown', onDown, true);
}
