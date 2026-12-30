import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';

/** 数字人管理右栏预览：/wall iframe 通信、检测后的自动重连与竖屏缩放。 */
export function useDhPreview({ getActiveKey, getStatus, getCurLive, getCur, getEnabledNow, loadStatus }) {
  /* ───────────── 右栏：数字人画面（/wall?preview=1&solo=1&fit=1&raw=1） ─────────────
   * 2026-12 用户：「在数字人管理界面，预览数字人是原始的数字人，没经过任何处理的，直播间数字人
   * 预览的才是经过设置后的，这个要区分」——raw=1 让 wall.js 连抠像都不做（avatarKeyMode → off），
   * 这块就是服务商直出的原画；设置后的合成效看「直播间 › 预览」（标题挂「已应用设置」）。
   * 2026-12 用户：「数字人预览窗口不要根据直播间画面比率变化而变化，这个是固定的，而且和
   * 直播间没关系」→「右侧数字人用竖屏显示」。所以这块不读 video_sync.window_*（直播间「画面
   * 比率」写的是它，直播间改横屏也不影响这里），也不读 digital_human.window_*（那是绿幕上播
   * 窗口的尺寸），默认按竖屏 9:16（720×1280）占位，再用 transform 整体缩到栏里去。
   * 2026-12 用户：「数字人管理中，点击检查后，右侧显示数字人，要占满预览区域」——固定 9:16
   * 会把别的比例的流框成「黑边里一小块人」，所以补了两件事：
   *   · iframe 带 fit=1：/wall 不再叠「视频位置」的位移缩放、也不叠画布数字人素材那层的框，
   *     画面直接按 object-fit: contain 铺满整个 iframe（见 wall.js 的 PREVIEW_FIT）；
   *   · 舞台比例改成实时流的真实分辨率：iframe 里的 /wall 用 dh-natural 消息回报 videoWidth/
   *     videoHeight（wall.js 的 postDhNatural），流是 4:5 舞台就是 4:5，人正好占满、不留黑边。
   * 预览页不上报会话 id、不抢播报声音（见 src/app/video/wall.py 的 PREVIEW 分支）。 */
  const previewBox = ref(null);
  const previewFrame = ref(null);
  const previewKey = ref(0);
  const verified = ref({});      /* 服务商 -> 检测通过（含数字人画面） */
  const streamOk = ref(false);   /* 预览 iframe 已拉到数字人实时画面 */
  /* 这块预览「连不上」的原因（iframe 用 dh-preview-error 回报）：
   * 以前连不上就是一块空白，徽标还亮着「已连上」，只能猜哪儿错了。 */
  const previewErr = ref('');
  const previewScale = ref(0.3);
  /* 预览固定竖屏 9:16：改这两行就等于改「这块预览长什么样」，任何窗口配置都不会动它 */
  const PREVIEW_W = 720;
  const PREVIEW_H = 1280;
  /* 2026-12 用户：「数字人管理中，点击检查后，右侧显示数字人，要占满预览区域」。
   * 舞台比例改成跟实时流的真实分辨率走（iframe 里的 /wall 用 dh-natural 消息回报，见 wall.js
   * 的 postDhNatural）：固定 9:16 会把 4:5 之类的流框出黑边，人只剩中间一小块。
   * 还不知道分辨率时仍按竖屏 9:16 占位。 */
  const previewNat = ref({ w: 0, h: 0 });
  const wallW = computed(() => (previewNat.value.w > 0 ? previewNat.value.w : PREVIEW_W));
  const wallH = computed(() => (previewNat.value.h > 0 ? previewNat.value.h : PREVIEW_H));
  const previewStageStyle = computed(() => ({
    width: Math.round(wallW.value * previewScale.value) + 'px',
    height: Math.round(wallH.value * previewScale.value) + 'px',
  }));
  const previewFrameStyle = computed(() => ({
    width: wallW.value + 'px',
    height: wallH.value + 'px',
    transform: 'scale(' + previewScale.value + ')',
  }));
  function fitPreview() {
    const el = previewBox.value;
    if (!el) return;
    const w = Number(el.clientWidth || 0);
    if (!w) return;
    /* 宽度铺满栏宽；高度取两道的较小值——这块栏自己的可用高度（三栏对齐后它会跟着行高变，
       见 .vc-cols 的 align-items: stretch）和 560px 上限。栏高先按 0 处理（jsdom / 首帧还没布局），
       只留 560 那道，窗口缩窄成单列时预览不会变成一根 1280px 的长条。
       注：画面框挂在 min-height:0 + overflow:hidden 的盒子里，尺寸不会反过来把行高顶大。 */
    const h = Number(el.clientHeight || 0);
    const maxH = h > 0 ? Math.min(h - 8, 560) : 560;
    previewScale.value = Math.min(1, Math.max(0.08, Math.min((w - 4) / wallW.value, maxH / wallH.value)));
  }
  function reloadPreview(force = false) {
    streamOk.value = false;
    previewErr.value = '';
    previewKey.value += 1;
    nextTick(fitPreview);
    /* 手动点「刷新预览」= 用户主动要连一次：数字人没启用也允许（和「检测」一样），
       但仍然只连这一轮，失败后不进入定时重试（wall.js 的自动重连会看 enabled）。 */
    if (force) {
      clearPreviewNudge();
      [0, 400, 1200, 2500].forEach((ms) => {
        previewNudgeTimers.push(setTimeout(startPreviewLive, ms));
      });
    }
  }
  /* 这一家自己的会话：当前启用的那家用播报会话，别家只能靠预览 iframe 自己建的会话。
   * 徽标 / 「等待」文案都从这里读，绝不拿别家的会话冒充。 */
  const curPreviewSession = computed(() => {
    if (!getActiveKey()) return '';
    const row = (getStatus().providers || []).find((p) => p.key === getActiveKey()) || null;
    return String((row && (row.previewSession || row.session)) || '');
  });
  const previewState = computed(() => {
    if (!getCurLive()) return { cls: 'mute', text: '离线渲染' };
    if (streamOk.value || curPreviewSession.value) return { cls: 'ok', text: '数字人已连上' };
    /* 没启用时不再自动连 /offer，徽标也别写「等待画面」让人以为它正在连 */
    if (!getEnabledNow()) return { cls: 'mute', text: '数字人未启用' };
    return { cls: 'mute', text: '等待数字人画面' };
  });
  let previewRO = null;
  function onPreviewMessage(ev) {
    if (ev.origin !== window.location.origin) return;
    const d = ev.data || {};
    if (d.type === 'dh-preview-ready') { streamOk.value = true; previewErr.value = ''; }
    if (d.type === 'dh-preview-error') previewErr.value = String(d.error || '');
    if (d.type === 'dh-natural') {
      const w = Math.round(Number(d.w) || 0);
      const h = Math.round(Number(d.h) || 0);
      if (w > 0 && h > 0 && (w !== previewNat.value.w || h !== previewNat.value.h)) {
        previewNat.value = { w, h };
        nextTick(fitPreview);
      }
    }
  }
  function startPreviewLive() {
    const frame = previewFrame.value;
    if (!frame || !frame.contentWindow) return;
    try { frame.contentWindow.postMessage({ type: 'dh-preview-on' }, window.location.origin); } catch (err) { /* 预览没加载好 */ }
  }
  /* 2026-12 用户：「数字人点击检测时，连接上数字人，右侧预览中就要有数字人」——
   * 以前检测只验证 HTTP 可达，真要出画面得先点「启用服务商」。现在检测一通过就让预览连这一家：
   * 黑着就先重开 iframe（顺便吃到刚改的服务地址 / 形象），再按几个时间点补发 dh-preview-on，
   * 因为 iframe 的 load 时机不定，只在某一刻发一次容易丢。
   * 例外是云端（Vidu）：它走 RTC 不走 WebRTC offer，「检测」只探这一家，不在这里建会话。 */
  let previewNudgeTimers = [];
  function clearPreviewNudge() {
    previewNudgeTimers.forEach((t) => clearTimeout(t));
    previewNudgeTimers = [];
  }
  function showPreviewLive(provider) {
    if (!getCurLive()) return;                                    /* 离线渲染型没有实时流，保留占位说明 */
    if (String(provider || '') !== String(getActiveKey() || '')) return;  /* 预览只连左栏选中这家 */
    /* 云端（Vidu）不走本机 WebRTC：点「检测」只该探这一家，别顺手去 /offer 建会话。
       2026-12-05 用户：点 Vidu 的「检测」，网络面板冒出一串 /offer 400（那是 LiveTalking 的
       建会话接口）。云端画面由它自己经 RTC 推过来，没有云端会话时本来也没画面——交给 iframe
       自己的 syncDigital：有 rtc 凭证才入会，别在「检测」这一步硬连。 */
    if (getCur() && getCur().kind === 'cloud') return;
    if (!streamOk.value) reloadPreview();                          /* 已经在出人就别闪一下 */
    clearPreviewNudge();
    [0, 400, 1200, 2500].forEach((ms) => {
      previewNudgeTimers.push(setTimeout(startPreviewLive, ms));
    });
  }
  onMounted(() => {
    nextTick(fitPreview);
    if (typeof ResizeObserver !== 'undefined' && previewBox.value) {
      /* 同 DigitalHumanView：回调放到下一帧，避免 RO 循环告警 */
      previewRO = new ResizeObserver(() => requestAnimationFrame(fitPreview));
      previewRO.observe(previewBox.value);
    }
    window.addEventListener('resize', fitPreview);
    window.addEventListener('message', onPreviewMessage);
  });
  onUnmounted(() => {
    if (previewRO) previewRO.disconnect();
    previewRO = null;
    window.removeEventListener('resize', fitPreview);
    window.removeEventListener('message', onPreviewMessage);
    clearPreviewNudge();
  });
  watch([wallW, wallH], () => nextTick(fitPreview));

  return { previewBox, previewFrame, previewKey, verified, streamOk, previewErr, previewScale, previewNat, wallW, wallH, previewStageStyle, previewFrameStyle, fitPreview, reloadPreview, curPreviewSession, previewState, onPreviewMessage, startPreviewLive, clearPreviewNudge, showPreviewLive };
}

