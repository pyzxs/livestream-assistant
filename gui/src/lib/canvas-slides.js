/* 画布幻灯片轮播逻辑：每张停留心跳、当前页、上一页底图、转场动画与自动轮播开关。
 * 从 MtCanvasStage.vue 抽出的组合式，绑定名与模板保持一致。 */
import { nextTick, reactive, watch } from 'vue';
import { slideItemsOf, slideList, slideTransOf, slideUrlAt } from './canvas.js';

export function useCanvasSlides({ layers, playing, emit }) {
  /* 每张停留多久靠一个 250ms 的心跳累计，不给每个图层开定时器：图层增删 / 换参数都得重建，
     心跳法只有一个 interval，被删掉的图层下一拍自然从表里清掉（onBeforeUnmount 再兜一次）。
     轮播的是「当前这张」：index 一变，模板里 img 的 :key 跟着变，浏览器重挂元素，转场动画因此重播一次。 */
  const slideIdx = reactive({});      /* layerId → 当前第几张 */
  /* layerId → 上一张的地址：换页时垫在新图下面一起显示。
     只挂一层 <img> 做不到淡入淡出——元素一挂新的，旧图当场就没了，
     看起来是「背景闪一下」而不是两张图叠化（2026-12 用户：「直播窗口上没有动画效果」）。 */
  const slidePrev = reactive({});
  const slideElapsed = new Map();     /* layerId → 这一张已经停了多久（毫秒） */
  let slideTimer = 0;
  let justDragged = false;            /* 刚拖完的那一下 click 不算「点画面换一张」 */

  function slideTotal(l) {
    return slideList(l).length;
  }

  function slideIndexOf(l) {
    const n = slideTotal(l);
    if (!n) return 0;
    const raw = Math.round(Number(slideIdx[l.id]) || 0);
    return Math.max(0, Math.min(n - 1, raw));
  }

  function slideSrc(l) {
    return slideUrlAt(l, slideIndexOf(l));
  }

  /* 当前这张的逐张参数（标题 / 轮播秒数 / 转场 / 速度） */
  function slideItemAt(l) {
    const items = slideItemsOf(l);
    return items[slideIndexOf(l)] || null;
  }

  /* 转场：类名来自 lib/canvas.js 的 SLIDE_TRANS，时长按这一张自己的「转场速度(毫秒)」 */
  function slideAnimClass(l) {
    const t = slideTransOf(l, slideIndexOf(l));
    return t && t.cls ? t.cls : '';
  }

  function slideAnimStyle(l) {
    const t = slideTransOf(l, slideIndexOf(l));
    if (!t || !t.cls) return null;
    const item = slideItemAt(l);
    const speed = item ? item.speed : l.slideSpeed;
    return { animationDuration: Math.max(80, Math.round(Number(speed) || 500)) + 'ms' };
  }

  function slideStep(l) {
    const n = slideTotal(l);
    if (n < 2) return;
    const i = slideIndexOf(l);
    /* 非循环播放：到末尾就停住，不回到第一张（告诉页面把行上的 ▶ 变回播放态） */
    if (i >= n - 1 && l.slideLoop === false) { emit('media-ended', l.id); return; }
    slidePrev[l.id] = slideUrlAt(l, i);       /* 旧图垫底，新图在它上面淡入 */
    slideIdx[l.id] = i >= n - 1 ? 0 : i + 1;
  }

  function slideGapMs(l) {
    const item = slideItemAt(l);
    const interval = item ? item.interval : l.slideInterval;
    return Math.max(1, Math.round(Number(interval) || 5)) * 1000;
  }

  /* 画布上正在「播放」的幻灯片（2026-12 用户：幻灯片也像视频一样有播放图标，点了才轮播）。
     停止时停在当前这张；手动模式在这个预览里也按行上的 ▶ 顺播，绿幕窗口仍按 slideMode 走。 */
  function slideAutoLayers() {
    return layers().filter((l) => l.type === 'slideshow' && !l.hidden && !!playing[l.id] && slideTotal(l) > 1);
  }

  function tickSlides() {
    const list = slideAutoLayers();
    const seen = new Set();
    list.forEach((l) => {
      seen.add(l.id);
      const gap = slideGapMs(l);
      const t = (slideElapsed.get(l.id) || 0) + 250;
      if (t >= gap) {
        slideElapsed.set(l.id, 0);
        slideStep(l);
      } else {
        slideElapsed.set(l.id, t);
      }
    });
    Array.from(slideElapsed.keys()).forEach((id) => {
      if (!seen.has(id)) slideElapsed.delete(id);
    });
    if (!list.length) stopSlideTimer();
  }

  function startSlideTimer() {
    if (slideTimer) return;
    slideTimer = setInterval(tickSlides, 250);
  }

  function stopSlideTimer() {
    if (!slideTimer) return;
    clearInterval(slideTimer);
    slideTimer = 0;
  }

  function syncSlideTimer() {
    deleteStaleSlideIdx();
    if (slideAutoLayers().length) startSlideTimer();
    else stopSlideTimer();
  }

  function deleteStaleSlideIdx() {
    const alive = new Set(layers().map((l) => l.id));
    Object.keys(slideIdx).forEach((id) => {
      if (!alive.has(id)) delete slideIdx[id];
    });
    Object.keys(slidePrev).forEach((id) => {
      if (!alive.has(id)) delete slidePrev[id];
    });
  }

  function markJustDragged() {
    justDragged = true;
    setTimeout(() => { justDragged = false; }, 0);
  }

  function isJustDragged() {
    return justDragged;
  }

  /* 图层增删 / 换成手动 / 换了图 / 改了间隔：重算一次要不要跑心跳 */
  watch(
    () => layers()
      .map((l) => [
        l.id, l.type, l.slideMode, slideTotal(l), l.slideLoop,
        slideItemsOf(l).map((it) => it.interval + ':' + it.trans + ':' + it.speed).join(','),
      ].join(':'))
      .join('|'),
    () => nextTick(syncSlideTimer),
    { immediate: true }
  );

  /* 行上的 ▶/■：开始播时从第一张重放，停的时候停在当前这张。
     用「正在播放的 id 串」当 watch 源：直接 watch 这个 reactive 对象时，
     深改后新旧值是同一个代理，判不出「刚点开的是哪一条」。 */
  watch(
    () => Object.keys(playing).filter((id) => playing[id]).join(','),
    (sig, oldSig) => {
      const now = new Set(String(sig || '').split(',').filter(Boolean));
      const before = new Set(String(oldSig || '').split(',').filter(Boolean));
      layers().forEach((l) => {
        if (!l || l.type !== 'slideshow') return;
        if (now.has(l.id) && !before.has(l.id)) {
          slideIdx[l.id] = 0;
          delete slidePrev[l.id];
          slideElapsed.delete(l.id);
        }
      });
      syncSlideTimer();
    }
  );

  return {
    slideIdx, slidePrev, slideTotal, slideIndexOf, slideSrc, slideItemAt,
    slideAnimClass, slideAnimStyle, slideStep, slideGapMs, slideAutoLayers,
    tickSlides, startSlideTimer, stopSlideTimer, syncSlideTimer, deleteStaleSlideIdx,
    markJustDragged, isJustDragged,
  };
}
