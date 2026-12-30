import { computed, ref, watch } from 'vue';

/** 中控台音频回避与麦克风电平：快轮询 /audio/mic，勾选回避且页签可见时才发请求。 */
export function useConsoleMic({ state, api, getPath, setPath }) {
  /* ───────────── 音频回避 ─────────────
   * 输出/输入设备与「显示全部设备」已搬到「系统设置 › 音频设备」：那是开播前配一次的东西，
   * 中控这页只留和实时状态有关的回避参数（它要看麦克风电平）。 */
  const duckEnabled = computed({
    get: () => !!getPath(state.cfg, 'audio.duck.enabled'),
    set: (v) => setPath(state.cfg, 'audio.duck.enabled', !!v),
  });

  /* ───────────── 麦克风电平条 ─────────────
   * 数据源是后端 /audio/mic（只回监视器状态）。为什么不直接读 /status/light 里的 mic：
   * 那是 2.5 秒一次的轮询，画成条子会一格一格地跳，看着像卡住；这里自己按 200ms 快轮询，
   * 而且只在「中控页可见 + 勾了音频回避」时才发 —— 后端没开回避时压根不采集麦克风，
   * 多发一个请求也是白转。micLive 拿到就盖住 /status/light 那份旧值。 */
  const MIC_FLOOR_DB = -60;   // 条子左端：再低就是静音，画出来没有信息量
  const MIC_FAST_MS = 200;
  const micLive = ref(null);
  let micTimer = null;
  let micBusy = false;        // 上一发还没回来就跳过这一拍，别把请求堆在队列里
  let micFails = 0;           // 连续失败次数：撞上老后端（没这个接口）就退回 /status/light 那份

  async function pollMic() {
    if (micBusy) return;
    micBusy = true;
    try {
      const r = (await api('GET', '/audio/mic')) || {};
      micFails = 0;
      micLive.value = {
        running: !!r.running,
        level: Number(r.level || 0),
        peak: Number(r.peak || 0),
        deviceName: r.deviceName || '',
        error: r.error || '',
      };
    } catch (err) {
      // 接口不存在（后端还是旧版本）时别每 200ms 空转一次：连着失败三拍就彻底停掉快轮询，
      // 条子改用 /status/light 里的 mic（2.5 秒一档，粗一点但照样能看），也不至于整块报错。
      micLive.value = null;
      if (++micFails >= 3) stopMicPoll();
    } finally {
      micBusy = false;
    }
  }

  function startMicPoll() {
    if (micTimer || !duckEnabled.value) return;
    pollMic();
    micTimer = setInterval(() => {
      // 页签切走或者中途取消了回避，就自己停（取消勾选时 watch 也会停一次）
      if (state.tab !== 'console' || !duckEnabled.value) {
        stopMicPoll();
        return;
      }
      pollMic();
    }, MIC_FAST_MS);
  }

  function stopMicPoll() {
    if (micTimer) {
      clearInterval(micTimer);
      micTimer = null;
    }
  }

  // 勾上就立刻开始监听；取消勾选时把手上那份读数清掉，免得留一条假的电平挂在条子上
  watch(duckEnabled, (on) => {
    if (on) startMicPoll();
    else {
      stopMicPoll();
      micLive.value = null;
    }
  });

  const micStatus = computed(
    () => micLive.value || getPath(state.status, 'mic') || (state.light && state.light.mic) || {},
  );
  const micRunning = computed(() => !!micStatus.value.running);
  const micError = computed(() => {
    const e = micStatus.value.error;
    // 后端在没麦克风时给的是一整句（如"没有可用的麦克风（…）；音频回避已停用"）：
    // 条子下面那行放不下整句，只留前半句，剩下的自己去看日志。
    return e ? String(e).split('；')[0].slice(0, 60) : '';
  });
  const thrDb = computed(() => {
    const v = Number(getPath(state.cfg, 'audio.duck.threshold'));
    return Number.isFinite(v) && v < 0 ? v : -30;
  });
  const duckReduction = computed(() => {
    const v = Number(getPath(state.cfg, 'audio.duck.reduction'));
    return Number.isFinite(v) ? v : 60;
  });

  // dBFS → 0~100%：-60 贴左端，0 顶右端，阈值竖线用同一套换算（-30 dB 正好落在 50%）
  function dbToPct(db) {
    const pct = ((Number(db) - MIC_FLOOR_DB) / (0 - MIC_FLOOR_DB)) * 100;
    return Math.max(0, Math.min(100, pct));
  }

  const micPct = computed(() => (micRunning.value ? dbToPct(micStatus.value.level) : 0));
  const thrPct = computed(() => dbToPct(thrDb.value));
  const micHot = computed(() => micRunning.value && Number(micStatus.value.level || -100) >= thrDb.value);
  const micValueText = computed(() => {
    if (!duckEnabled.value) return '未启用';
    if (micError.value) return '异常';
    if (!micRunning.value) return '未监听';
    return Number(micStatus.value.level || 0).toFixed(1) + ' dB';
  });
  const micFoot = computed(() => {
    if (!duckEnabled.value) return '勾选「启用音频回避」后开始监听麦克风';
    if (micError.value) return micError.value;
    if (!micRunning.value) return '正在等麦克风…';
    const name = String(micStatus.value.deviceName || '').trim();
    return '说话时自动压低播报音量' + (name ? ' · ' + name : '');
  });

  return { duckEnabled, micStatus, micRunning, micError, thrDb, duckReduction, dbToPct, micPct, thrPct, micHot, micValueText, micFoot, startMicPoll, stopMicPoll };
}

