/* 素材效果模型（GUI 预览 / 绿幕窗口共用一份，2026-12）
 *
 * 为什么单独拎出来：预览画布（gui/src/lib/canvas.js）和绿幕窗口（wall_page/wall.js）
 * 是两个渲染器、两套 DOM，但「滤镜 / 画质 / 蒙版 / 入场转场」的效果必须一模一样，
 * 否则主播在设置里调了半天，窗口上什么都没变（用户 2026-12 报的正是这个）。
 * 所以表（CAMERA_FILTERS / MASK_PRESETS / TRANS_PRESETS）与算法（filterCssOf / maskCssOf）
 * 只有这一份：GUI 侧 gui/src/lib/fxModel.js 是薄封装，wall.js 用 ES module 直接引。
 *
 * 纯函数 + 字面量表，不 import 任何东西、不碰 DOM：绿幕窗口是原样加载的，过不了打包器。
 *
 * 2026-12 用户：「摄像头设置上面圈起来的功能去掉」——美颜（美白 / 磨皮 / 清晰锐化）与美妆（风格整妆）
 * 这两节整块删掉了，所以这里的 MAKEUP_STYLES 表和 beauty / makeup / clarity 三个分支一起删除。
 * 滤镜预设里的 blur（焕肤 / 柔和 / 奶油…）留着，那是滤镜自己的柔化，不是美颜。
 */

/* 数值收敛：主界面 canvas.js 也直接用它（导出给 GUI 侧薄封装 re-export） */
export function clampNum(value, lo, hi, dft = 0) {
  const n = Number(value);
  if (!Number.isFinite(n)) return dft;
  return Math.max(lo, Math.min(hi, n));
}

/* 滤镜（2026-12 用户：「滤镜设置」+ 直播伴侣「滤镜设置」截图：圆形色卡网格 无/原生/焕肤…/曲奇）
 * 直播伴侣那边每一格是一张调好的 LUT 图，浏览器里没有 LUT 接口，但滤镜本来就能用 CSS filter 表示，
 * 所以这一栏**是真功能**：每个预设 = 一组色调系数（tone，见下），强度 0~100 缩放它。
 * tone：b 亮度 / c 对比 / s 饱和 / sep 棕褐 / hue 色相偏转(deg) / gray 灰度 / blur 柔化(px)，
 * 都是「相对中性」的系数；组合顺序固定（见 filterCssOf）：b → c → s → gray → sep → hue → blur。
 * c1/c2 是弹窗里那枚圆形色卡的渐变两端（截图里的缩略图是模特脸，这里用同一色系的渐变色块代替）。
 *
 * ⚠️ 数值口径（2026-12-03 用户：「设置后没看到什么变化」）：
 * 第一版每格只给了 ±3%~9% 的微调，相邻两格在肉眼里完全一样——主播选了滤镜以为坏了。
 * 现在每一格至少在两三个维度上拉开（亮度 ±5%~26%、饱和 0.60~1.35、色相 ±4°~18°、柔化 ≤1.4px），
 * 并且拿真实人像图逐格渲染对照过：26 格两两可辨，「无」与任意一格一眼能看出区别。
 * 再改数值请沿用这个量级，别再退回个位数百分比——那在视频里等于没效果。
 * legacy:true 的几条是旧版 9 档滤镜的名字，新界面不再列出，但保留下来以免老配置读回来变成「无」。 */
export const CAMERA_FILTERS = [
  { key: 'none', label: '无' },
  { key: 'natural', label: '原生', tone: { b: 1.06, c: 1.05, s: 1.10, sep: 0.03 }, c1: '#f5e2d3', c2: '#d9b49a' },
  { key: 'glow', label: '焕肤', tone: { b: 1.14, c: 1.00, s: 1.10, sep: 0.04, blur: 1.0 }, c1: '#fff2ec', c2: '#f0c6b4' },
  { key: 'coldwhite', label: '冷白皮', tone: { b: 1.18, c: 1.02, s: 0.72, hue: -8 }, c1: '#eef4ff', c2: '#c3d5ea' },
  { key: 'porcelain', label: '粉瓷', tone: { b: 1.14, c: 1.00, s: 0.85, sep: 0.12, hue: -8 }, c1: '#ffeef0', c2: '#f2c3c9' },
  { key: 'holiday', label: '假日', tone: { b: 1.08, c: 1.08, s: 1.25, sep: 0.16 }, c1: '#fff1d6', c2: '#f0c98a' },
  { key: 'normal', label: '正常', tone: { b: 1.05, c: 1.04, s: 1.04 }, c1: '#eef0f2', c2: '#c9cdd2' },
  { key: 'fair', label: '白皙', tone: { b: 1.18, c: 1.02, s: 0.82 }, c1: '#f7fbff', c2: '#dee9f2' },
  { key: 'oxygen', label: '轻氧', tone: { b: 1.14, c: 1.02, s: 1.10, sep: 0.05, hue: 3 }, c1: '#f4fbff', c2: '#d6e8ef' },
  { key: 'snow', label: '超白', tone: { b: 1.26, c: 1.02, s: 0.60 }, c1: '#ffffff', c2: '#eaeef2' },
  { key: 'soft', label: '柔和', tone: { b: 1.14, c: 0.98, s: 0.85, sep: 0.12, blur: 1.4 }, c1: '#f6f0ee', c2: '#dcd0cb' },
  { key: 'tipsy', label: '微醺', tone: { b: 1.06, c: 1.02, s: 1.25, sep: 0.14, hue: -12 }, c1: '#ffe4dd', c2: '#e8a79a' },
  { key: 'firstlove', label: '初恋', tone: { b: 1.10, c: 0.98, s: 1.10, sep: 0.12, hue: -10 }, c1: '#fff0f2', c2: '#f3c8cf' },
  { key: 'cream', label: '奶油', tone: { b: 1.14, c: 0.96, s: 0.95, sep: 0.22, blur: 0.3 }, c1: '#fff4e2', c2: '#e8d2b0' },
  { key: 'pure', label: '清纯', tone: { b: 1.10, c: 1.04, s: 0.90, hue: -4 }, c1: '#f7fbf7', c2: '#dfe9e2' },
  { key: 'frost', label: '白雪', tone: { b: 1.16, c: 1.04, s: 0.70, hue: -6 }, c1: '#f4fbff', c2: '#cddde8' },
  { key: 'mousse', label: '慕斯', tone: { b: 1.14, c: 0.98, s: 0.78, sep: 0.12, blur: 0.6 }, c1: '#f2ece6', c2: '#cfc2b6' },
  { key: 'extra', label: '非凡', tone: { b: 1.00, c: 1.22, s: 1.10, sep: 0.05 }, c1: '#f0f2f6', c2: '#b8bfc9' },
  { key: 'lively', label: '活泼', tone: { b: 1.08, c: 1.08, s: 1.35, sep: 0.06 }, c1: '#fff2e0', c2: '#f0b98a' },
  { key: 'origin', label: '初心', tone: { b: 1.08, c: 1.02, s: 1.08, sep: 0.08 }, c1: '#f6f2ee', c2: '#d8cfc6' },
  { key: 'rose', label: '蔷薇', tone: { b: 1.06, c: 1.04, s: 1.22, sep: 0.16, hue: -18 }, c1: '#ffe6ea', c2: '#e59aa6' },
  { key: 'touching', label: '动人', tone: { b: 1.07, c: 1.02, s: 1.12, sep: 0.14, hue: -10, blur: 0.3 }, c1: '#ffeaea', c2: '#ecacae' },
  { key: 'japan', label: '日系', tone: { b: 1.18, c: 0.96, s: 0.80, sep: 0.12, hue: 6, blur: 0.4 }, c1: '#f6fbf6', c2: '#d4ded6' },
  /* 蓝调：真·冷蓝要「整幅换成蓝灰」（sepia 把颜色压成单色调，再转到蓝），
     只靠 hue-rotate 小角度的话人脸会被转成粉色，反倒不是蓝调 */
  { key: 'blues', label: '蓝调', tone: { b: 1.02, c: 1.10, s: 0.85, sep: 0.24, hue: 188 }, c1: '#e8f0ff', c2: '#9fb6d8' },
  { key: 'milky', label: '奶灰', tone: { b: 1.16, c: 0.90, s: 0.62, gray: 0.08 }, c1: '#f0f0ee', c2: '#bdbdba' },
  { key: 'deep', label: '深邃', tone: { b: 0.94, c: 1.24, s: 0.95, sep: 0.02, hue: -6 }, c1: '#e6e9f0', c2: '#7f8896' },
  { key: 'cookie', label: '曲奇', tone: { b: 1.05, c: 1.06, s: 1.00, sep: 0.35 }, c1: '#f3e6d2', c2: '#c2a37c' },
  /* 旧版 9 档里剩下的 6 条，界面上不再出现 */
  { key: 'bright', label: '明亮', legacy: true, tone: { b: 1.16, c: 1.05 }, c1: '#ffffff', c2: '#d8d8d8' },
  { key: 'warm', label: '暖色', legacy: true, tone: { s: 1.18, sep: 0.28 }, c1: '#ffeccc', c2: '#e0a460' },
  { key: 'cool', label: '冷色', legacy: true, tone: { s: 1.06, hue: -14 }, c1: '#e6f0ff', c2: '#9ab4d6' },
  { key: 'film', label: '胶片', legacy: true, tone: { c: 1.16, s: 0.78, sep: 0.12 }, c1: '#efe6d6', c2: '#b0a08a' },
  { key: 'vivid', label: '鲜艳', legacy: true, tone: { s: 1.55, c: 1.10 }, c1: '#fff0d0', c2: '#e08a50' },
  { key: 'mono', label: '黑白', legacy: true, tone: { c: 1.10, gray: 1 }, c1: '#f0f0f0', c2: '#707070' },
];

/* 素材 ›「滤镜效果 / 蒙版 / 转场效果」（2026-12 用户：素材列表 ⋯ 菜单截图）
 * 滤镜：直接复用 CAMERA_FILTERS 那套 tone（图片和视频一样是像素，CSS filter 真生效）。
 * 蒙版：CSS clip-path，做得了几何形状；「按发丝 / 人脸抠出来」的羽化蒙版要分割模型，这里没有。
 * 转场：素材出现时（拖进画布 / 切回场景 / 保存后重绘）播一次 CSS 入场动画。
 * 三项对所有素材类型都成立（2026-12 用户：「所有素材选项点击...都上上图的选项，仅仅是设置弹窗不同」）：
 * 滤镜 / 蒙版是 CSS filter 与 clip-path，文字、音频卡片、数字人取景框一样套得上。 */
/* 蒙版（2026-12 用户：「上图圆形蒙版」）：圆形 / 椭圆要「真正的圆 + 可调」。
 * 老写法 circle(50% at 50% 50%) 是 CSS 的百分比半径，按「对角线」算——竖屏素材（比如 507×901 的数字人）
 * 半径会超过宽度，左右被裁成直边、上下留两道大弧，看着既不是圆也不是椭圆（用户截图就是那个样子）。
 * 现在：
 *   - 圆形按「最短边」取直径（inside 圆），椭圆按整框铺满，两者都能缩到 20%~100%；
 *   - 半径仍写成百分比（横向按框宽、纵向按框高），圆形换算出来的两个百分比在像素上相等 —— 缩放不用重算；
 *   - 圆心 maskX / maskY、边缘羽化 maskFeather 都跟着图层走（fx-model 是唯一一份表）。
 * 圆 / 椭圆的 clip-path 由 maskStyleOf 现算（要框的像素宽高），其它几何形状仍是固定 path。 */
export const MASK_PRESETS = [
  { key: 'none', label: '无' },
  { key: 'round', label: '圆角', path: 'inset(0 round 8%)' },
  { key: 'circle', label: '圆形', shape: 'circle' },
  { key: 'ellipse', label: '椭圆', shape: 'ellipse' },
  { key: 'diamond', label: '菱形', path: 'polygon(50% 0%, 100% 50%, 50% 100%, 0% 50%)' },
  { key: 'hexagon', label: '六边形', path: 'polygon(25% 3%, 75% 3%, 100% 50%, 75% 97%, 25% 97%, 0% 50%)' },
  {
    key: 'star',
    label: '五角星',
    path: 'polygon(50% 0%, 62% 33%, 98% 35%, 70% 57%, 79% 90%, 50% 71%, 21% 90%, 30% 57%, 2% 35%, 38% 33%)',
  },
];

/* 入场转场（素材出现 / 换场景时播一次）。cls 是预览画布用的类名（canvas.css 的 mt-tr-*），
 * 绿幕窗口不认 cls，它按 key 自己拼 scn-tr-<key>（wall.css 末尾同形），两边靠这张表的 key 对齐。
 * 2026-12-03 用户：「所有组件转场效果再增加一些」——原来 9 条（无 + 8 个效果），
 * 再补 10 条（下滑入 / 斜滑入 / 旋转进入 / 横向翻转 / 纵向翻转 / 弹入 / 坠落 / 摇摆 / 灰度淡入 / 闪白），
 * 现在共 19 条 = 无 + 18 个效果；按「位移 → 缩放 / 旋转 / 翻转 → 弹性 → 色调」排，同一族的挨在一起。
 * 全部只用 transform / opacity / filter：蒙版的 clip-path 在内外两层各有归属，
 * 再拿 clip-path 做擦除会和蒙版打架（窗口里蒙版就在外盒上），所以不做擦除类。
 * 关键帧一律从「偏出去的样子」回到元素自己的样子，不加 fill-mode（见各端的 CSS）。 */
export const TRANS_PRESETS = [
  { key: 'none', label: '无' },
  { key: 'fade', label: '淡入', cls: 'mt-tr-fade' },
  { key: 'zoomin', label: '放大', cls: 'mt-tr-zoomin' },
  { key: 'zoomout', label: '缩小', cls: 'mt-tr-zoomout' },
  { key: 'left', label: '左滑入', cls: 'mt-tr-left' },
  { key: 'right', label: '右滑入', cls: 'mt-tr-right' },
  { key: 'up', label: '上滑入', cls: 'mt-tr-up' },
  { key: 'down', label: '下滑入', cls: 'mt-tr-down' },
  { key: 'corner', label: '斜滑入', cls: 'mt-tr-corner' },
  { key: 'spin', label: '旋转淡入', cls: 'mt-tr-spin' },
  { key: 'spinin', label: '旋转进入', cls: 'mt-tr-spinin' },
  { key: 'flipx', label: '横向翻转', cls: 'mt-tr-flipx' },
  { key: 'flipy', label: '纵向翻转', cls: 'mt-tr-flipy' },
  { key: 'bounce', label: '弹入', cls: 'mt-tr-bounce' },
  { key: 'drop', label: '坠落', cls: 'mt-tr-drop' },
  { key: 'swing', label: '摇摆', cls: 'mt-tr-swing' },
  { key: 'blur', label: '模糊淡入', cls: 'mt-tr-blur' },
  { key: 'gray', label: '灰度淡入', cls: 'mt-tr-gray' },
  { key: 'flash', label: '闪白', cls: 'mt-tr-flash' },
];

/* 画质 + 滤镜 → 一条 CSS filter。0 就整段不出，免得留下 filter:none 这种堆砌。
 * 强度 k（0~1）缩放出品预设那部分，画质四轴是各自的绝对值。
 *（美颜 / 美妆 / 清晰锐化那一批参数已随「美型设置」「美妆设置」两节一起删掉，这里不再有 beauty / makeup / clarity 分支）
 *
 * 预设内部的拼接顺序固定为 b → c → s → gray → sep → hue → blur（和表里的注释一致）：
 * CSS filter 是从左往右依次作用的，sep 放在 hue 前面才能得到「先压成单色调、再整体转色」的
 * 蓝调 / 曲奇这类效果；反过来的话 hue 只转原始色相，单独转不出单色调。 */
export function filterCssOf(layer) {
  const l = layer || {};
  const num = (v, dft) => (Number.isFinite(Number(v)) ? Number(v) : dft);
  const k = clampNum(num(l.filterStrength, 100), 0, 100, 100) / 100;
  const parts = [];
  const n = (v) => String(Math.round(v * 1000) / 1000);

  /* 画质（调整画质那四根轴） */
  const bright = clampNum(num(l.qBright, 100), 40, 200, 100) / 100;
  const contrast = clampNum(num(l.qContrast, 100), 40, 200, 100) / 100;
  const sat = clampNum(num(l.qSaturate, 100), 0, 200, 100) / 100;
  const warm = clampNum(num(l.qWarm, 0), -100, 100, 0) / 100;
  if (bright !== 1) parts.push('brightness(' + n(bright) + ')');
  if (contrast !== 1) parts.push('contrast(' + n(contrast) + ')');
  if (sat !== 1) parts.push('saturate(' + n(sat) + ')');
  if (warm > 0) parts.push('sepia(' + n(warm * 0.3) + ')', 'saturate(' + n(1 + warm * 0.1) + ')');
  else if (warm < 0) parts.push('hue-rotate(' + n(warm * 12) + 'deg)', 'saturate(' + n(1 + warm * -0.06) + ')');

  /* 滤镜预设（强度 k 缩放整组色调；k = 0 时整段不出） */
  const fKey = CAMERA_FILTERS.some((f) => f.key === l.filterKey) ? l.filterKey : 'none';
  const fStyle = CAMERA_FILTERS.find((f) => f.key === fKey);
  if (fStyle && fStyle.tone && k > 0) {
    const t = fStyle.tone;
    const mix = (v) => 1 + (v - 1) * k;
    if (t.b) parts.push('brightness(' + n(mix(t.b)) + ')');
    if (t.c) parts.push('contrast(' + n(mix(t.c)) + ')');
    if (t.s) parts.push('saturate(' + n(mix(t.s)) + ')');
    if (t.gray) parts.push('grayscale(' + n(t.gray * k) + ')');
    if (t.sep) parts.push('sepia(' + n(t.sep * k) + ')');
    if (t.hue) parts.push('hue-rotate(' + n(t.hue * k) + 'deg)');
    /* 柔化：整幅轻微高斯模糊——焕肤 / 柔和 / 奶油 / 慕斯 / 日系这几档靠它把画面压「软」，
       强度按 k 缩放虚化半径（这是滤镜自己的柔化，和已经删掉的美颜「磨皮」不是一回事） */
    if (t.blur) parts.push('blur(' + n(t.blur * k) + 'px)');
  }

  return parts.join(' ');
}

/* ───────────── 蒙版 / 入场转场：纯函数出口 ───────────── */
export function maskOf(layer) {
  return MASK_PRESETS.find((m) => m.key === (layer && layer.maskKey)) || null;
}

/* 圆 / 椭圆那三个可调参数的取值范围（界面滑杆与配置校验共用这一份；
 * gui/src/lib/canvas.js 的 normalizeLiveFields 也按它收敛脏配置）。 */
export const MASK_GEOM = {
  size: { key: 'maskSize', min: 20, max: 100, dft: 100 },   /* 直径（圆）/ 大小（椭圆），占短边或整框的百分比 */
  cx: { key: 'maskX', min: 0, max: 100, dft: 50 },          /* 圆心横向位置 */
  cy: { key: 'maskY', min: 0, max: 100, dft: 50 },          /* 圆心纵向位置 */
  feather: { key: 'maskFeather', min: 0, max: 90, dft: 0 }, /* 边缘羽化，占半径的百分比，0 = 硬边 */
};

/* 三个参数一律收敛到范围内：配置是手改 / 老版本来的也不能把蒙版算飞 */
export function maskGeomOf(layer) {
  const l = layer || {};
  const pick = (k) => {
    const g = MASK_GEOM[k];
    return clampNum(l[g.key], g.min, g.max, g.dft);
  };
  return { size: pick('size'), cx: pick('cx'), cy: pick('cy'), feather: pick('feather') };
}

/* 蒙版的参考框（像素）。圆形要按「短边」取直径，所以必须知道这个框在窗口里的真实宽高；
 * 传不进来就按正方形算（结果只是个不退化的兜底，两个渲染器都会传）。 */
function maskBox(box) {
  const b = box || {};
  const w = Number(b.w != null ? b.w : b.width);
  const h = Number(b.h != null ? b.h : b.height);
  return { w: w > 0 ? w : 1, h: h > 0 ? h : 1 };
}

/* 圆 / 椭圆的两个半径（百分比）+ 圆心：横向百分比按框宽、纵向按框高。
 * 圆形 = 短边的一半 × size%，换算成两个百分比后像素半径相等，所以画出来是正圆。 */
export function maskRadiiOf(layer, box) {
  const m = maskOf(layer);
  if (!m || !m.shape) return null;
  const g = maskGeomOf(layer);
  const b = maskBox(box);
  const k = g.size / 100;
  if (m.shape === 'circle') {
    const r = (Math.min(b.w, b.h) * k) / 2;
    return { rx: (r / b.w) * 100, ry: (r / b.h) * 100, cx: g.cx, cy: g.cy, feather: g.feather };
  }
  return { rx: 50 * k, ry: 50 * k, cx: g.cx, cy: g.cy, feather: g.feather };
}

/* 蒙版要挂的两条 CSS：
 *   clip → clip-path（硬边形状；固定 path 或圆 / 椭圆的 ellipse()）
 *   mask → -webkit-mask-image（只有羽化 > 0 才有：径向渐变从实心渐变到全透明）
 * 两个渲染器（预览画布 MtCanvasStage / 绿幕窗口 wall.js）都只走这一个出口，别各算一套。 */
export function maskStyleOf(layer, box) {
  const m = maskOf(layer);
  if (!m || m.key === 'none') return { clip: '', mask: '' };
  if (!m.shape) return { clip: m.path || '', mask: '' };
  const g = maskRadiiOf(layer, box);
  if (!g) return { clip: '', mask: '' };
  /* 小数位留 4 位：直径减半时 28.125 → 14.0625 要能原样写出来（3 位会被截成 14.063，
     两个半径在像素上就不再严格相等，圆会有一丁点偏） */
  const n = (v) => String(Math.round(v * 10000) / 10000);
  const at = n(g.cx) + '% ' + n(g.cy) + '%';
  const radii = n(g.rx) + '% ' + n(g.ry) + '%';
  const clip = 'ellipse(' + radii + ' at ' + at + ')';
  if (!(g.feather > 0)) return { clip: clip, mask: '' };
  /* 羽化：0~core% 不透明，core%~100% 渐变到全透明。core = 100 - feather，
     所以「羽化 0」和硬边完全重合，羽化越大边缘越柔（形状本身不变）。 */
  const core = Math.max(0, 100 - g.feather);
  return {
    clip: clip,
    mask: 'radial-gradient(ellipse ' + radii + ' at ' + at + ', #000 ' + n(core) + '%, transparent 100%)',
  };
}

/* clip-path 的值：空串表示不裁（老调用方还在用这个名字；圆形要传 box 才是正圆） */
export function maskCssOf(layer, box) {
  return maskStyleOf(layer, box).clip;
}
/* 羽化的 -webkit-mask-image：空串表示硬边，不用挂 */
export function maskImageOf(layer, box) {
  return maskStyleOf(layer, box).mask;
}
/* 入场转场的 key（none / 空 = 不放）；类名两边各自拼：预览 mt-tr-<key>、窗口 scn-tr-<key> */
export function transKeyOf(layer) {
  const k = String((layer && layer.transKey) || '');
  return TRANS_PRESETS.some((t) => t.key === k) && k !== 'none' ? k : '';
}
