<template>
  <!-- 受控数字框：外面只管传值、收值，正在输入的文字由这里的草稿 text 保管。
       为什么不能直接写 <input :value="numVal(...)" @change="...">：
       中控台每 3 秒被 /status/light 心跳刷一次 state.light，组件跟着重渲染；Vue 的
       patchDOMProp 每次重渲染都会拿 el.value 和绑定的数字比一遍（"0.95" !== 0.95 恒真），
       于是把主播正敲到一半的数字改回配置里的旧值 —— 2026-12 用户报的「这些数字框点一下就
       又回来，是不是定时接口返回出这种问题」就是这个：定时接口没错，重渲染把输入冲掉了。
       把绑定值换成「用户敲的原样文本」，重渲染写回来的就是同一串，不再冲掉任何东西。 -->
  <input
    v-bind="$attrs"
    type="number"
    :step="step === null ? undefined : step"
    :min="min === null ? undefined : min"
    :max="max === null ? undefined : max"
    :disabled="disabled"
    :value="text"
    @input="onInput"
    @change="commit"
    @blur="commit"
    @keydown.enter="commit"
  />
</template>

<script setup>
import { ref, watch } from 'vue';

/* 模板顶层还有注释，Vue 会当成 fragment，class/style 不会自动落到 <input> 上；
   显式关掉继承再把 $attrs 绑给 input（2026-12：.bc-num / .gift-interval-num 的宽度一直没生效）。 */
defineOptions({ inheritAttrs: false });

const props = defineProps({
  /* 当前值（数字）；空串/undefined 表示「配置里还没有这一项」 */
  modelValue: { type: [Number, String], default: '' },
  step: { type: [Number, String], default: null },
  min: { type: [Number, String], default: null },
  max: { type: [Number, String], default: null },
  /* 整数字段（阈值、百分比、优先级）：提交时四舍五入 */
  integer: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
});
const emit = defineEmits(['update:modelValue']);

function toText(v) {
  return v === null || v === undefined || v === '' ? '' : String(v);
}

const text = ref(toText(props.modelValue));

/* 外部值变了才同步草稿；草稿本来就等于外部值（用户刚敲完、父组件回显）就别动它，
   否则「敲 12 → 存成 0.12 → 显示 12」这种往返会把光标和输入内容打断。 */
watch(
  () => props.modelValue,
  (v) => {
    const next = toText(v);
    if (text.value !== '' && Number(text.value) === Number(v)) return;
    text.value = next;
  }
);

function onInput(e) {
  text.value = e.target.value;
}

function bound(v) {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

/* 提交：夹到 [min, max]，整数位取整；非法/清空就还原成外部值（和旧前端「清空不写」一致） */
function commit() {
  const raw = String(text.value ?? '').trim();
  let n = Number(raw);
  if (raw === '' || !Number.isFinite(n)) {
    text.value = toText(props.modelValue);
    return;
  }
  if (props.integer) n = Math.round(n);
  const lo = bound(props.min);
  const hi = bound(props.max);
  if (lo !== null) n = Math.max(lo, n);
  if (hi !== null) n = Math.min(hi, n);
  text.value = String(n);
  if (n !== Number(props.modelValue)) emit('update:modelValue', n);
}
</script>
