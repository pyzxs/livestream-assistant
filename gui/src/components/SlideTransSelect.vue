<script setup>
/* 转场效果下拉（2026-12-03 用户：「下拉框要加滚动条，要不显示不全」）。
 *
 * 表格外面那层 .slide-table-wrap 是 overflow:auto，原生 <select> 的弹出层会被它裁掉
 * （截图里「放大淡入」只剩半行）。这里改成自绘菜单：菜单 Teleport 到 body、position:fixed，
 * 按按钮位置往上/往下摆，max-height + overflow-y:auto（选项多时自己出滚动条），
 * 点外面 / Esc / 滚动页面都会收起。
 */
import { computed, nextTick, onBeforeUnmount, ref } from 'vue';

const props = defineProps({
  modelValue: { type: String, default: 'fade' },
  options: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
});
const emit = defineEmits(['update:modelValue']);

const open = ref(false);
const btnEl = ref(null);
const popEl = ref(null);
const popStyle = ref({});

const current = computed(
  () => props.options.find((o) => o.key === props.modelValue) || props.options[0] || { label: '—' },
);

function place() {
  const el = btnEl.value;
  if (!el) return;
  const r = el.getBoundingClientRect();
  const gap = 4;
  const spaceBelow = window.innerHeight - r.bottom - gap - 8;
  const spaceAbove = r.top - gap - 8;
  /* 下面放不下、上面更宽裕就往上翻；高度也按可用空间收，超出时菜单自己出滚动条，
     不会顶出窗口（窗口再矮也不会被裁掉半行） */
  const dir = spaceBelow < 140 && spaceAbove > spaceBelow ? 'above' : 'below';
  const maxH = Math.max(80, Math.min(220, dir === 'above' ? spaceAbove : spaceBelow));
  const style = {
    left: Math.round(r.left) + 'px',
    width: Math.round(r.width) + 'px',
    maxHeight: maxH + 'px',
  };
  if (dir === 'above') {
    style.bottom = Math.round(window.innerHeight - r.top + gap) + 'px';
  } else {
    style.top = Math.round(r.bottom + gap) + 'px';
  }
  popStyle.value = style;
}

function onDocDown(e) {
  if (btnEl.value && btnEl.value.contains(e.target)) return;
  if (popEl.value && popEl.value.contains(e.target)) return;
  /* 滚动条 / 滚动条轨道在部分环境里 target 会是 document：按坐标再兜一道，
     落在菜单矩形里就一律当成「点菜单」 */
  if (popEl.value) {
    const r = popEl.value.getBoundingClientRect();
    if (e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom) return;
  }
  close();
}
/* 拖菜单自己的滚动条也会触发 scroll（capture 会在 window 上收到），不能当成「页面滚了」把菜单关掉 */
function onScroll(e) {
  if (popEl.value && (e.target === popEl.value || (e.target && popEl.value.contains(e.target)))) return;
  close();
}
function onKey(e) {
  if (e.key === 'Escape') close();
}
function close() {
  if (!open.value) return;
  open.value = false;
  document.removeEventListener('mousedown', onDocDown, true);
  document.removeEventListener('keydown', onKey, true);
  window.removeEventListener('scroll', onScroll, true);
  window.removeEventListener('resize', close);
}
async function toggle() {
  if (props.disabled) return;
  if (open.value) {
    close();
    return;
  }
  open.value = true;
  await nextTick();
  place();
  document.addEventListener('mousedown', onDocDown, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('scroll', onScroll, true);
  window.addEventListener('resize', close);
}
function choose(key) {
  emit('update:modelValue', key);
  close();
}
onBeforeUnmount(close);
</script>

<template>
  <div class="sts">
    <button
      ref="btnEl"
      class="sts-btn"
      type="button"
      :class="{ open }"
      :disabled="disabled"
      :aria-expanded="open ? 'true' : 'false'"
      aria-haspopup="listbox"
      @click="toggle"
    >
      <span class="sts-label">{{ current.label }}</span>
      <svg class="sts-chev" viewBox="0 0 12 12" aria-hidden="true">
        <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
    <Teleport to="body">
      <div v-if="open" ref="popEl" class="sts-pop" :style="popStyle" role="listbox">
        <button
          v-for="o in options"
          :key="o.key"
          class="sts-opt"
          type="button"
          role="option"
          :class="{ on: o.key === modelValue }"
          :aria-selected="o.key === modelValue ? 'true' : 'false'"
          @click="choose(o.key)"
        >{{ o.label }}</button>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.sts { position: relative; width: 100%; }
.sts-btn {
  width: 100%;
  height: 26px;
  padding: 0 22px 0 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  position: relative;
  text-align: left;
}
.sts-btn:hover { border-color: var(--border-strong, rgba(255, 255, 255, .16)); }
.sts-btn.open { border-color: var(--accent); }
.sts-btn:disabled { opacity: .5; cursor: not-allowed; }
.sts-label { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sts-chev { position: absolute; right: 7px; top: 50%; width: 12px; height: 12px; transform: translateY(-50%); color: var(--muted); }

/* Teleport 到 body：不受表格 overflow 裁剪；选项多时自己出滚动条 */
.sts-pop {
  position: fixed;
  z-index: 260;
  padding: 4px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  box-shadow: 0 18px 40px -18px rgba(0, 0, 0, .8);
}
.sts-opt {
  display: block;
  width: 100%;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-dim);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
  white-space: nowrap;
}
.sts-opt:hover { background: var(--chip-bg); color: var(--text); }
.sts-opt.on { color: var(--accent); }
</style>
