/* 本地 cue 时间线（2026-12 直播窗口运行时改造）：
   服务端只决定「什么时候放什么」（wall_playback：cues + serverNow 时钟锚点），
   窗口自己用校准后的本地时钟在 cue.startAt 精确执行，不再靠 3 秒心跳碰运气。
   这里只做纯逻辑（不碰 DOM），Node 测试可直接 import。 */

export function createCueTimeline(options) {
  var opts = options || {};
  var nowFn = typeof opts.now === 'function' ? opts.now : function () { return Date.now(); };
  var setTimer = typeof opts.setTimeout === 'function'
    ? opts.setTimeout
    : function (fn, ms) { return setTimeout(fn, ms); };
  var clearTimer = typeof opts.clearTimeout === 'function'
    ? opts.clearTimeout
    : function (id) { clearTimeout(id); };
  var onCue = typeof opts.onCue === 'function' ? opts.onCue : function () {};

  /* serverNow - 本地时钟。之后所有 startAt 都拿 now() + offset 比较 */
  var offset = 0;
  var clockSynced = false;
  var lastAnchor = 0;       /* 已接受的最新服务端时钟锚点：旧的 / 乱序到达的 serverNow 忽略 */
  var plan = null;
  var planVersion = '';
  var timers = [];          /* [{ id, cue, handle }] */
  var fired = {};           /* cue.id -> 1（同一计划重复到达 / 时钟重校不重播） */
  var firedOrder = [];

  function localNow() { return Number(nowFn()) || Date.now(); }
  function serverNow() { return localNow() + offset; }

  function markFired(id) {
    if (!id) return;
    if (fired[id]) return;
    fired[id] = 1;
    firedOrder.push(id);
    while (firedOrder.length > 256) {
      var old = firedOrder.shift();
      delete fired[old];
    }
  }

  function clearTimers() {
    timers.forEach(function (t) {
      try { clearTimer(t.handle); } catch (e) {}
    });
    timers = [];
  }

  function cueId(cue) {
    if (cue && cue.id != null && cue.id !== '') return String(cue.id);
    return String((cue && cue.kind) || 'cue') + '-' + String((cue && cue.seq) || '') + '-' + String((cue && cue.startAt) || '');
  }

  function fire(cue, scheduledAt) {
    var id = cueId(cue);
    if (fired[id]) return;
    markFired(id);
    try {
      onCue(cue, { late: Math.round(serverNow() - Number(cue.startAt || 0)), scheduledAt: scheduledAt || 0 });
    } catch (e) {}
  }

  function arm(cue) {
    var id = cueId(cue);
    if (fired[id]) return;
    var startAt = Number(cue.startAt) || 0;
    var delay = startAt ? (startAt - serverNow()) : 0;
    if (delay <= 8) { fire(cue, 0); return; }
    var entry = { id: id, cue: cue, handle: 0 };
    entry.handle = setTimer(function () {
      var idx = timers.indexOf(entry);
      if (idx >= 0) timers.splice(idx, 1);
      if (plan !== null && cueId(cue) && !cueStillInPlan(id)) return; /* 计划已经被换掉 */
      fire(cue, delay);
    }, delay);
    timers.push(entry);
  }

  function cueStillInPlan(id) {
    if (!plan || !Array.isArray(plan.cues)) return false;
    for (var i = 0; i < plan.cues.length; i++) {
      if (cueId(plan.cues[i]) === id) return true;
    }
    return false;
  }

  function applyPlan(next) {
    if (!next || typeof next !== 'object') return false;
    var anchor = Number(next.serverNow);
    if (Number.isFinite(anchor) && anchor > 0 && (!clockSynced || anchor > lastAnchor)) {
      lastAnchor = anchor;
      setClock(anchor);
    }
    plan = next;
    planVersion = String(next.version || '');
    clearTimers();
    var cues = Array.isArray(next.cues) ? next.cues : [];
    for (var i = 0; i < cues.length; i++) {
      var cue = cues[i];
      if (!cue || typeof cue !== 'object') continue;
      arm(cue);
    }
    return true;
  }

  /* 校时钟：offset = serverNow - localNow。校正后重排还没播的 cue（已播过的不会重播）。 */
  function setClock(serverNowMs) {
    var v = Number(serverNowMs);
    if (!Number.isFinite(v)) return false;
    var nextOffset = v - localNow();
    var moved = Math.abs(nextOffset - offset);
    offset = nextOffset;
    clockSynced = true;
    if (moved > 30 && plan && timers.length) {
      var pending = timers.map(function (t) { return t.cue; });
      clearTimers();
      pending.forEach(function (cue) { arm(cue); });
    }
    return true;
  }

  function reset() {
    clearTimers();
    plan = null;
    planVersion = '';
    lastAnchor = 0;
    clockSynced = false;
    fired = {};
    firedOrder = [];
  }

  function dispose() {
    clearTimers();
  }

  return {
    setClock: setClock,
    serverNow: serverNow,
    offset: function () { return offset; },
    synced: function () { return clockSynced; },
    applyPlan: applyPlan,
    version: function () { return planVersion; },
    plan: function () { return plan; },
    pending: function () { return timers.map(function (t) { return t.cue; }); },
    clear: clearTimers,
    reset: reset,
    dispose: dispose,
    debug: function () {
      return {
        offset: offset, synced: clockSynced, version: planVersion,
        pending: timers.length, fired: firedOrder.length,
        serverNow: serverNow()
      };
    }
  };
}
