/* 关键词 / 礼物视频动作的「显示方式」+「转场方式」选项（2026-12-26 用户）。
 *
 * 转场表直接复用 fxModel.js 的 TRANS_PRESETS：和素材入场转场 / 绿幕窗口是同一套 key，
 * 这里只补「显示方式」的 4 档（空串 = 跟随全局 video_sync.video_frame）和归一化函数。
 * 弹窗、保存与预览都走这几个函数，避免前后端各写一套白名单。
 */
import { TRANS_PRESETS } from './fxModel.js';

export const VIDEO_FRAME_OPTIONS = [
  { value: '', label: '跟随全局设置' },
  { value: 'full', label: '铺满窗口（裁切）' },
  { value: 'contain', label: '完整显示（留边）' },
  { value: 'avatar', label: '数字人框内' },
];
export const VIDEO_TRANS_OPTIONS = TRANS_PRESETS;
export const VIDEO_FRAME_KEYS = VIDEO_FRAME_OPTIONS.map((o) => o.value);
export const VIDEO_TRANS_KEYS = VIDEO_TRANS_OPTIONS.map((t) => t.key);

export function normalizeVideoFrame(value) {
  const text = String(value == null ? '' : value).trim().toLowerCase();
  return VIDEO_FRAME_KEYS.includes(text) ? text : '';
}
export function normalizeVideoTrans(value) {
  const text = String(value == null ? '' : value).trim().toLowerCase();
  return VIDEO_TRANS_KEYS.includes(text) ? text : 'none';
}
export function videoFrameLabel(value) {
  const key = normalizeVideoFrame(value);
  const hit = VIDEO_FRAME_OPTIONS.find((o) => o.value === key);
  return hit ? hit.label : '跟随全局设置';
}
export function videoTransLabel(value) {
  const key = normalizeVideoTrans(value);
  const hit = VIDEO_TRANS_OPTIONS.find((t) => t.key === key);
  return hit ? hit.label : '无';
}
