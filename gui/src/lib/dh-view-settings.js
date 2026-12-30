/* 直播间顶部条设置：画面比率（写绿幕窗口真配置）、视频素材摆法、显示比例（缩放）。
 * 从 DigitalHumanView.vue 抽出的组合式，绑定名与模板保持一致。 */
import { computed, ref } from 'vue';
import { RATIOS } from './canvas.js';
import { wallSize } from './videoWall.js';

export function useDhViewSettings({ editBlocked, state, getPath, setPath, touch, flushSave, applyWallSize, toast, onSceneRatio }) {
  /* ───────── 画面比率：写的是绿幕窗口的真配置（画布按它画宽高比）───────── */
  const FRAME_PRESETS = [
    { value: '720x1280', w: 720, h: 1280, label: '9:16 竖屏 720×1280' },
    { value: '1080x1920', w: 1080, h: 1920, label: '9:16 竖屏高清 1080×1920' },
    { value: '1280x720', w: 1280, h: 720, label: '16:9 横屏 1280×720' },
    { value: '1920x1080', w: 1920, h: 1080, label: '16:9 横屏高清 1920×1080' },
    { value: '1080x1080', w: 1080, h: 1080, label: '1:1 方形 1080×1080' },
    { value: '1024x768', w: 1024, h: 768, label: '4:3 横版 1024×768' },
  ];
  /* 数字人开着时窗口尺寸存在 digital_human.window_*（videoWall.wallSize 也优先读它） */
  function sizePath(isWidth) {
    const dhOn = !!getPath(state.cfg, 'digital_human.enabled');
    return (dhOn ? 'digital_human.' : 'video_sync.') + (isWidth ? 'window_width' : 'window_height');
  }
  const frame = computed(() => wallSize());
  const frameValue = computed(() => {
    const w = Number(frame.value.width) || 0;
    const h = Number(frame.value.height) || 0;
    const hit = FRAME_PRESETS.find((x) => x.w === w && x.h === h);
    return hit ? hit.value : '';
  });
  /* 场景里记的比例跟着窗口尺寸走（只是给画布算宽高比 / 存进配置，不再单独让用户选） */
  function ratioKeyFor(w, h) {
    const hit = RATIOS.find((r) => Math.abs(r.w / r.h - w / h) < 0.02);
    return hit ? hit.key : '16:9';
  }
  async function onFrame(value) {
    /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
    if (editBlocked()) return;
    const hit = FRAME_PRESETS.find((x) => x.value === value);
    if (!hit) return;
    setPath(state.cfg, sizePath(true), hit.w);
    setPath(state.cfg, sizePath(false), hit.h);
    // 场景比例由调用方通过回调更新
    if (typeof onSceneRatio === 'function') onSceneRatio(ratioKeyFor(hit.w, hit.h));
    touch();
    await flushSave();
    try {
      if (!(await applyWallSize())) toast('已记下 ' + hit.w + '×' + hit.h + '：下次打开画面窗口就用这个尺寸', 'ok');
    } catch (err) {
      toast('画面尺寸没改成功：' + (err && err.message ? err.message : err), 'err');
    }
  }

  /* ───────── 视频素材怎么摆（关键词 / 礼物视频）─────────
   * 2026-12-05 用户：「关键词和礼品播放视频时候直播窗口自动变了宽高」——素材视频的原始比例
   * （1080×2232 这类）和 9:16 窗口对不上时，铺满 + cover 会裁掉两边/上下，看起来像窗口被改了尺寸。
   * 这里给三档：铺满窗口（裁切，2026-12-04 的默认）/ 完整显示（留边、一点不裁）/ 数字人框内（老行为）。
   * 写的是 video_sync.video_frame，绿幕窗口的 wall_state.videoFrame 跟着它画。 */
  const VIDEO_FRAMES = [
    { value: 'full', label: '铺满窗口（裁切）' },
    { value: 'contain', label: '完整显示（留边）' },
    { value: 'avatar', label: '数字人框内' },
  ];
  const videoFrameValue = computed(() => {
    const v = String(getPath(state.cfg, 'video_sync.video_frame') || 'full').trim().toLowerCase();
    return v === 'contain' || v === 'avatar' ? v : 'full';
  });
  async function onVideoFrame(value) {
    /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
    if (editBlocked()) return;
    const v = String(value || '').trim().toLowerCase();
    setPath(state.cfg, 'video_sync.video_frame', v === 'contain' || v === 'avatar' ? v : 'full');
    touch();
    await flushSave();
  }

  /* ───────── 显示比例（缩放）─────────
   * 2026-12 用户先要「显示比例后面加一个滑块」，随后又说「去掉下拉框，仅用后面的滑块控制」——
   * 所以现在只有滑块（20% ~ 200%，每格 5%）：**拖到最左端 = 自适应**（缩到整块能看全），
   * 往右拖按百分比放大。读数只留一个小字，不再是「下拉 + 数字」两份。
   * 早先存的 'fit' / '0.5' 这类值仍读得回来，见 readZoom()。 */
  const ZOOM_MIN = 20;
  const ZOOM_MAX = 200;
  const ZOOM_STEP = 5;
  const ZOOM_KEY = 'livestream.canvasZoom';
  /* 百分比 → 落在 20~200、按 5% 对齐的百分比整数（外部传进来的脏值也走这里） */
  function zoomPctOf(n) {
    const pct = Number(n) * 100;
    if (!Number.isFinite(pct)) return 100;
    const snapped = Math.round(pct / ZOOM_STEP) * ZOOM_STEP;
    return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, snapped));
  }
  function readZoom() {
    try {
      const raw = String(localStorage.getItem(ZOOM_KEY) || '');
      if (raw === 'fit') return 'fit';
      const n = Number(raw);
      if (!Number.isFinite(n) || n <= 0) return 'fit';
      return String(zoomPctOf(n) / 100);
    } catch (e) {
      return 'fit';
    }
  }
  const zoom = ref(readZoom());
  /* 滑块位置：「自适应」停在最左端（= ZOOM_MIN），百分比档就是它自己 */
  const zoomPct = computed(() => (zoom.value === 'fit' ? ZOOM_MIN : zoomPctOf(zoom.value)));
  const zoomReadout = computed(() => (zoom.value === 'fit' ? '自适应' : zoomPct.value + '%'));

  function onZoom(value) {
    const raw = String(value == null ? 'fit' : value);
    let v = 'fit';
    const n = Number(raw);
    if (raw !== 'fit' && Number.isFinite(n) && n > 0) v = String(zoomPctOf(n) / 100);
    zoom.value = v;
    try { localStorage.setItem(ZOOM_KEY, v); } catch (e) { /* 读不到 storage 就只在本页生效 */ }
  }
  function onZoomSlide(ev) {
    const v = ev && ev.target ? Number(ev.target.value) : NaN;
    if (!Number.isFinite(v)) return;
    /* 拖到最左端 = 自适应：只有一个滑块时，得留一条回到「整块能看全」的路 */
    onZoom(v <= ZOOM_MIN ? 'fit' : v / 100);
  }

  return {
    FRAME_PRESETS, sizePath, frame, frameValue, ratioKeyFor, onFrame,
    VIDEO_FRAMES, videoFrameValue, onVideoFrame,
    ZOOM_MIN, ZOOM_MAX, ZOOM_STEP, ZOOM_KEY, zoomPctOf, readZoom, zoom, zoomPct, zoomReadout, onZoom, onZoomSlide,
  };
}
