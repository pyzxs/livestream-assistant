/* 本地后端接口封装（同源，后端把 gui/dist 直接托管在 18765）。
 *
 * 两件事：
 *  1) api(method, path, body)：自动补 /api 前缀、JSON 编解码、非 2xx 统一抛 Error；
 *  2) 错误对象带 status / code / hint，界面据此给出「该怎么办」的建议。
 *
 * 不要引第三方 HTTP 库：项目约束是只用原生 fetch。
 */

/* 统一错误：message 是给人看的中文；status=0 表示根本没连上本地服务 */
function makeError(message, status, body) {
  const err = new Error(String(message));
  err.status = status;
  if (body && typeof body === 'object') {
    if (body.code) err.code = String(body.code);
    if (body.hint) err.hint = String(body.hint);
  }
  return err;
}

/* 默认超时：请求挂住时按钮会永远停在「处理中…」（后端事件循环被同步任务卡住就是这样）。
 * 90 秒够所有常规接口；确实要跑几分钟的调用自己传 { timeoutMs }，传 0 = 不设超时。 */
export const API_TIMEOUT_MS = 90000;

/* method: GET/POST/PUT/DELETE；path 以 / 开头即可，函数自己补 /api；
 * body 不传 = 无请求体（GET/DELETE 不要传空对象，后端按有没有 body 区分）；
 * opts.timeoutMs：单次覆盖超时（0 = 不限，批量合成 / 大模型生成这类慢接口用）。 */
export async function api(method, path, body, opts) {
  let url = path;
  if (url.charAt(0) === '/' && url.indexOf('/api') !== 0) url = '/api' + url;

  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }

  const timeoutMs = (opts && opts.timeoutMs !== undefined) ? Number(opts.timeoutMs) : API_TIMEOUT_MS;
  const controller = (timeoutMs > 0 && typeof AbortController !== 'undefined') ? new AbortController() : null;
  if (controller) init.signal = controller.signal;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : 0;

  let res;
  try {
    res = await fetch(url, init);
  } catch (err) {
    if (err && err.name === 'AbortError') {
      throw makeError('本地服务 ' + Math.round(timeoutMs / 1000) + ' 秒没有响应：多半是后台有同步任务卡住了，请看运行日志', 0, null);
    }
    throw makeError('无法连接本地服务：' + err.message, 0, null);
  } finally {
    if (timer) clearTimeout(timer);
  }

  let data = null;
  try {
    data = await res.json();
  } catch (err) {
    data = null; /* 204 / 非 JSON 响应都当空 */
  }

  if (!res.ok) {
    const detail = (data && (data.detail || data.error)) || 'HTTP ' + res.status;
    throw makeError(detail, res.status, data);
  }
  return data || {};
}

/* 前端运行时错误回传后端日志（POST /api/ui-log）。
 * 不能反过来调 api()：那里失败会再抛错，这里必须永不抛。
 *
 * 2026-12 用户现场（冷启动日志）：
 *   [前端] unhandledrejection: Failed to fetch
 * 这条「错误」其实是**上报本身**失败了：fetch 返回的是 promise，失败时不会走 try/catch，
 * 只会变成一个没人接的 rejection，再被 main.js 的 unhandledrejection 抓去再上报一次。
 * 冷启动时渲染进程往往比 uvicorn 先起来，第一条上报必然打空 —— 于是日志里凭空多出一条
 * 与真实故障无关的「Failed to fetch」，看着像界面出了网络问题。所以这里必须 .catch 掉。 */
export function reportUiError(message, stack) {
  try {
    fetch('/api/ui-log', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        level: 'error',
        message: String(message || '').slice(0, 1500),
        stack: String(stack || '').slice(0, 3000),
      }),
    }).catch(() => { /* 后端还没起来 / 已退出：丢掉这一条，绝不能再抛 */ });
  } catch (err) {
    /* 上报失败就算了，别把界面搞崩 */
  }
}
