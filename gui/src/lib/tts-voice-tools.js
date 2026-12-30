import { computed, nextTick, ref } from 'vue';

export function useTtsVoiceTools({ sel, dirValue, saveNow, loadVoices, toast, api }) {
  /* ── 上传 wav 音色（可选音色那一组的组头） ───────────────────────
   * 落点就是上面「音色目录」那一格，传完刷新列表：新音色作为可选行出现，
   * 用户打开它的开关才建通道（保持「同一个服务商只开一个音色」的语义不变）。
   * 远程 / 音色在服务端管理的引擎不提供上传：Edge 直连微软云端、阿里在云端复刻、
   * Kokoro 的克隆音色在 kokoro-uiapi 自己的网页上传，客户端只负责挑 id。 */
  const uploadEl = ref(null);
  const uploading = ref(false);
  /* 硅基流动专用：本机 wav 传不上云端就等于没有音色，所以选完文件先弹小窗补两样上游必填的东西
   * （音色名 customName + 这段录音说的话 text），再连文件一起 POST 给后端 /tts/voice/upload */
  const cloudOpen = ref(false);
  const cloudBusy = ref(false);
  const cloudFile = ref(null);
  const cloudName = ref('');
  const cloudText = ref('');
  const cloudNameEl = ref(null);
  /* 除 Edge TTS 外都能上传（用户 2026-12 要求：本地 / 云端一视同仁，传进上面那格「音色目录」）。
   * Edge 直连微软云端，音色是系统内置的，没有目录可传。 */
  const NO_UPLOAD_SERVICES = ['edge_tts'];
  const canUpload = computed(() => !!sel.value && NO_UPLOAD_SERVICES.indexOf(sel.value) < 0);

  function pickVoiceUpload() {
    if (uploadEl.value) uploadEl.value.click();
  }

  const uploadTitle = computed(() => {
    if (uploading.value || cloudBusy.value) return '上传中…';
    if (sel.value === 'siliconflow_tts') return '上传 wav 音色到硅基流动（换一个云端复刻音色）';
    return '上传 wav 音色（传到上面的音色目录）';
  });

  function closeCloudUpload() {
    /* 传着的时候别关窗：不然用户以为取消了，云端其实已经收到文件 */
    if (cloudBusy.value) return;
    cloudOpen.value = false;
    cloudFile.value = null;
  }

  async function confirmCloudUpload() {
    const file = cloudFile.value;
    if (!file || cloudBusy.value) return;
    const spoken = String(cloudText.value || '').trim();
    if (!spoken) {
      toast('请填写「录音里说的话」（云端复刻音色必填）', 'err');
      return;
    }
    const service = 'siliconflow_tts';
    const custom = String(cloudName.value || '').trim() || file.name.replace(/\.wav$/i, '');
    cloudBusy.value = true;
    try {
      /* 先把界面上的密钥 / 地址 / 模型存进配置再传：后端读的是已落盘的配置 */
      await saveNow();
      const buf = await file.arrayBuffer();
      const url =
        '/api/tts/voice/upload?name=' +
        encodeURIComponent(file.name) +
        '&service=' +
        encodeURIComponent(service) +
        '&text=' +
        encodeURIComponent(spoken) +
        '&customName=' +
        encodeURIComponent(custom);
      const resp = await fetch(url, {
        method: 'POST',
        body: buf,
        headers: { 'Content-Type': 'application/octet-stream' },
      });
      if (!resp.ok) {
        let detail = '';
        try {
          const body = await resp.json();
          detail = body && body.detail ? body.detail : '';
        } catch (e) {
          /* 非 JSON 错误体，用状态码兜底 */
        }
        throw new Error(detail || 'HTTP ' + resp.status);
      }
      let info = {};
      try {
        info = (await resp.json()) || {};
      } catch (e) {
        /* 老后端不回 JSON 也不影响云端已经传成功 */
      }
      toast('已上传音色到硅基流动：' + (info.name || custom), 'ok');
      cloudBusy.value = false;
      cloudOpen.value = false;
      cloudFile.value = null;
      cloudText.value = '';
      await loadVoices(service);
    } catch (err) {
      toast('上传音色到云端失败：' + err.message, 'err');
    } finally {
      cloudBusy.value = false;
    }
  }

  async function onUploadVoice(ev) {
    const input = ev.target;
    const file = input.files && input.files[0];
    if (!file) return;
    if (!/\.wav$/i.test(file.name)) {
      toast('只支持 .wav 音色文件（音色列表只识别 wav）', 'err');
      input.value = '';
      return;
    }
    const service = sel.value;
    /* 硅基流动：云端引擎读不到本机音色目录，先弹窗补「音色名 + 录音里说的话」再传云端 */
    if (service === 'siliconflow_tts') {
      cloudFile.value = file;
      cloudName.value = file.name.replace(/\.wav$/i, '');
      cloudText.value = '';
      cloudBusy.value = false;
      cloudOpen.value = true;
      input.value = '';
      nextTick(() => {
        if (cloudNameEl.value) cloudNameEl.value.focus();
      });
      return;
    }
    uploading.value = true;
    try {
      await saveNow();
      const buf = await file.arrayBuffer();
      /* 落点 = 面板上「音色目录」那一格（后端 voice_assets.resolve 认它，留空则 data/tts/<service>） */
      const url =
        '/api/audio/upload?name=' +
        encodeURIComponent(file.name) +
        '&service=' +
        encodeURIComponent(service) +
        '&dir=' +
        encodeURIComponent(dirValue.value);
      const resp = await fetch(url, {
        method: 'POST',
        body: buf,
        headers: { 'Content-Type': 'application/octet-stream' },
      });
      if (!resp.ok) {
        let detail = '';
        try {
          const body = await resp.json();
          detail = body && body.detail ? body.detail : '';
        } catch (e) {
          /* 非 JSON 错误体，用状态码兜底 */
        }
        throw new Error(detail || 'HTTP ' + resp.status);
      }
      let saved = '';
      try {
        const body = await resp.json();
        saved = (body && body.dir) || '';
      } catch (e) {
        /* 老后端不回 JSON 也不影响上传结果 */
      }
      toast('已上传音色：' + file.name + (saved ? '（' + saved + '）' : ''), 'ok');
      await loadVoices(service);
    } catch (err) {
      toast('上传音色失败：' + err.message, 'err');
    } finally {
      uploading.value = false;
      input.value = '';
    }
  }

  /* ── 录制声音（音色组头的麦克风按钮） ─────────────────────────
   * 录音在后端做（sounddevice，用的就是「系统设置 › 音频设备」那块输入设备），页面只负责
   * 开窗、轮询 /api/audio/record 画计时 / 电平，以及五个动作：
   *   开始录制 → 停止（音频留在后端内存）→ 试听 / 重录 / 保存。
   * 为什么不在这里用 getUserMedia：Electron 里要额外的麦克风权限，录出来还是 webm/opus，
   * 还得再转一道 wav；后端本来就在用同一块麦做音频回避，录出来直接是 16bit 单声道 wav。 */
  const recOpen = ref(false);
  const recStarting = ref(false);
  const recSaving = ref(false);
  const recName = ref('');
  const recError = ref('');
  const recPreviewUrl = ref('');
  const recAudioEl = ref(null);
  const emptyRec = () => ({
    recording: false, pending: false, seconds: 0, level: -100, peak: -100, maxSeconds: 60, deviceName: '',
  });
  const rec = ref(emptyRec());
  let recTimer = 0;

  /* 除 Edge TTS 外都能录（与上传同一档：Edge 的音色在微软云端，录一段本机 wav 也用不上） */
  const canRecord = computed(() => !!sel.value && NO_UPLOAD_SERVICES.indexOf(sel.value) < 0);
  const recordTitle = computed(() => (recStarting.value
    ? '正在打开麦克风…'
    : '录制声音（用麦克风录一段参考音频，存进上面的音色目录）'));
  const recDeviceName = computed(() => String(rec.value.deviceName || ''));
  const recTimeText = computed(() => {
    const total = Math.max(0, Math.floor(Number(rec.value.seconds) || 0));
    return String(Math.floor(total / 60)).padStart(2, '0') + ':' + String(total % 60).padStart(2, '0');
  });
  const recLevelPct = computed(() => {
    const lv = Number(rec.value.level);
    if (!Number.isFinite(lv)) return 0;
    return Math.max(0, Math.min(100, Math.round(((lv + 60) / 60) * 100)));
  });
  const recLevelText = computed(() => {
    const lv = Number(rec.value.level);
    return Number.isFinite(lv) && lv > -100 ? Math.round(lv) + ' dB' : '—';
  });
  /* 已停止但还没保存的那一段：亮出「试听 / 重录 / 保存」 */
  const recPending = computed(() => !!rec.value.pending && !rec.value.recording);
  const recStateText = computed(() => {
    if (rec.value.recording) return '录音中…';
    if (recPending.value) return '已停止 · 可以试听 / 重录 / 保存';
    return '还没开始';
  });
  const recFootHint = computed(() => {
    const max = Number(rec.value.maxSeconds) || 60;
    if (rec.value.recording) return '最长 ' + max + ' 秒，到点自动停（音频还在，照样能保存）。';
    if (recPending.value) return '保存后这段就从缓冲区清掉；不满意先「重录」。';
    return '最长 ' + max + ' 秒。';
  });

  function stopRecPoll() {
    if (recTimer) {
      clearInterval(recTimer);
      recTimer = 0;
    }
  }
  function startRecPoll() {
    stopRecPoll();
    recTimer = setInterval(async () => {
      if (!recOpen.value) { stopRecPoll(); return; }
      let s = null;
      try {
        s = await api('GET', '/audio/record');
        rec.value = Object.assign({}, rec.value, s || {});
      } catch (e) {
        /* 后端在切流 / 窗口刚关：轮询失败不打扰主播，下一拍再试 */
        return;
      }
      if (s && !s.recording) {
        /* 到 60 秒上限后端会自己停：不再轮询，直接把试听条挂出来 */
        stopRecPoll();
        if (s.pending && !recPreviewUrl.value) {
          recPreviewUrl.value = '/api/audio/record/preview?t=' + Date.now();
        }
      }
    }, 250);
  }

  function resetRecord() {
    rec.value = emptyRec();
    recError.value = '';
    recPreviewUrl.value = '';
    recName.value = '';
  }

  function openRecord() {
    if (!sel.value) return;
    recOpen.value = true;
    recStarting.value = false;
    recSaving.value = false;
    resetRecord();
  }

  async function startRecord() {
    if (!sel.value || recStarting.value || recSaving.value) return;
    recError.value = '';
    recPreviewUrl.value = '';
    recStarting.value = true;
    try {
      /* 目录可能刚改过：后端按「已保存的配置」解析落点，所以先落盘再开麦 */
      await saveNow();
      const s = await api('POST', '/audio/record/start', { service: sel.value, dir: dirValue.value });
      rec.value = Object.assign(emptyRec(), s || {});
      startRecPoll();
    } catch (err) {
      stopRecPoll();
      recError.value = '打不开麦克风：' + err.message;
    } finally {
      recStarting.value = false;
    }
  }

  async function stopRecord() {
    if (!rec.value.recording) return;
    recError.value = '';
    stopRecPoll();
    try {
      const s = await api('POST', '/audio/record/stop');
      rec.value = Object.assign({}, rec.value, s || {}, { recording: false });
      recPreviewUrl.value = '/api/audio/record/preview?t=' + Date.now();
    } catch (err) {
      recError.value = '停止失败：' + err.message;
      startRecPoll();
    }
  }

  function previewRecord() {
    recError.value = '';
    const el = recAudioEl.value;
    if (!el) return;
    try {
      el.currentTime = 0;
      const playing = el.play();
      if (playing && typeof playing.catch === 'function') playing.catch(() => {});
    } catch (e) {
      /* 浏览器拦截自动播放时，下面的播放条还能手动点 */
    }
  }

  async function restartRecord() {
    if (recSaving.value || recStarting.value) return;
    try {
      await api('POST', '/audio/record/cancel');
    } catch (e) {
      /* 缓冲区本来就空了也会报错：重录照走 */
    }
    recPreviewUrl.value = '';
    rec.value = emptyRec();
    await startRecord();
  }

  async function saveRecord() {
    if (!sel.value || recSaving.value) return;
    const service = sel.value;
    recSaving.value = true;
    recError.value = '';
    try {
      const r = await api('POST', '/audio/record/save', {
        service,
        dir: dirValue.value,
        name: String(recName.value || '').trim(),
      });
      const saved = String((r && r.name) || '');
      const where = String((r && r.dir) || dirValue.value || '');
      recOpen.value = false;
      resetRecord();
      toast('已录好音色：' + saved + (where ? '（' + where + '）' : ''), 'ok');
      if (r && r.warning) toast(String(r.warning), 'warn');
      await loadVoices(service);
      /* 硅基流动：云端读不到本机 wav，录完接着把那一段传到云端换复刻音色 */
      if (service === 'siliconflow_tts' && saved) await handRecordToCloud(saved, where);
    } catch (err) {
      recError.value = '保存失败：' + err.message;
      startRecPoll();
    } finally {
      recSaving.value = false;
    }
  }

  async function handRecordToCloud(name, dir) {
    try {
      const qs = '?name=' + encodeURIComponent(name)
        + '&dir=' + encodeURIComponent(dir || '')
        + '&service=' + encodeURIComponent('siliconflow_tts');
      const resp = await fetch('/api/audio/voicefile' + qs);
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const blob = await resp.blob();
      /* 复用「上传音色到硅基流动」那扇窗：它只要 name + arrayBuffer()，把刚录的 wav 当文件塞进去 */
      cloudFile.value = { name, arrayBuffer: async () => blob.arrayBuffer() };
      cloudName.value = String(name).replace(/\.wav$/i, '');
      cloudText.value = '';
      cloudBusy.value = false;
      cloudOpen.value = true;
      await nextTick();
      if (cloudNameEl.value) cloudNameEl.value.focus();
    } catch (err) {
      toast('录音已存进音色目录，但取回音频传给云端失败：' + err.message, 'err');
    }
  }

  async function closeRecord() {
    if (recSaving.value) return;
    stopRecPoll();
    const hadAudio = !!rec.value.recording || !!rec.value.pending;
    recOpen.value = false;
    resetRecord();
    if (!hadAudio) return;
    try {
      await api('POST', '/audio/record/cancel');
    } catch (e) {
      /* 后端可能已经自己停到上限了：取消失败不影响什么 */
    }
  }

  return {
    uploadEl, uploading, cloudOpen, cloudBusy, cloudFile, cloudName, cloudText, cloudNameEl, NO_UPLOAD_SERVICES, canUpload, pickVoiceUpload, uploadTitle, closeCloudUpload, confirmCloudUpload, onUploadVoice, recOpen, recStarting, recSaving, recName, recError, recPreviewUrl, recAudioEl, emptyRec, rec, canRecord, recordTitle, recDeviceName, recTimeText, recLevelPct, recLevelText, recPending, recStateText, recFootHint, stopRecPoll, startRecPoll, resetRecord, openRecord, startRecord, stopRecord, previewRecord, restartRecord, saveRecord, handRecordToCloud, closeRecord,
  };
}
