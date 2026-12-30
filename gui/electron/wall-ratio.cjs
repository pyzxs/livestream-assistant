/* 绿幕窗口的「等比例缩放」——纯函数，主进程 require 它，测试直接 import。
 *
 * 背景（2026-08 主播反馈）：窗口设成竖屏 720×1280（9:16），用鼠标把窗口那一边拖窄之后，
 * 窗口就变成了个胖矩形，而页面里的视频仍然按画布比例 contain 居中，于是左右各露出一条
 * 透明带（直播伴侣捕获出来就是黑边 / 空气）。
 * 宽度或高度**单独**变化的窗口，比例必然跑掉，页面再怎么排都只能留边；
 * 所以这里在窗口层就把比例锁死：无论拖四角还是拖某一条边，只认那个方向上幅度更大的
 * 分量来决定新尺寸，另一个分量按比例算出来，并且锚住没被拖的对边。
 *
 * 约定：
 * - ratio = 宽 / 高（画布比例，比如 720×1280 → 0.5625）；非正数 / 非有限数视为「比例未知」，
 *   此时 lockBounds() 原样返回，主进程就当没开比例锁（老配置兜底）。
 * - 所有返回值都是整数像素（Electron 的 setBounds 不收小数）。
 */
'use strict';

const DEFAULT_MIN = { width: 240, height: 180 };

function num(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

/* 宽高比：拿 width / height；任何一个不是正数就当未知（返回 0）。
 * 太扁 / 太瘦（< 1:20 或 > 20:1）也当脏数据，免得算出 0 像素的窗口。 */
function ratioOf(size) {
  if (!size || typeof size !== 'object') return 0;
  const w = num(size.width, 0);
  const h = num(size.height, 0);
  if (!(w >= 1) || !(h >= 1)) return 0;
  const r = w / h;
  return r > 0.05 && r < 20 ? r : 0;
}

function normMin(min) {
  const m = min && typeof min === 'object' ? min : DEFAULT_MIN;
  return {
    width: Math.max(1, Math.round(num(m.width, DEFAULT_MIN.width))),
    height: Math.max(1, Math.round(num(m.height, DEFAULT_MIN.height))),
  };
}

function rectOf(rect, fallback) {
  const src = rect && typeof rect === 'object' ? rect : null;
  const back = fallback || { x: 0, y: 0, width: 0, height: 0 };
  return {
    x: Math.round(num(src && src.x, back.x)),
    y: Math.round(num(src && src.y, back.y)),
    width: Math.max(1, Math.round(num(src && src.width, back.width))),
    height: Math.max(1, Math.round(num(src && src.height, back.height))),
  };
}

/* 把 (width, height) 修正成画布比例下的合法尺寸。
 * prefer='height' 表示「高度是主播拖出来的那个数，别动它，反算宽度」（默认按宽度反算高度）。
 * 幂等：修正过的尺寸再传进来不会变，主进程 resize 兜底纠正因此不会和拖动打架。
 * 比例未知时原样返回，只做取整。 */
function fitSize(width, height, ratio, min, prefer) {
  const r = Number(ratio);
  const w0 = Math.max(1, Math.round(num(width, 0)));
  const h0 = Math.max(1, Math.round(num(height, 0)));
  if (!(r > 0) || !Number.isFinite(r)) return { width: w0, height: h0 };
  const m = normMin(min);
  let w = prefer === 'height' ? Math.max(1, Math.round(h0 * r)) : w0;
  let h = prefer === 'height' ? h0 : Math.max(1, Math.round(w0 / r));
  if (w < m.width) {
    w = m.width;
    h = Math.max(1, Math.round(w / r));
  }
  if (h < m.height) {
    h = m.height;
    w = Math.max(1, Math.round(h * r));
  }
  return { width: w, height: h };
}

/* 把 Electron 的 will-resize 结果锁进画布比例。
 * - bounds：窗口当前（拖动前）的 bounds
 * - next：系统算出来的新 bounds
 * - edge：WillResizeDetails.edge（'left' / 'right' / 'top' 没有，角是 'top-left' / 'bottom-right' …）
 * 返回锁好比例的 bounds（保留不该动的 x / y），主进程 preventDefault() 后拿它 setBounds()。 */
function lockBounds(bounds, next, edge, ratio, min) {
  const b = rectOf(bounds);
  const n = rectOf(next, b);
  const r = Number(ratio);
  if (!(r > 0) || !Number.isFinite(r)) return { x: n.x, y: n.y, width: n.width, height: n.height };
  const m = normMin(min);
  const e = String(edge == null ? '' : edge).toLowerCase();
  const onLeft = e.indexOf('left') >= 0;
  const onTop = e.indexOf('top') >= 0;
  /* 拖角时两个方向一起变：谁变得多就听谁的（用相对幅度，免得宽高基数不同时误判）。
   * 拖单边时只有一个方向变，天然落到正确的分支上。 */
  const dw = Math.abs(n.width - b.width) / Math.max(1, b.width);
  const dh = Math.abs(n.height - b.height) / Math.max(1, b.height);
  const size = dw >= dh
    ? fitSize(n.width, n.height, r, m, 'width')
    : fitSize(n.width, n.height, r, m, 'height');
  /* 锚住没被拖的那一侧：拖左边 → 右边不动，拖上边 → 下边不动。 */
  const x = onLeft ? b.x + b.width - size.width : b.x;
  const y = onTop ? b.y + b.height - size.height : b.y;
  return { x: Math.round(x), y: Math.round(y), width: size.width, height: size.height };
}

module.exports = { ratioOf, fitSize, lockBounds, DEFAULT_MIN };
