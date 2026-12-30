/* 直播间画布（Vue）对 stage-model.js 的薄封装。
 *
 * 真身只有一份：src/app/video/wall_page/stage-model.js（绿幕窗口 /wall 用 ES module 加载）。
 * 这里不复制任何判定逻辑，只把同一份模块再导出；Vite 构建时把它一起打进 dist，
 * 运行期两边（编辑器 / 挂件）算出来的显隐结果必须一致。
 */
export { avatarView, fillAlphaHoles, idleView, keySolid } from '../../../src/app/video/wall_page/stage-model.js';
