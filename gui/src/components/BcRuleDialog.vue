<script setup>
/* 关键词 / 礼物设置弹窗的共用外壳（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）。
 *
 * 和 MtCameraDialog / MtVideoDialog 同一张壳：880×620、左分节、右表单 + 预览、底栏恢复默认 / 取消 / 保存。
 * 这里只负责外壳和按钮，字段内容、校验与落盘都由调用方负责；弹窗挂到 body 下，避免被页面容器裁掉。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '' },
  sections: { type: Array, default: () => [] },
  section: { type: String, default: '' },
  helpText: { type: String, default: '' },
  saving: { type: Boolean, default: false },
});
const emit = defineEmits(['close', 'update:section', 'reset', 'save']);

const showHelp = ref(false);
const currentLabel = computed(() => {
  const hit = props.sections.find((s) => s.key === props.section) || props.sections[0];
  return (hit && hit.label) || '';
});

function onKey(e) {
  if (e.key !== 'Escape' || !props.open || props.saving) return;
  e.preventDefault();
  emit('close');
}
onMounted(() => window.addEventListener('keydown', onKey));
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));
watch(() => props.open, (isOpen) => { if (isOpen) showHelp.value = false; });
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="mt-mask">
      <div class="mt-dlg mt-cam-dlg bc-rule-dlg" role="dialog" :aria-label="title">
        <div class="mt-dlg-head">
          <div class="t">{{ title }}</div>
          <span class="grow"></span>
          <button v-if="helpText" class="cam-hbtn" type="button" :class="{ on: showHelp }" title="这个弹窗里哪些是真生效的" @click="showHelp = !showHelp">?</button>
          <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="emit('close')">×</button>
        </div>

        <div class="mt-dlg-body cam-body">
          <nav class="cam-nav">
            <button
              v-for="s in sections"
              :key="s.key"
              type="button"
              class="cam-nav-item"
              :class="{ on: section === s.key }"
              @click="emit('update:section', s.key)"
            >
              <span class="lb">{{ s.label }}</span>
            </button>
          </nav>

          <section class="cam-main">
            <header class="cam-sec-head">
              <span class="t">{{ currentLabel }}</span>
            </header>
            <div class="cam-cols">
              <div class="cam-form">
                <slot></slot>
                <p v-if="showHelp && helpText" class="insp-note cam-help">{{ helpText }}</p>
              </div>
              <aside class="cam-side">
                <slot name="side"></slot>
              </aside>
            </div>
          </section>
        </div>

        <div class="mt-dlg-foot">
          <button class="btn" type="button" :disabled="saving" @click="emit('reset')">恢复默认</button>
          <span class="grow"></span>
          <button class="btn" type="button" :disabled="saving" @click="emit('close')">取消</button>
          <button class="btn primary" type="button" :disabled="saving" @click="emit('save')">{{ saving ? '保存中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
