/* 浏览器里的「窗口比例锁」：把 /wall 弹窗的视口重新拉回画布比例。
 *
 * 外壳（Electron 的绿幕窗口）有 will-resize + electron/wall-ratio.cjs 锁形状；浏览器标签页 /
 * 弹窗没有任何比例约束：向 Chrome 要 1080x1920 的窗口时，高度会被夹到屏幕可用高度（用户现场
 * 是 1080x946，比例 1.14），舞台按画布比例 contain 之后只剩中间一条，两侧露出背景底色 ——
 * 用户报的「直播间设置里视频已经铺满画布，直播窗口两侧还有白边」就是这个（2026-12 截图）。
 * 白边不是 object-fit 的问题，是**视口比例 ≠ 画布比例**。
 *
 * 这里只放纯数学（不碰 DOM，Node 测试可直接 import）：给当前视口 / 画布像素尺寸 / 窗框厚度 /
 * 屏幕可用区，算出该把视口改成多大。规矩：
 *   1. 比例已经在容差内 → 返回 null，不动。心跳每 3 秒都会调一次，必须幂等；
 *   2. 只缩不放：窗口本来就被屏幕夹小了，往回收宽度不会把窗口顶出屏幕；
 *   3. 算出来比最小边长还小 → 不动，别缩成一条。
 * 量窗口尺寸、调 resizeTo 那一步在 wall.js 的 relockViewport()。 */

/* 容差 0.5%：946 高的视口里 1px 取整误差是 0.05%，而 0.5% 对应的 letterbox 只有 2~3px，
   肉眼看不出来；留这点余量是为了让 resizeTo 的整数取整不会反复触发下一轮 */
export const FIT_TOLERANCE = 0.005;

/* 再小就没有直播的意义了（竖屏 200x356 已经是一条缝），宁可不锁 */
export const FIT_MIN_SIDE = 200;

/* 画布帧的宽高比；脏数据 / 过瘦过胖返回 0（宁可不锁，也不去猜） */
export function frameRatio(frame) {
  const w = Number(frame && frame.width) || 0;
  const h = Number(frame && frame.height) || 0;
  if (!(w > 0 && h > 0)) return 0;
  const r = w / h;
  if (!(r > 0.1 && r < 10)) return 0;
  return r;
}

/* 视口比例是否已经和画布一致（容差内） */
export function ratioMatches(width, height, ratio, tolerance) {
  const w = Number(width) || 0;
  const h = Number(height) || 0;
  const r = Number(ratio) || 0;
  if (!(w > 0 && h > 0 && r > 0)) return false;
  const tol = Number(tolerance) > 0 ? Number(tolerance) : FIT_TOLERANCE;
  return Math.abs(w / h - r) / r <= tol;
}

/* 算目标视口。返回 { width, height }（不含窗框）或 null（不用动）。
 *
 * opts = {
 *   width, height,          当前视口（window.innerWidth / innerHeight）
 *   frame: { width, height }, 画布像素尺寸（wall_state.canvasFrame）
 *   frameWidth, frameHeight, 窗框厚度（outerWidth-innerWidth，负数当 0）
 *   maxWidth, maxHeight,     屏幕可用区（screen.availWidth / availHeight，0 = 不限）
 *   tolerance, minSide       可选覆盖
 * }
 */
export function lockViewport(opts) {
  const o = opts || {};
  const w = Number(o.width) || 0;
  const h = Number(o.height) || 0;
  if (!(w > 0 && h > 0)) return null;
  const ratio = frameRatio(o.frame);
  if (!ratio) return null;
  const tol = Number(o.tolerance) > 0 ? Number(o.tolerance) : FIT_TOLERANCE;
  if (ratioMatches(w, h, ratio, tol)) return null;
  const minSide = Number(o.minSide) > 0 ? Number(o.minSide) : FIT_MIN_SIDE;
  const fw = Math.max(0, Number(o.frameWidth) || 0);
  const fh = Math.max(0, Number(o.frameHeight) || 0);
  /* 视口上限：屏幕可用区减掉窗框，而且不比现在大（只缩不放） */
  let maxW = w;
  let maxH = h;
  const availW = Number(o.maxWidth) || 0;
  const availH = Number(o.maxHeight) || 0;
  if (availW > 0) maxW = Math.min(maxW, availW - fw);
  if (availH > 0) maxH = Math.min(maxH, availH - fh);
  if (!(maxW > 0 && maxH > 0)) return null;
  /* 按画布比例 contain 进 maxW × maxH：高度是唯一自由变量，宽跟着比例走。
     floor 高度保证宽不会因为取整顶破 maxW。 */
  const outH = Math.floor(Math.min(maxH, maxW / ratio));
  const outW = Math.round(Math.min(maxW, outH * ratio));
  if (!(outW > 0 && outH > 0)) return null;
  if (outW < minSide || outH < minSide) return null;
  if (outW === w && outH === h) return null;
  return { width: outW, height: outH };
}
