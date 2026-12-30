/* 素材效果模型对 GUI 的薄封装（同 lib/stageModel.js 的做法）。
 *
 * 真身只有一份：src/app/video/wall_page/fx-model.js（绿幕窗口 /wall 用 ES module 加载）。
 * 这里不复制任何表或算法，只把同一份模块再导出；Vite 构建时一起打进 dist，
 * 运行期「预览看到的滤镜 / 蒙版 / 转场」与「绿幕窗口播出来的」必须是同一份规则。
 */
export * from '../../../src/app/video/wall_page/fx-model.js';
