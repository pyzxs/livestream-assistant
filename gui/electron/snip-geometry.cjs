/* 截屏覆盖层的几何（纯函数，和 wall-ratio.cjs 一个路数）。
 *
 * 覆盖层页面按「窗口 CSS 像素」拖框，主进程裁的是「物理像素的整屏快照」，两边靠页面里
 * 一处缩放换算（shot.width / innerWidth）对齐；这里只负责把换算出来的矩形夹进画面里。
 */

'use strict';

/* 小于这个边长的都当「没拖」（手抖 / 点一下）：覆盖层不确认，主进程也不裁 0 宽的图 */
const MIN_SIDE = 6;

/* 两种写法都收：页面里算的是 { x, y, w, h }，主进程 / NativeImage.crop 要的是 { width, height } */
function sideOf(v, key, alt) {
  const n = Number(v && (v[key] != null ? v[key] : v[alt]));
  return Number.isFinite(n) ? Math.round(n) : 0;
}

/* 整块画面（双击 / 不框直接要整屏时用） */
function fullRect(width, height) {
  return clampRect({ x: 0, y: 0, width, height }, width, height);
}

/* 把矩形夹进 [0, width] × [0, height]：负坐标归零、越界部分切掉、最小 1×1。
 * 截图不可能小于 1 像素，也不许把 NativeImage.crop 喂成负数（它会直接抛）。 */
function clampRect(rect, width, height) {
  const W = Math.max(1, Math.round(Number(width) || 0));
  const H = Math.max(1, Math.round(Number(height) || 0));
  const x0 = Math.max(0, Math.min(W - 1, sideOf(rect, 'x')));
  const y0 = Math.max(0, Math.min(H - 1, sideOf(rect, 'y')));
  const w = Math.max(1, Math.min(W - x0, sideOf(rect, 'width', 'w')));
  const h = Math.max(1, Math.min(H - y0, sideOf(rect, 'height', 'h')));
  return { x: x0, y: y0, width: w, height: h };
}

/* 是不是一次「真的框了」的操作：太小就当没框，覆盖层继续等下一次拖动 */
function isRealSelection(rect, min) {
  const k = Number(min) > 0 ? Number(min) : MIN_SIDE;
  if (!rect) return false;
  return sideOf(rect, 'width', 'w') >= k && sideOf(rect, 'height', 'h') >= k;
}

module.exports = { MIN_SIDE, fullRect, clampRect, isRealSelection };
