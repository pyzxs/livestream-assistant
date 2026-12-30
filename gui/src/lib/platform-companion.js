import { computed, ref, watch } from 'vue';

/** 直播伴侣（抖音线路3/4）：探测、选择 exe、解锁调试端口与带端口启动。 */
export function usePlatformCompanion({ platform, listenMode, state, getPath, setPath, api, toast }) {
  /* ── 直播伴侣（线路3 / 线路4）──
   * 伴侣没有任何可改的「通信方式」设置：调试端口只能由启动参数给。这一栏把
   * 「找 exe → 填端口 → 带端口启动 → 等端口就绪」串起来，失败原因由后端给中文结论。 */
  const COMPANION_MODES = ['companion', 'companion_hook'];
  const DEFAULT_COMPANION_PORT = 19222;   // 与后端 settings.DouyinConfig.companion_port 默认值一致
  const isCompanionMode = computed(() => platform.value === 'douyin' && COMPANION_MODES.indexOf(listenMode.value) >= 0);
  const companionPath = computed(() => String(getPath(state.cfg, 'sources.douyin.companion_path') || ''));
  const companionPort = computed(() => {
    const raw = Number(getPath(state.cfg, 'sources.douyin.companion_port'));
    return Number.isFinite(raw) && raw > 0 && raw < 65536 ? Math.trunc(raw) : DEFAULT_COMPANION_PORT;
  });
  const companionInfo = ref(null);
  const companionBusy = ref(false);
  const companionMsg = ref('');
  const companionOk = ref(false);
  const companionBlocked = computed(() => !!(companionInfo.value && companionInfo.value.blocked));
  const companionBlockedHint = computed(() => (companionInfo.value && companionInfo.value.blockedHint) || '');
  const companionUnlockText = computed(() => (companionBusy.value ? '解锁中…' : '解锁调试端口'));
  /* 探测结果的说明文字：有没有找到、是不是手动指定的、端口开没开、这版会不会被封 */
  const companionDetectText = computed(() => {
    const info = companionInfo.value;
    if (!info) return '';   // 没点过「检测」就不显示这一行（常驻提示已按用户要求去掉）
    const parts = [];
    if (info.exe) {
      parts.push('已找到：' + info.exe + (info.source === 'config' ? '（手动指定）' : '（自动探测）'));
    } else {
      parts.push('没找到直播伴侣：请点「选择」指定 直播伴侣.exe（安装器布局在 安装根\\版本号\\ 里）');
    }
    parts.push(info.portReady ? '调试端口 ' + info.port + ' 已就绪' : '调试端口 ' + info.port + ' 还没开');
    if (info.patched) parts.push('调试开关已解锁');
    else if (info.blocked) parts.push('这版伴侣会删掉调试端口开关');
    return parts.join('；');
  });

  /* 线路3/线路4 共用同一栏，但按钮文案和解释按通信方式变：线路3 是「由我们启动伴侣抓 ws 帧」，
     线路4 是「接一个已经带端口在跑的伴侣，注入脚本读页面弹幕」 */
  const companionLaunchText = computed(() =>
    listenMode.value === 'companion_hook' ? '带端口启动伴侣' : '启动直播伴侣'
  );
  const companionModeTip = computed(() =>
    listenMode.value === 'companion_hook'
      ? '线路4 只连端口：点下面的「带端口启动伴侣」把伴侣拉起来，再点「开始监听」就会把脚本注入伴侣页面读弹幕。'
      : '点下面的「启动直播伴侣」会用这个端口拉起伴侣，再点「开始监听」抓它的 websocket 帧。伴侣正在运行时是单实例，新的启动参数不生效，请先从托盘完全退出。'
  );

  function onCompanionPathInput(v) {
    setPath(state.cfg, 'sources.douyin.companion_path', String(v || '').trim());
    companionInfo.value = null;
    companionMsg.value = '';
  }

  function onCompanionPortInput(v) {
    const n = Math.trunc(Number(v));
    if (Number.isFinite(n) && n > 0 && n < 65536) setPath(state.cfg, 'sources.douyin.companion_port', n);
  }

  /* 探测：只读后端状态，不启动任何进程 */
  async function refreshCompanion() {
    if (!isCompanionMode.value || companionBusy.value) return;
    try {
      const mode = listenMode.value === 'companion_hook' ? 'companion_hook' : 'companion';
      companionInfo.value = await api('GET', '/sources/companion?mode=' + mode);
    } catch (err) {
      companionMsg.value = '探测直播伴侣失败：' + (err && err.message ? err.message : err);
      companionOk.value = false;
    }
  }

  /* 选择 exe：走 Electron 外壳的原生文件框；浏览器里没有这个能力就提示手填 */
  async function pickCompanion() {
    const pick = window.electronAPI && window.electronAPI.selectFiles;
    if (typeof pick !== 'function') {
      toast('当前环境不能选文件，请直接粘贴 直播伴侣.exe 的完整路径', 'warn');
      return;
    }
    let files = [];
    try {
      files = (await pick({ filters: [{ name: '直播伴侣', extensions: ['exe'] }] })) || [];
    } catch (err) {
      toast('打开文件选择框失败：' + (err && err.message ? err.message : err), 'err');
      return;
    }
    const hit = files && files[0];
    if (!hit) return;
    setPath(state.cfg, 'sources.douyin.companion_path', hit);
    companionMsg.value = '';
    await refreshCompanion();
  }

  /* 一键解锁调试端口（弹管理员 UAC 改伴侣 index.js 的守卫）并带端口启动；
     后端整个流程可能跑一分多钟（等 UAC、等端口），所以超时放宽到 150 秒 */
  async function unlockCompanion() {
    if (companionBusy.value) return;
    companionBusy.value = true;
    companionMsg.value = '';
    try {
      const res = await api(
        'POST',
        '/sources/companion/unlock',
        {
          path: companionPath.value,
          port: companionPort.value,
          mode: listenMode.value === 'companion_hook' ? 'companion_hook' : 'companion',
        },
        { timeoutMs: 150000 }
      );
      companionOk.value = !!(res && res.ok);
      companionMsg.value = (res && res.message) || (companionOk.value ? '已解锁' : '解锁失败');
      if (res && res.probe) companionInfo.value = res.probe;
      if (companionOk.value) toast('调试端口已解锁，直播伴侣已带端口 ' + companionPort.value + ' 启动', 'ok');
    } catch (err) {
      companionOk.value = false;
      companionMsg.value = (err && err.message) ? err.message : '解锁调试端口失败';
    } finally {
      companionBusy.value = false;
    }
  }

  /* 带调试端口启动：后端负责拉起进程并等端口；这里只显示它给的中文结论 */
  async function launchCompanion() {
    if (companionBusy.value) return;
    companionBusy.value = true;
    companionMsg.value = '';
    try {
      const res = await api(
        'POST',
        '/sources/companion/launch',
        {
          path: companionPath.value,
          port: companionPort.value,
          mode: listenMode.value === 'companion_hook' ? 'companion_hook' : 'companion',
        },
        { timeoutMs: 60000 }
      );
      companionOk.value = !!(res && res.ok);
      companionMsg.value = (res && res.message) || (companionOk.value ? '已启动' : '启动失败');
      if (res && res.probe) companionInfo.value = res.probe;
      if (companionOk.value) toast('直播伴侣已带调试端口 ' + companionPort.value + ' 启动', 'ok');
    } catch (err) {
      companionOk.value = false;
      companionMsg.value = (err && err.message) ? err.message : '启动直播伴侣失败';
    } finally {
      companionBusy.value = false;
    }
  }

  /* 切到线路3/4 时探测一次伴侣（外部推送 / 演示数据面板各自在组件挂载时拉取） */
  watch([platform, listenMode], () => {
    if (isCompanionMode.value) refreshCompanion();
  });

  return { COMPANION_MODES, DEFAULT_COMPANION_PORT, isCompanionMode, companionPath, companionPort, companionInfo, companionBusy, companionMsg, companionOk, companionBlocked, companionBlockedHint, companionUnlockText, companionDetectText, companionLaunchText, companionModeTip, onCompanionPathInput, onCompanionPortInput, refreshCompanion, pickCompanion, unlockCompanion, launchCompanion };
}

