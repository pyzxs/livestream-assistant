<script setup>
/* 视频动作的「显示方式 / 转场方式」两行（2026-12-26 用户）：
 * 关键词（动作 / 连续动作）和礼物（动作 / 连续动作 / 后续动作）当类型是视频时共用。
 * 显示方式空串 = 跟随全局 video_sync.video_frame；转场 key 与素材入场转场 / 绿幕窗口同一张表。 */
import { VIDEO_FRAME_OPTIONS, VIDEO_TRANS_OPTIONS } from '../lib/videoLook.js';

defineProps({
  frame: { type: String, default: '' },
  trans: { type: String, default: 'none' },
});
const emit = defineEmits(['update:frame', 'update:trans']);
</script>

<template>
  <div class="insp-row">
    <span class="k">显示方式</span>
    <select
      :value="frame"
      title="这段视频在直播窗口里怎么摆：跟随全局设置 / 铺满窗口（裁切）/ 完整显示（留边）/ 数字人框内"
      @change="emit('update:frame', $event.target.value)"
    >
      <option v-for="o in VIDEO_FRAME_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
    </select>
  </div>
  <div class="insp-row">
    <span class="k">转场方式</span>
    <select
      :value="trans"
      title="从直播窗口当前画面切到这段视频时的入场转场；无 = 直接切"
      @change="emit('update:trans', $event.target.value)"
    >
      <option v-for="t in VIDEO_TRANS_OPTIONS" :key="t.key" :value="t.key">{{ t.label }}</option>
    </select>
  </div>
</template>
