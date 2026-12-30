/* 直播窗口悬浮工具栏的「显示比率」滑条 —— 纯逻辑，不碰 DOM，绿幕窗口和本机测试共用。
 *
 * 2026-12-08 用户（截图圈住工具栏里那条滑条）：
 *   「直播窗口，悬浮工具中这个是控制窗口显示大小的比率」
 *   「自适应，25% 50% 100% 125% 150% 200%」
 *
 * 语义：改的是**窗口本身的大小**，不是窗口里的画面内容。窗口按配置的画布宽高等比缩放，
 * 宽高比不变（直播伴侣窗口捕获不会被裁歪）。100% = 「画面宽高」里配的基准尺寸；
 * 自适应 = 在屏幕可用区域内等比缩小（基准本来就放得下就不放大）。
 *
 * 窗口有最小尺寸（Electron 那边 minWidth 240 / minHeight 180），25% 一档在竖屏 / 小基准上
 * 会小于最小值，这里统一按「先保比例、再顶到最小边」算，别让窗口被系统夹成非比例尺寸。
 */

export const DISPLAY_RATIOS = [
  { key: 'fit', pct: 0, label: '自适应' },
  { key: '0.25', pct: 25, label: '25%' },
  { key: '0.5', pct: 50, label: '50%' },
  { key: '1', pct: 100, label: '100%' },
  { key: '1.25', pct: 125, label: '125%' },
  { key: '1.5', pct: 150, label: '150%' },
  { key: '2', pct: 200, label: '200%' },
];

/* 默认 100%：和「画面宽高」配的尺寸一模一样，首次打开不改变窗口大小 */
export const DISPLAY_DEFAULT = '1';

/* Electron 绿幕窗口的最小尺寸（main.cjs 的 WALL_MIN）；浏览器里也按这个下限兜 */
export const WALL_MIN = { width: 240, height: 180 };

function baseSize(base) {
  var w = Number(base && base.width) || 0;
  var h = Number(base && base.height) || 0;
  return w > 0 && h > 0 ? { width: w, height: h } : null;
}

/* 档位在表里的下标；不认识的 key 返回 -1 */
export function ratioIndexOf(key) {
  var text = String(key == null ? '' : key).trim();
  for (var i = 0; i < DISPLAY_RATIOS.length; i++) {
    if (DISPLAY_RATIOS[i].key === text) return i;
  }
  return -1;
}

/* 滑条右边那行小字：自适应 / 25% / …；不认识的 key 返回空串 */
export function displayLabel(key) {
  var idx = ratioIndexOf(key);
  return idx >= 0 ? DISPLAY_RATIOS[idx].label : '';
}

/* 百分比系数（0.25 / 1 / 2）；fit 和无意义的值返回 0 */
export function displayRatio(key) {
  var idx = ratioIndexOf(key);
  if (idx < 0 || DISPLAY_RATIOS[idx].key === 'fit') return 0;
  var n = Number(DISPLAY_RATIOS[idx].key);
  return n > 0 ? n : 0;
}

/* 按显示比率算目标窗口尺寸（CSS 像素）。
 *
 * base = { width, height } 基准（wall_state.canvasFrame，即「画面宽高」配的尺寸）
 * key  = 'fit' 或 0.25 / 0.5 / 1 / 1.25 / 1.5 / 2
 * maxWidth / maxHeight = 屏幕可用区（自适应用；0 / 读不出来就按基准）
 *
 * 返回 { width, height } 或 null（基准坏了 / key 不认识）。比例保持不变，最小尺寸按
 * 较紧的那一边等比顶上去。 */
export function displaySize(base, key, maxWidth, maxHeight) {
  var size = baseSize(base);
  if (!size) return null;
  var k;
  if (String(key) === 'fit') {
    var maxW = Number(maxWidth) || 0;
    var maxH = Number(maxHeight) || 0;
    k = maxW > 0 && maxH > 0
      ? Math.min(maxW / size.width, maxH / size.height, 1)
      : 1;
  } else {
    k = displayRatio(key);
    if (!(k > 0)) return null;
  }
  var width = size.width * k;
  var height = size.height * k;
  /* 最小尺寸：两边都要 >= WALL_MIN，又不能把比例改掉，只能按更紧的那一边等比放大 */
  var minK = Math.max(WALL_MIN.width / width, WALL_MIN.height / height, 1);
  width = Math.max(WALL_MIN.width, Math.round(width * minK));
  height = Math.max(WALL_MIN.height, Math.round(height * minK));
  return { width: width, height: height };
}
