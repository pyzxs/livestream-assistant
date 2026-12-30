import { createApp } from 'vue';
import App from './App.vue';
import './styles.css';
import './canvas.css';
import { reportUiError } from './lib/http';
import { closeWs, state } from './lib/store';
import { installDialogDrag } from './lib/dialogDrag';

/* 浏览器自己会重试的良性噪音：ResizeObserver 回调里改了尺寸就会报这一句，
 * 界面上完全看不出来，不该当成错误回传后端日志（2026-11-29 用户被这条刷屏）。 */
const BENIGN_ERRORS = [/ResizeObserver loop/i];

/* 冷启动期的「连不上」也属于良性噪音（2026-12 用户日志里的
 * "unhandledrejection: Failed to fetch" 就是它）：
 *  1) 渲染进程通常比本地服务（uvicorn）先起来，头几次请求必然打空；
 *  2) 这种情况界面已经说清楚了 —— 启动等待卡片「正在连接本地服务…」+ 顶栏健康点，
 *     bootApp 还会重试 12 次；
 *  3) 上报通道本身也在冷启动期，报上去的多半也打空（see lib/http.js reportUiError）。
 * 判定标准用「还没拿到配置」（state.booted）：进主界面之后再连不上就是真问题了，照旧上报。 */
const COLD_START_NET = /Failed to fetch|Load failed|NetworkError when attempting to fetch|The network connection was lost|The operation was aborted/i;

window.addEventListener('error', (e) => {
  if (BENIGN_ERRORS.some((re) => re.test(String((e && e.message) || '')))) return;
  reportUiError(
    e.message,
    (e.filename || '') + ':' + e.lineno + ':' + e.colno + '\n' + (e.error && e.error.stack ? e.error.stack : '')
  );
});
window.addEventListener('unhandledrejection', (e) => {
  const r = e.reason || {};
  if (!state.booted && COLD_START_NET.test(String(r.message || r))) return;
  reportUiError('unhandledrejection: ' + (r.message || r), r.stack || '');
});

/* 所有弹窗都能拖（统一在 document 上挂一次，见 lib/dialogDrag.js） */
installDialogDrag();

const app = createApp(App);
app.mount('#app');
window.addEventListener('beforeunload', closeWs);
