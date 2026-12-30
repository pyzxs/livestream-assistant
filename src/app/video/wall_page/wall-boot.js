/* 绿幕页的「脚本自己挂了也要留证据」探针（2026-12-12 用户：「原来数字人还能连接上，
 * 现在连不上了」）。这一段是**普通脚本**，先于 wall.js（ES module）执行，不依赖任何模块：
 *
 *   · 监听 window 的 error / unhandledrejection，把消息 + 堆栈报到 /api/ui-log
 *     （后端写进客户端日志，前缀 [绿幕窗口·脚本]）；
 *   · 12 秒后回头看 wall.js 有没有把 window.__wallBooted 立起来：没立起来就是
 *     「模块根本没执行」（链接失败 / 初始化抛错），单独报一条。
 *
 * 为什么要有它：preview iframe 黑着、右栏没提示、后台日志一个字都没有的时候，唯一的
 * 可能就是 wall.js 压根没跑起来 —— 而 module 的报错不会有人替它说话。页面里的 #dh-tip
 * 在右栏那块小窗里几乎看不见，试一句只会报另一句更笼统的「数字人窗口还没连上」。
 * 只在真出错时发请求，正常加载一次都不打。 */
(function () {
  var sent = 0;
  function report(message, stack) {
    if (sent >= 6) return;
    sent += 1;
    try {
      fetch('/api/ui-log', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          level: 'error',
          message: '[绿幕窗口·脚本] ' + String(message || '').slice(0, 600),
          stack: String(stack || '').slice(0, 2000)
        })
      }).catch(function () {});
    } catch (e) {}
  }
  window.addEventListener('error', function (ev) {
    /* 资源加载失败（img / script 404）也会走到这里：ev.message 为空，用 target 的 src 顶上 */
    var target = ev && ev.target;
    if (target && target !== window && target.src && !ev.message) {
      report('资源加载失败：' + target.src);
      return;
    }
    report((ev && ev.message) || 'window.onerror', ev && ev.error && ev.error.stack);
  }, true);
  window.addEventListener('unhandledrejection', function (ev) {
    var r = ev && ev.reason;
    report('未处理的 Promise 异常：' + ((r && (r.message || r)) || 'unknown'), r && r.stack);
  });
  setTimeout(function () {
    if (!window.__wallBooted) report('wall.js 12 秒内没有跑起来（模块加载失败？看同一时刻的脚本错误）');
  }, 12000);
})();
