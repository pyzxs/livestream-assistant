/* 槽位双缓冲 + WAAPI 转场（2026-12 直播窗口运行时改造）。
   以前内容一换就整块重建 / 直接换 src，新素材还没解码就把旧的撤掉，输出上就是黑帧、闪烁。
   现在每个槽位（图层 id）里保留旧画面，等新画面准备好再叠上来做 WAAPI 转场，结束后才收旧的。
   纯辅助函数，不依赖 wall.js 的闭包，Node 测试可直接 import。 */

/* 入场转场 keyframes（与 wall.css 的 scn-tr-* 同形；只动 transform，透明度交给双缓冲交叉淡入，
   否则会把图层自己的 opacity（0~1）在动画期间覆盖掉） */
var ENTER_KEYFRAMES = {
  fade: null,
  zoomin: [{ transform: 'scale(.86)' }, { transform: 'none' }],
  zoomout: [{ transform: 'scale(1.14)' }, { transform: 'none' }],
  left: [{ transform: 'translate3d(-24%, 0, 0)' }, { transform: 'none' }],
  right: [{ transform: 'translate3d(24%, 0, 0)' }, { transform: 'none' }],
  up: [{ transform: 'translate3d(0, -24%, 0)' }, { transform: 'none' }],
  down: [{ transform: 'translate3d(0, 24%, 0)' }, { transform: 'none' }],
  corner: [{ transform: 'translate3d(-26%, 26%, 0)' }, { transform: 'none' }],
  spin: [{ transform: 'rotate(-12deg) scale(.9)' }, { transform: 'none' }],
  spinin: [{ transform: 'rotate(75deg) scale(.6)' }, { transform: 'none' }],
  flipx: [{ transform: 'perspective(760px) rotateY(-78deg)' }, { transform: 'none' }],
  flipy: [{ transform: 'perspective(760px) rotateX(72deg)' }, { transform: 'none' }],
  bounce: [{ transform: 'scale(.4)' }, { transform: 'scale(1.12)', offset: 0.6 }, { transform: 'none' }],
  drop: [{ transform: 'translate3d(0, -120%, 0)' }, { transform: 'none' }],
  swing: [{ transform: 'rotate(-14deg)' }, { transform: 'rotate(8deg)', offset: 0.4 }, { transform: 'rotate(-4deg)', offset: 0.7 }, { transform: 'none' }],
  blur: [{ transform: 'scale(1.06)' }, { transform: 'none' }],
  gray: [{ transform: 'scale(1.02)' }, { transform: 'none' }],
  flash: [{ transform: 'scale(.96)' }, { transform: 'none' }]
};

export function reducedMotion() {
  try {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  } catch (e) {
    return false;
  }
}

/* 只保留「内容」相关的字段做槽位重建判定：位置 / 大小 / 层级 / 透明度 / 旋转 / 镜像 / 蒙版 /
   滤镜 / 入场转场都能原地改，不该为了它们重建 <video> / <img>（重建 = 从头解码 + 黑帧）。 */
var PRESENTATION_KEYS = {
  id: 1, x: 1, y: 1, w: 1, h: 1, z: 1, opacity: 1, rotation: 1, flipX: 1, flipY: 1,
  maskKey: 1, maskSize: 1, maskX: 1, maskY: 1, maskFeather: 1,
  filterKey: 1, filterStrength: 1, qBright: 1, qContrast: 1, qSaturate: 1, qWarm: 1,
  transKey: 1, hidden: 1
};

export function mediaKey(layer) {
  if (!layer || typeof layer !== 'object') return '';
  var copy = {};
  for (var k in layer) {
    if (!Object.prototype.hasOwnProperty.call(layer, k)) continue;
    if (PRESENTATION_KEYS[k]) continue;
    copy[k] = layer[k];
  }
  try { return JSON.stringify(copy); } catch (e) { return ''; }
}

function safeAnimate(el, frames, options) {
  if (!el || typeof el.animate !== 'function') return null;
  try {
    return el.animate(frames, options);
  } catch (e) {
    return null;
  }
}

function onAnimationEnd(anim, fallbackMs, done) {
  var fired = false;
  function finish() {
    if (fired) return;
    fired = true;
    try { done(); } catch (e) {}
  }
  if (anim && anim.finished && anim.finished.then) {
    anim.finished.then(finish, finish);
    /* 有些环境 finished 不 resolve：兜底 */
    setTimeout(finish, Math.max(0, fallbackMs) + 120);
  } else {
    setTimeout(finish, Math.max(0, fallbackMs));
  }
}

/* 新内容叠进已有槽位（双缓冲）：旧内容保持不动，新内容淡入 + 入场位移，结束后才摘旧内容。
   boxEl = .scn 外层盒子；oldEl = 旧画面（可为 null）；newEl = 新画面；transition = fx-model 的转场 key。
   返回 Promise（动画收尾 / 旧内容已移除）。 */
export function swapSlotMedia(boxEl, oldEl, newEl, transition, options) {
  var opts = options || {};
  var duration = Math.max(0, Number(opts.duration) || 550);
  var easing = opts.easing || 'cubic-bezier(.2, .8, .3, 1)';
  var reduce = opts.reduced == null ? reducedMotion() : !!opts.reduced;
  var tr = String(transition || 'none');
  newEl.style.display = '';
  if (!boxEl || !newEl) {
    if (oldEl && oldEl.parentNode) oldEl.parentNode.removeChild(oldEl);
    return Promise.resolve();
  }
  if (!oldEl || oldEl === newEl || reduce || tr === 'none') {
    if (oldEl && oldEl !== newEl && oldEl.parentNode) oldEl.parentNode.removeChild(oldEl);
    return Promise.resolve();
  }
  if (newEl.parentNode !== boxEl) boxEl.appendChild(newEl);
  var frames = ENTER_KEYFRAMES[tr];
  var anims = [];
  var aNew = safeAnimate(newEl, [{ opacity: 0 }, { opacity: 1 }], { duration: duration, easing: 'ease', fill: 'backwards' });
  if (aNew) anims.push(aNew);
  var aOld = safeAnimate(oldEl, [{ opacity: 1 }, { opacity: 0 }], { duration: duration, easing: 'ease', fill: 'forwards' });
  if (aOld) anims.push(aOld);
  if (frames) {
    var aBox = safeAnimate(boxEl, frames, { duration: duration, easing: easing, fill: 'backwards' });
    if (aBox) anims.push(aBox);
  }
  if (!anims.length) {
    if (oldEl.parentNode) oldEl.parentNode.removeChild(oldEl);
    return Promise.resolve();
  }
  return new Promise(function (resolve) {
    var left = anims.length;
    var done = function () {
      left -= 1;
      if (left > 0) return;
      if (oldEl && oldEl.parentNode) oldEl.parentNode.removeChild(oldEl);
      resolve();
    };
    anims.forEach(function (a) { onAnimationEnd(a, duration, done); });
    /* 兜底：无论动画回调怎样都收掉旧的，别让两路画面一直叠着 */
    setTimeout(function () {
      if (oldEl && oldEl.parentNode) oldEl.parentNode.removeChild(oldEl);
      resolve();
    }, duration + 200);
  });
}

/* 新槽位（首次出现 / 换场）的入场：优先 WAAPI（和旧 css class 视觉一致），
   返回 null 时调用方退回 class 动画。 */
export function animateSlotIn(boxEl, transition, options) {
  var opts = options || {};
  var tr = String(transition || 'none');
  if (!boxEl || tr === 'none' || reducedMotion()) return null;
  var frames = ENTER_KEYFRAMES[tr];
  if (!frames) return null;
  if (opts.reduced != null && opts.reduced) return null;
  return safeAnimate(boxEl, frames, {
    duration: Math.max(0, Number(opts.duration) || 550),
    easing: opts.easing || 'cubic-bezier(.2, .8, .3, 1)'
  });
}
