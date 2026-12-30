/* 纯函数小工具：配置路径读写、数字兜底、时间与体积格式化、页内跳转。
 * 这里不许 import 任何模块（连 store 都不行），否则 store/http 会互相引用。 */

/* 页内跳转事件名：任意页签调 goto('tts')，App.vue 的 onGoto 统一切页签 */
export const GOTO_EVENT = 'livestream:goto';

/* 配置对象按 'ai.api_key' 这种点路径读；中间缺层级返回 undefined（调用方自己兜底） */
export function getPath(obj, path) {
  const parts = String(path || '').split('.');
  let cur = obj;
  for (const key of parts) {
    if (cur === null || cur === undefined || typeof cur !== 'object') return undefined;
    cur = cur[key];
  }
  return cur;
}

/* 点路径写：中间层不存在就补成对象。v-model 直接绑 state.cfg.xxx 的场景用不到它，
 * 只在「按字段配置表渲染」的组件里用（值可能是数字/布尔，不能塞字符串）。 */
export function setPath(obj, path, value) {
  const parts = String(path || '').split('.');
  let cur = obj;
  for (let i = 0; i < parts.length - 1; i += 1) {
    const key = parts[i];
    if (cur[key] === null || cur[key] === undefined || typeof cur[key] !== 'object') cur[key] = {};
    cur = cur[key];
  }
  cur[parts[parts.length - 1]] = value;
}

/* 字节数 → 人看的体积；后端返回的 size 是字节 */
export function fmtSize(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
  if (n >= 1048576) return (n / 1048576).toFixed(2) + ' MB';
  if (n >= 1024) return (n / 1024).toFixed(1) + ' KB';
  return n + ' B';
}

/* 两位补零：时间显示统一 08:05:09，不要 8:5:9 */
export function pad2(n) {
  return (n < 10 ? '0' : '') + n;
}

/* epoch 秒 → 时分秒；不传参数取当前时间 */
export function clockOf(sec) {
  const d = sec ? new Date(sec * 1000) : new Date();
  return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
}

/* 输入框回传的字符串 → 整数，非法（含空串）落回默认值 */
export function clampInt(value, fallback) {
  const n = parseInt(value, 10);
  return Number.isNaN(n) ? fallback : n;
}

/* 同上，浮点版（音量/倍速这类 0.5 步进的字段） */
export function clampNum(value, fallback) {
  const n = parseFloat(value);
  return Number.isNaN(n) ? fallback : n;
}

/* 页内跳转：发 window 事件而不是改 store.tab，避免 lib 之间互相 import */
export function goto(tab) {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new CustomEvent(GOTO_EVENT, { detail: String(tab || '') }));
}
