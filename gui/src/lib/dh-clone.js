/* 数字人克隆（LiveTalking 形象生成 API）：选视频 → 上传 → 轮询任务 → 写回 avatar_id。
 * 从 DhChannelsView.vue 抽出的组合式，绑定名与模板保持一致。 */
import { computed, nextTick, ref } from 'vue';
export function useDhClone({ getCur, svc, setSvc, fmtBytes, api, toast, flushSave }) {
  /* ───────────── 数字人克隆（LiveTalking 形象生成 API，2026-12） ─────────────
   * 用户：「数字人设置中 LiveTalking 中增加数字人克隆功能」。
   * LiveTalking（2026-05 之后）自带形象生成管线：POST /api/avatar 传一段正脸底片视频，
   * 它起一个异步任务生成 data/avatars/<avatar_id>；GET /api/avatar 列形象、GET /api/avatar/task/<id>
   * 查进度、DELETE /api/avatar/<id> 删形象。浏览器直连 8010 会被 CORS 拦，所以列表 / 任务 /
   * 缩略图都由后端代理（/api/digital-human/avatar*），这里只负责「选视频 → 传 → 轮询 → 写回 id」。
   * 生成跑在 LiveTalking 的 GPU 上，同一条任务可能几分钟；弹窗关掉也不影响，重新打开会接着显示进度。 */
  const CLONE_MAX = 300 * 1024 * 1024;
  const CLONE_MODELS = [
    { value: 'musetalk', label: 'MuseTalk（半身 / 质量更好）' },
    { value: 'wav2lip', label: 'Wav2Lip（只动嘴 / 更稳）' },
  ];
  const cloneDlg = ref(false);
  const cloneBusy = ref(false);
  const cloneMsg = ref('');
  const cloneBad = ref(false);
  const cloneVideoInput = ref(null);
  /* 刚提交的任务：轮询它的进度，completed 后自动写回 avatar_id（只做一次）。
     弹窗里不再列形象库（2026-12 用户：「左侧形象去掉」），所以完成状态靠任务接口判断。 */
  const cloneWatch = ref('');
  /* 提交时选中的服务商：轮询 / 完成写回都认它，别因为中途切了左栏把新形象写到别家头上 */
  const cloneProvider = ref('');
  const cloneTaskId = ref('');
  const cloneProgress = ref(0);
  const cloneRunning = computed(() => !!cloneTaskId.value);
  /* 后台轮询的上限：LiveTalking 重启 / 任务被删时别永远每 2 秒问一次 */
  const CLONE_WATCH_MAX_MS = 30 * 60 * 1000;
  let cloneWatchAt = 0;
  let cloneTaskErrors = 0;
  const cloneForm = ref(emptyCloneForm());
  let cloneTimer = 0;

  function emptyCloneForm() {
    return {
      id: '', model: 'wav2lip', advanced: false,
      img_size: '', face_det_batch_size: '', pads: '', nosmooth: false,
      bbox_shift: '', extra_margin: '', parsing_mode: '', version: '',
      file: null, fileName: '', fileSize: 0,
    };
  }

  const cloneFileLabel = computed(() => {
    const f = cloneForm.value.file;
    if (!f) return '还没选视频';
    return (cloneForm.value.fileName || '视频') + ' · ' + fmtBytes(cloneForm.value.fileSize);
  });

  function openCloneDialog() {
    const key = getCur() && getCur().key;
    if (!key) return;
    const aid = String(svc(key, 'avatar_id') || '');
    cloneForm.value = emptyCloneForm();
    cloneForm.value.model = /musetalk/i.test(aid) ? 'musetalk' : 'wav2lip';
    cloneBad.value = false;
    cloneMsg.value = cloneTaskId.value
      ? '正在生成「' + cloneWatch.value + '」…'
      : '';
    cloneDlg.value = true;
    /* 上一次提交还没跑完时重开弹窗：接着轮询，完成时照样写回 avatar_id */
    if (cloneTaskId.value) startClonePoll();
  }

  function closeCloneDialog() {
    cloneDlg.value = false;
    /* 生成还没完：关掉弹窗也继续轮询，完成时自动把 avatar_id 填回去 */
    if (cloneTaskId.value) startClonePoll();
    else stopClonePoll();
  }

  function startClonePoll() {
    stopClonePoll();
    cloneTimer = setInterval(pollCloneTask, 2000);
  }

  function stopClonePoll() {
    if (cloneTimer) clearInterval(cloneTimer);
    cloneTimer = 0;
  }

  async function pollCloneTask() {
    if (!cloneTaskId.value) { stopClonePoll(); return; }
    const key = cloneProvider.value || (getCur() && getCur().key);
    if (!key) return;
    if (cloneWatchAt && Date.now() - cloneWatchAt > CLONE_WATCH_MAX_MS) {
      cloneTaskId.value = '';
      stopClonePoll();
      cloneBad.value = true;
      cloneMsg.value = '任务超过 30 分钟还没有结果：去 LiveTalking 上确认生成状态，或稍后手填 avatar_id';
      toast('克隆任务的进度一直没有结果（超过 30 分钟）', 'warn');
      return;
    }
    try {
      const r = await api('GET', '/digital-human/avatar/task?provider=' + encodeURIComponent(key)
        + '&task_id=' + encodeURIComponent(cloneTaskId.value));
      cloneTaskErrors = 0;
      const task = (r && r.task) || {};
      const status = String(task.status || '').toLowerCase();
      const p = Math.max(0, Math.min(100, Number(task.progress) || 0));
      cloneProgress.value = p;
      if (status === 'completed') {
        const made = cloneWatch.value;
        cloneTaskId.value = '';
        cloneWatch.value = '';
        cloneWatchAt = 0;
        stopClonePoll();
        cloneMsg.value = '克隆完成：' + made;
        cloneBad.value = false;
        await applyCloneAvatar({ avatar_id: made }, key);
      } else if (status === 'failed') {
        const why = String(task.error || 'LiveTalking 没有给出原因');
        cloneTaskId.value = '';
        cloneWatch.value = '';
        cloneWatchAt = 0;
        stopClonePoll();
        cloneBad.value = true;
        cloneMsg.value = '克隆失败：' + why;
        toast('克隆失败：' + why, 'err');
      } else {
        cloneBad.value = false;
        cloneMsg.value = (status === 'pending' ? '排队中' : '生成中 ' + p + '%')
          + '：LiveTalking 正在生成「' + cloneWatch.value + '」';
      }
    } catch (err) {
      cloneTaskErrors += 1;
      if (cloneTaskErrors >= 10) {
        cloneTaskId.value = '';
        stopClonePoll();
        cloneBad.value = true;
        cloneMsg.value = '查不到克隆进度：' + err.message;
      }
    }
  }

  function pickCloneVideo() {
    if (cloneBusy.value) return;
    cloneVideoInput.value?.click();
  }

  function onCloneVideoFile(ev) {
    const input = ev && ev.target;
    const file = input && input.files && input.files[0];
    if (input) input.value = '';
    if (!file) return;
    const isVideo = /^video\//.test(file.type || '')
      || /\.(mp4|mov|webm|mkv|avi)$/i.test(String(file.name || ''));
    if (!isVideo) {
      toast('请选择视频文件（mp4 / mov / webm）', 'warn');
      return;
    }
    if (file.size > CLONE_MAX) {
      toast('视频太大：请控制在 300MB 以内（剪短一点即可）', 'warn');
      return;
    }
    cloneForm.value.file = file;
    cloneForm.value.fileName = String(file.name || '');
    cloneForm.value.fileSize = Number(file.size) || 0;
    cloneMsg.value = '';
    cloneBad.value = false;
  }

  async function startClone() {
    if (cloneBusy.value || cloneRunning.value) return;
    const key = getCur() && getCur().key;
    const file = cloneForm.value.file;
    if (!key || !file) {
      cloneMsg.value = '先选一段形象视频';
      cloneBad.value = true;
      return;
    }
    const aid = String(cloneForm.value.id || '').trim() || ('dh_' + Date.now().toString(36));
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(aid)) {
      cloneMsg.value = '形象 ID 只能用字母 / 数字 / 下划线 / 减号（1~64 位）';
      cloneBad.value = true;
      return;
    }
    const model = String(cloneForm.value.model || '').trim() || 'wav2lip';
    const qs = new URLSearchParams({
      provider: key,
      avatar_id: aid,
      model,
      filename: String(file.name || 'avatar.mp4'),
    });
    if (cloneForm.value.advanced) {
      ['img_size', 'face_det_batch_size', 'pads', 'bbox_shift',
        'extra_margin', 'parsing_mode', 'version'].forEach((field) => {
        const value = String(cloneForm.value[field] || '').trim();
        if (value) qs.set(field, value);
      });
      if (cloneForm.value.nosmooth) qs.set('nosmooth', 'true');
    }
    cloneBusy.value = true;
    cloneBad.value = false;
    cloneMsg.value = '正在上传视频（' + fmtBytes(Number(file.size) || 0) + '）…';
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), 10 * 60 * 1000) : 0;
    try {
      const res = await fetch('/api/digital-human/avatar?' + qs.toString(), {
        method: 'POST',
        headers: { 'Content-Type': file.type || 'application/octet-stream' },
        body: file,
        signal: controller ? controller.signal : undefined,
      });
      let data = null;
      try { data = await res.json(); } catch (err) { data = null; }
      if (!res.ok) throw new Error((data && (data.detail || data.error)) || ('HTTP ' + res.status));
      const made = String((data && data.avatarId) || aid);
      const taskId = String((data && data.taskId) || '');
      cloneForm.value.file = null;
      cloneForm.value.fileName = '';
      cloneForm.value.fileSize = 0;
      if (cloneVideoInput.value) cloneVideoInput.value.value = '';
      if (taskId) {
        cloneWatch.value = made;
        cloneProvider.value = key;
        cloneTaskId.value = taskId;
        cloneWatchAt = Date.now();
        cloneTaskErrors = 0;
        cloneProgress.value = 0;
        cloneMsg.value = '已提交：LiveTalking 正在生成「' + made + '」，进度会自动刷新';
        toast('已提交克隆任务：' + made + '（完成后自动填到 avatar_id）', 'ok');
        startClonePoll();
      } else {
        /* 服务端没回任务 id（老版本 / 只写元数据）：id 已经知道，直接填上，生成完就能用 */
        cloneMsg.value = '已提交克隆任务：「' + made + '」，稍等生成完成后就能用';
        toast('已提交克隆任务：' + made, 'ok');
        await applyCloneAvatar({ avatar_id: made }, key);
      }
    } catch (err) {
      cloneBad.value = true;
      const msg = err && err.name === 'AbortError'
        ? '上传超时（10 分钟）：视频太大或网络太慢，剪短一点再试'
        : String((err && err.message) || err);
      cloneMsg.value = '提交失败：' + msg;
      toast('提交克隆任务失败：' + msg, 'err');
    } finally {
      if (timer) clearTimeout(timer);
      cloneBusy.value = false;
    }
  }

  async function applyCloneAvatar(it, providerKey = '') {
    const key = String(providerKey || '').trim() || (getCur() && getCur().key);
    if (!key || !it || !it.avatar_id) return;
    setSvc(key, 'avatar_id', it.avatar_id);
    await nextTick();
    await flushSave();
    toast('克隆完成，已自动使用形象：' + it.avatar_id, 'ok');
  }

  return { CLONE_MAX, CLONE_MODELS, cloneDlg, cloneBusy, cloneMsg, cloneBad, cloneVideoInput, cloneWatch, cloneProvider, cloneTaskId, cloneProgress, cloneRunning, CLONE_WATCH_MAX_MS, cloneForm, emptyCloneForm, cloneFileLabel, openCloneDialog, closeCloneDialog, startClonePoll, stopClonePoll, pollCloneTask, pickCloneVideo, onCloneVideoFile, startClone, applyCloneAvatar };
}
