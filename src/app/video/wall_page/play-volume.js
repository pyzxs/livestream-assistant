/* 中控台「音频效果控制 › 播放音量」（audio.effects.volume，0~2.0）的纯计算。
 * 绿幕窗口的 wall_state.playVolume 下发这个值；队列视频 / 画布视频素材都乘这一层
 * （以前队列视频只看 video_sync.volume，界面上根本没有那一项，所以这一格改了视频没反应）。
 * 数字人自己的口播 / 缓存片不走这里（见 wall.js 的 dhClip / dhVideo）。
 * 单独成模块是为了让 Node 测试能直接 import（和 hud-display.js / stage-model.js 同一种做法）。 */

/* 脏值（空 / NaN / 非数字）回落 1.0，越界夹进 0~2.0，和后端 VideoSync._play_volume 同口径。 */
export function clampPlayVolume(value) {
  if (value === null || value === undefined || value === '') return 1;
  var n = Number(value);
  if (!isFinite(n)) return 1;
  return Math.max(0, Math.min(2, n));
}

/* 一条视频最终该乘多少：全局播放音量 × 这条自己的相对音量（图层音量 0~100 → 0~1）。 */
export function videoGainOf(effectVolume, base) {
  var b = (base === null || base === undefined || base === '') ? 1 : Number(base);
  if (!isFinite(b)) b = 1;
  b = Math.max(0, Math.min(1, b));
  return clampPlayVolume(effectVolume) * b;
}
