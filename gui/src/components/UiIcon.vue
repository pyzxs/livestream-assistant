<template>
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" v-html="body"></svg>
</template>

<script setup>
import { computed } from 'vue';

const props = defineProps({ name: { type: String, default: 'dot' } });

const ICONS = {
  test: '<path d="M4 11v2a1 1 0 0 0 1 1h3l4 3V7L8 10H5a1 1 0 0 0-1 1z"/><path d="M16 8a5 5 0 0 1 0 8"/><path d="M19 5a9 9 0 0 1 0 14"/>',
  'volume-off': '<path d="M4 11v2a1 1 0 0 0 1 1h3l4 3V7L8 10H5a1 1 0 0 0-1 1z"/><path d="M17 9l4 6M21 9l-4 6"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  pause: '<rect x="7" y="5" width="3" height="14" rx="1"/><rect x="14" y="5" width="3" height="14" rx="1"/>',
  play: '<path d="M8 5l11 7-11 7z"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  monitor: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
  'monitor-off': '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4M4 3l16 16"/>',
  trash: '<path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
  /* 插入轮播池：列表 + 加号 */
  'list-plus': '<path d="M4 7h10M4 12h10M4 17h6"/><path d="M17 10v8M13 14h8"/>',
  check: '<path d="M5 12l4 4L19 6"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4z"/><path d="M13 7l4 4"/>',
  undo: '<path d="M9 7H5v4"/><path d="M5 11a8 8 0 1 1 2.3 6"/>',
  save: '<path d="M5 4h12l3 3v13H4V4z"/><path d="M8 4v6h8V4M8 20v-6h8v6"/>',
  'chevron-up': '<path d="M6 15l6-6 6 6"/>',
  'chevron-down': '<path d="M6 9l6 6 6-6"/>',
  send: '<path d="M21 3L3 10.5l7 3 3 7z"/><path d="M21 3l-9.5 9.5"/>',
  eye: '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/>',
  'eye-off': '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><path d="M4 3l16 18"/>',
  edit: '<path d="M4 20h4l10-10-4-4L4 16z"/><path d="M14 6l4 4"/>',
  /* 弹出独立窗口（挂件预览） */
  external: '<path d="M14 4h6v6"/><path d="M20 4l-8.5 8.5"/><path d="M19 14.5V19a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h4.5"/>',
  wand: '<path d="M4 20l10-10M13 5l1.5-2M19 8l2-1M17 12l2 1"/><path d="M6 14l4 4"/>',
  /* 过滤规则的类型列（2026-12 用户：「类型用图标表示」）：弹幕 = 气泡，昵称 = 人像 */
  message: '<path d="M4 4h16v12H8l-4 4z"/><path d="M8 9h8M8 12h5"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 20c0-4 4-6 8-6s8 2 8 6"/>',
  /* 播报内容四个页签（2026-12 用户：四个 tab 移到左侧并加图标） */
  enter: '<path d="M14 4h5v16h-5"/><path d="M3 12h11"/><path d="M10 8l4 4-4 4"/>',
  heart: '<path d="M12 20s-7-4.4-7-9a4 4 0 0 1 7-2.5A4 4 0 0 1 19 11c0 4.6-7 9-7 9z"/>',
  thumb: '<path d="M7 10v10H4V10h3z"/><path d="M7 10l4-6a2 2 0 0 1 2 2v3h4a2 2 0 0 1 2 2l-1 6a2 2 0 0 1-2 2H7"/>',
  shuffle: '<path d="M4 7h3l9 9h4"/><path d="M17 4l3 3-3 3"/><path d="M4 17h3l9-9h4"/><path d="M17 14l3 3-3 3"/>',
  star: '<path d="M12 4l2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z"/>',
};
const body = computed(() => ICONS[props.name] || ICONS.dot || '<circle cx="12" cy="12" r="3"/>');
</script>

<style scoped>
svg { width: 15px; height: 15px; display: block; }
</style>
