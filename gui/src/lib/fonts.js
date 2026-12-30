/* 挂件 / 画布文字可用的字体。
 *
 * 和 wall.py 的 @font-face 同一批文件（gui/public/fonts 下的真字体），
 * 别再写「雅黑 / 楷体」这类假回退——2026-12 用户反馈过「预览里显示的字体和设置的不一致」。
 * 绿幕窗口按 value 读同名 @font-face（WallNoto / WallHanyi …），画布预览直接用 css。 */
export const WALL_FONTS = [
  { value: 'noto', label: '思源黑体', css: '"WallNoto", "Noto Sans SC", "Microsoft YaHei", sans-serif' },
  { value: 'hanyi', label: '汉仪萝卜头', css: '"WallHanyi", "Microsoft YaHei", sans-serif' },
  { value: 'zihun', label: '字魂字言自画体', css: '"WallZihun", "Microsoft YaHei", sans-serif' },
  { value: 'shanhai', label: '山海通梦乐园体', css: '"WallShanhai", "Microsoft YaHei", sans-serif' },
  { value: 'mashan', label: '马善政毛笔楷书', css: '"WallMashan", "KaiTi", serif' },
  { value: 'douyin', label: '抖音美好体', css: '"WallDouyin", "Microsoft YaHei", sans-serif' },
  { value: 'douyu', label: '斗鱼追光体', css: '"WallDouyu", "Microsoft YaHei", sans-serif' },
  { value: 'qiantu', label: '千字小兔体', css: '"WallQiantu", "Microsoft YaHei", sans-serif' },
  { value: 'jianghu', label: '江湖古风体', css: '"WallJianghu", "KaiTi", serif' },
];

export const FONT_KEYS = WALL_FONTS.map((f) => f.value);

export function fontCss(key) {
  return (WALL_FONTS.find((f) => f.value === key) || WALL_FONTS[0]).css;
}
