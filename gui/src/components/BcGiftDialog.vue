<script setup>
/* 礼物设置弹窗（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）。
 *
 * 壳子是 BcRuleDialog（和 MtVideoDialog 同一张 880×620 分节弹窗）：
 * 基础设置 / 动作 / 连续动作 / 后续动作，右侧实时「触发预览」，底栏恢复默认 / 取消 / 保存。
 * 礼物页表格里的「动作 / 连续动作 / 后续动作 / 编辑」都开这一张窗，只是打开时落在对应分节；
 * 弹窗里只改本地草稿，点「保存」才交给 BcGiftRules.vue 的 onGiftDialogSave() 落盘。
 * 素材下拉打开时刷新 /api/media/files；当前值不在列表里时补一个「素材不存在」选项，避免看起来丢了。 */
import { computed, ref, watch } from 'vue';
import BcRuleDialog from './BcRuleDialog.vue';
import BcVideoLook from './BcVideoLook.vue';
import { api } from '../lib/http.js';
import { toast } from '../lib/store.js';

const SECTIONS = [
  { key: 'basic', label: '基础设置' },
  { key: 'action', label: '动作' },
  { key: 'cont', label: '连续动作' },
  { key: 'follow', label: '后续动作' },
];
const ACTION_OPTIONS = [
  { value: 'text', label: '文本' },
  { value: 'audio', label: '音频' },
  { value: 'video', label: '视频' },
  { value: 'scene', label: '场景' },
  { value: 'ai', label: 'AI 即兴' },
];
const CONT_OPTIONS = [
  { value: '', label: '不设置' },
  { value: 'text', label: '文本' },
  { value: 'audio', label: '音频' },
  { value: 'video', label: '视频' },
  { value: 'scene', label: '场景' },
  { value: 'ai', label: 'AI 即兴' },
];
const FOLLOW_OPTIONS = [
  { value: '', label: '不设置' },
  { value: 'text', label: '文本' },
  { value: 'audio', label: '音频' },
  { value: 'video', label: '视频' },
  { value: 'ai', label: 'AI 即兴' },
];
const HELP = '真生效：基础匹配 / 冷却 / 每 N 个触发 / 启用，动作（文本 / 音频 / 视频 / 场景 / AI 即兴），'
  + '连击时的连续动作与最大连击上限，动作后面的后续动作。画面动作是视频时，显示方式和入场转场按分节里选的来；'
  + '场景动作只切直播画面、不播声音；文本里的 {用户名} {礼物名} {礼物数量} 会替换成实际值。'
  + '修改点「保存」才写入配置，取消 / × / Esc 都不保存。';
const UPLOAD_KIND = {
  action_audio: 'audio',
  action_video: 'video',
  cont_audio: 'audio',
  cont_video: 'video',
  follow_audio: 'audio',
  follow_video: 'video',
};

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '' },
  initial: { type: Object, default: null },
  initialSection: { type: String, default: 'basic' },
  allowName: { type: Boolean, default: false },
  gift: { type: Object, default: null },
  scenes: { type: Array, default: () => [] },
  saving: { type: Boolean, default: false },
});
const emit = defineEmits(['close', 'save']);

const section = ref('basic');

function emptyDraft() {
  return {
    name: '',
    value: '0',
    match: 'exact',
    every: '1',
    cooldown: '0',
    enabled: false,
    action_type: 'text',
    action_text: '',
    action_audio: '',
    action_video: '',
    action_scene: '',
    video_frame: '',
    video_trans: 'none',
    cont_type: '',
    cont_text: '',
    cont_audio: '',
    cont_video: '',
    cont_scene: '',
    cont_video_frame: '',
    cont_video_trans: 'none',
    max_repeat: '20',
    follow_type: '',
    follow_text: '',
    follow_audio: '',
    follow_video: '',
    follow_video_frame: '',
    follow_video_trans: 'none',
    orig_action_media: '',
    orig_cont_media: '',
    orig_follow_media: '',
  };
}
const draft = ref(emptyDraft());
const audioOpts = ref([]);
const videoOpts = ref([]);
const fileEl = ref(null);
const uploadBusy = ref(false);
const uploadTarget = ref('');
const uploadKind = ref('audio');
let pickingField = '';

const maxRepeatText = computed(() => String(Math.max(1, Math.min(50, parseInt(draft.value.max_repeat, 10) || 20))));
const sceneOpts = computed(() => {
  const list = (props.scenes || []).map((o) => ({ value: o.value, label: o.label }));
  const ensure = (value) => {
    if (!value || list.some((o) => o.value === value)) return;
    const id = String(value).replace(/^scene:/i, '');
    list.push({ value, label: '场景 · ' + (id || '已删除') + '（已删除）' });
  };
  ensure(draft.value.action_scene);
  ensure(draft.value.cont_scene);
  return list;
});

function emptyMediaOptions(kind) {
  return [{ value: '', label: kind === 'video' ? '（还没选视频，点右边上传）' : '（还没选音频，点右边上传）' }];
}
function seedMediaOptions() {
  const a = emptyMediaOptions('audio');
  const v = emptyMediaOptions('video');
  audioOpts.value = a;
  videoOpts.value = v;
  ensureMediaOption(audioOpts.value, draft.value.action_audio, false);
  ensureMediaOption(videoOpts.value, draft.value.action_video, true);
  ensureMediaOption(audioOpts.value, draft.value.cont_audio, false);
  ensureMediaOption(videoOpts.value, draft.value.cont_video, true);
  ensureMediaOption(audioOpts.value, draft.value.follow_audio, false);
  ensureMediaOption(videoOpts.value, draft.value.follow_video, true);
}
function ensureMediaOption(options, value, isVideo) {
  const cur = String(value || '');
  if (!cur || options.some((o) => o.value === cur)) return;
  options.push({ value: cur, label: (isVideo ? '视频 · ' : '音频 · ') + cur + '（素材不存在）' });
}
async function loadMaterials() {
  let files = [];
  try {
    const r = await api('GET', '/media/files');
    files = Array.isArray(r.files) ? r.files : [];
  } catch (err) {
    files = [];
  }
  const a = emptyMediaOptions('audio');
  const v = emptyMediaOptions('video');
  files.forEach((f) => {
    if (!f || !f.rel) return;
    if (f.kind === 'video') v.push({ value: f.rel, label: '视频 · ' + f.rel });
    else if (f.kind === 'audio') a.push({ value: f.rel, label: '音频 · ' + f.rel });
  });
  ensureMediaOption(a, draft.value.action_audio, false);
  ensureMediaOption(v, draft.value.action_video, true);
  ensureMediaOption(a, draft.value.cont_audio, false);
  ensureMediaOption(v, draft.value.cont_video, true);
  ensureMediaOption(a, draft.value.follow_audio, false);
  ensureMediaOption(v, draft.value.follow_video, true);
  audioOpts.value = a;
  videoOpts.value = v;
}

watch(() => props.open, (isOpen) => {
  if (!isOpen) return;
  section.value = props.initialSection || 'basic';
  draft.value = { ...emptyDraft(), ...(props.initial || {}) };
  uploadBusy.value = false;
  uploadTarget.value = '';
  pickingField = '';
  seedMediaOptions();
  loadMaterials();
}, { immediate: true });

function pickMedia(field) {
  if (uploadBusy.value) return;
  const kind = UPLOAD_KIND[field] || 'audio';
  pickingField = field;
  uploadKind.value = kind;
  const el = fileEl.value;
  if (!el) return;
  el.accept = kind === 'video'
    ? '.mp4,.mov,.mkv,.avi,.webm,.flv'
    : '.mp3,.wav,.m4a,.flac,.ogg,.aac,.wma';
  el.click();
}
async function onFile(ev) {
  const input = ev && ev.target;
  const file = input && input.files && input.files[0];
  if (input) input.value = '';
  const field = pickingField;
  const kind = uploadKind.value;
  pickingField = '';
  if (!file || !field) return;
  uploadBusy.value = true;
  uploadTarget.value = field;
  try {
    const res = await fetch('/api/media/upload?name=' + encodeURIComponent(file.name), {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file,
    });
    let data = null;
    try { data = await res.json(); } catch (err) { data = null; }
    if (!res.ok) throw new Error((data && (data.detail || data.error)) || ('HTTP ' + res.status));
    const rel = data && data.rel ? String(data.rel) : '';
    if (!rel) throw new Error('服务器没有返回素材路径');
    const opts = kind === 'video' ? videoOpts.value : audioOpts.value;
    if (!opts.some((o) => o.value === rel)) {
      opts.push({ value: rel, label: (kind === 'video' ? '视频 · ' : '音频 · ') + rel });
    }
    draft.value[field] = rel;
    toast('已上传：' + rel, 'ok');
  } catch (err) {
    toast('上传失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    uploadBusy.value = false;
    uploadTarget.value = '';
  }
}

function resetDraft() {
  const name = draft.value.name;
  draft.value = { ...emptyDraft(), name };
  toast('已恢复默认（礼物名没动）；点保存才会生效', 'ok');
}

function pickedMedia(type, audio, video, scene, origMedia, allowScene) {
  if (type === 'audio') return audio || '';
  if (type === 'video') return video || '';
  if (allowScene && type === 'scene') return scene || '';
  return origMedia || '';
}
function buildPayload() {
  const d = draft.value;
  const type = ACTION_OPTIONS.some((o) => o.value === d.action_type) ? d.action_type : 'text';
  const contType = CONT_OPTIONS.some((o) => o.value === d.cont_type) ? d.cont_type : '';
  const followType = FOLLOW_OPTIONS.some((o) => o.value === d.follow_type) ? d.follow_type : '';
  return {
    name: String(d.name || '').trim(),
    value: Math.max(0, parseInt(d.value, 10) || 0),
    match: d.match === 'fuzzy' ? 'fuzzy' : 'exact',
    every: Math.max(1, parseInt(d.every, 10) || 1),
    cooldown: Math.max(0, Number(d.cooldown) || 0),
    enabled: !!d.enabled,
    action_type: type,
    action_text: String(d.action_text || '').trim(),
    action_media: pickedMedia(type, d.action_audio, d.action_video, d.action_scene, d.orig_action_media, true),
    video_frame: d.video_frame,
    video_trans: d.video_trans,
    cont_type: contType,
    cont_text: String(d.cont_text || '').trim(),
    cont_media: pickedMedia(contType, d.cont_audio, d.cont_video, d.cont_scene, d.orig_cont_media, true),
    cont_video_frame: d.cont_video_frame,
    cont_video_trans: d.cont_video_trans,
    max_repeat: Math.max(1, Math.min(50, parseInt(d.max_repeat, 10) || 20)),
    follow_type: followType,
    follow_text: String(d.follow_text || '').trim(),
    follow_media: pickedMedia(followType, d.follow_audio, d.follow_video, '', d.orig_follow_media, false),
    follow_video_frame: d.follow_video_frame,
    follow_video_trans: d.follow_video_trans,
  };
}
function firstError() {
  const d = draft.value;
  if (!String(d.name || '').trim()) return '礼物名不能为空';
  const type = d.action_type;
  /* 停用的映射允许先空着：旧界面「新增映射 / 编辑基础信息」本来就是先建一条禁用映射，再回来配动作。 */
  if (d.enabled) {
    if (type === 'text' && !String(d.action_text || '').trim()) return '礼物动作是文本，请填写内容；停用时可以先留空';
    if (type === 'audio' && !d.action_audio) return '礼物动作是音频，请选择素材';
    if (type === 'video' && !d.action_video) return '礼物动作是视频，请选择素材';
    if (type === 'scene' && !d.action_scene) return '礼物动作是场景，请选择场景';
  }
  const contType = d.cont_type;
  if (contType === 'text' && !String(d.cont_text || '').trim()) return '连续动作是文本，请填写内容';
  if (contType === 'audio' && !d.cont_audio) return '连续动作是音频，请选择素材';
  if (contType === 'video' && !d.cont_video) return '连续动作是视频，请选择素材';
  if (contType === 'scene' && !d.cont_scene) return '连续动作是场景，请选择场景';
  const followType = d.follow_type;
  if (followType === 'text' && !String(d.follow_text || '').trim()) return '后续动作是文本，请填写内容';
  if (followType === 'audio' && !d.follow_audio) return '后续动作是音频，请选择素材';
  if (followType === 'video' && !d.follow_video) return '后续动作是视频，请选择素材';
  return '';
}
function requestSave() {
  if (props.saving) return;
  const err = firstError();
  if (err) { toast(err, 'warn'); return; }
  emit('save', buildPayload());
}

function clip(text, n) {
  const s = String(text || '').replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n) + '…' : s;
}
function firstLine(text) {
  return String(text || '').split('\n').find((line) => line.trim()) || '';
}
function mediaName(rel) {
  return String(rel || '').split(/[\\/]/).pop() || '';
}
function sceneLabel(ref) {
  const hit = sceneOpts.value.find((o) => o.value === ref);
  if (hit) return String(hit.label).replace(/^场景 · /, '');
  return String(ref || '').slice(6) || '未选场景';
}
const previewName = computed(() => String(draft.value.name || '').trim() || '礼物名待填');
const previewInitial = computed(() => previewName.value.slice(0, 1) || '礼');
const previewColor = computed(() => (props.gift && props.gift.color) || '#6c5ce7');
const previewIcon = computed(() => (props.gift && props.gift.icon) || '');
const everyText = computed(() => String(Math.max(1, parseInt(draft.value.every, 10) || 1)));
const cooldownText = computed(() => String(Math.max(0, Number(draft.value.cooldown) || 0)));
const actionPreview = computed(() => {
  const d = draft.value;
  if (d.action_type === 'scene') return '场景 · ' + sceneLabel(d.action_scene);
  if (d.action_type === 'audio') return d.action_audio ? '音频 · ' + mediaName(d.action_audio) : '音频（未选素材）';
  if (d.action_type === 'video') return d.action_video ? '视频 · ' + mediaName(d.action_video) : '视频（未选素材）';
  if (d.action_type === 'ai') {
    const s = clip(firstLine(d.action_text), 24);
    return s ? 'AI 即兴 · ' + s : 'AI 即兴 · 现场生成';
  }
  const s = clip(firstLine(d.action_text), 24);
  return s ? '文本 · ' + s : '文本（未填）';
});
const contPreview = computed(() => {
  const d = draft.value;
  if (!d.cont_type) return '未设置（连击仍按单次动作播）';
  if (d.cont_type === 'scene') return '场景 · ' + sceneLabel(d.cont_scene);
  if (d.cont_type === 'audio') return d.cont_audio ? '音频 · ' + mediaName(d.cont_audio) : '音频（未选素材）';
  if (d.cont_type === 'video') return d.cont_video ? '视频 · ' + mediaName(d.cont_video) : '视频（未选素材）';
  if (d.cont_type === 'ai') {
    const s = clip(firstLine(d.cont_text), 24);
    return s ? 'AI 即兴 · ' + s : 'AI 即兴 · 现场生成';
  }
  const s = clip(firstLine(d.cont_text), 24);
  return s ? '文本 · ' + s : '文本（未填）';
});
const followPreview = computed(() => {
  const d = draft.value;
  if (!d.follow_type) return '未设置（动作播完就结束）';
  if (d.follow_type === 'audio') return d.follow_audio ? '音频 · ' + mediaName(d.follow_audio) : '音频（未选素材）';
  if (d.follow_type === 'video') return d.follow_video ? '视频 · ' + mediaName(d.follow_video) : '视频（未选素材）';
  if (d.follow_type === 'ai') {
    const s = clip(firstLine(d.follow_text), 24);
    return s ? 'AI 即兴 · ' + s : 'AI 即兴 · 现场生成';
  }
  const s = clip(firstLine(d.follow_text), 24);
  return s ? '文本 · ' + s : '文本（未填）';
});
</script>

<template>
  <BcRuleDialog
    :open="open"
    :title="title"
    :sections="SECTIONS"
    :section="section"
    :help-text="HELP"
    :saving="saving"
    @update:section="section = $event"
    @close="$emit('close')"
    @reset="resetDraft"
    @save="requestSave"
  >
    <template v-if="section === 'basic'">
      <div class="insp-row">
        <span class="k">礼物名</span>
        <input v-model="draft.name" type="text" :readonly="!allowName" placeholder="和直播间显示一致" />
      </div>
      <div class="insp-row">
        <span class="k">钻值</span>
        <input v-model="draft.value" type="number" min="0" step="1" />
        <span class="hint">展示用</span>
      </div>
      <div class="insp-row">
        <span class="k">匹配方式</span>
        <select v-model="draft.match">
          <option value="exact">精确</option>
          <option value="fuzzy">模糊（包含）</option>
        </select>
      </div>
      <div class="insp-row">
        <span class="k">每 N 个触发</span>
        <input v-model="draft.every" type="number" min="1" step="1" />
        <span class="hint">1 = 每个都触发</span>
      </div>
      <div class="insp-row">
        <span class="k">冷却时间</span>
        <input v-model="draft.cooldown" type="number" min="0" step="1" />
        <span class="hint">秒 · 0 = 不限制</span>
      </div>
      <div class="insp-row">
        <span class="k">启用</span>
        <label class="chk"><input v-model="draft.enabled" type="checkbox" />按这条映射播报</label>
      </div>
      <p v-if="!allowName" class="insp-note">礼物名是这条映射的钥匙，不能改名；要换礼物请回列表点「＋ 新增映射」，旧的停用或删除。</p>
      <p class="insp-note">停用时允许先保存基础信息、动作以后再配；启用后保存时才会检查动作内容。冷却从播报成功开始算，「每 N 个触发」看收到礼物的个数。</p>
    </template>

    <template v-else-if="section === 'action'">
      <div class="insp-row">
        <span class="k">类型</span>
        <div class="bc-radios">
          <label v-for="o in ACTION_OPTIONS" :key="o.value" class="bc-radio" :class="{ on: draft.action_type === o.value }">
            <input v-model="draft.action_type" type="radio" name="gift-action-type" :value="o.value" />
            <i class="dot"></i><span class="lb">{{ o.label }}</span>
          </label>
        </div>
      </div>

      <template v-if="draft.action_type === 'text' || draft.action_type === 'ai'">
        <div class="insp-row col">
          <span class="k">{{ draft.action_type === 'ai' ? 'AI 提示词 / 参考话术' : '文本内容' }}</span>
          <textarea
            v-model="draft.action_text"
            rows="6"
            placeholder="支持 {用户名} {礼物名} {礼物数量}"
            spellcheck="false"
          ></textarea>
        </div>
        <p v-if="draft.action_type === 'ai'" class="insp-note">这里可以留空，播的时候实时生成一句；AI 不可用时按这段文本回退。支持 {用户名} {礼物名} {礼物数量} 占位符。</p>
        <p v-else class="insp-note">支持 {用户名} {礼物名} {礼物数量} 占位符；收到礼物时念这段。</p>
      </template>

      <template v-else-if="draft.action_type === 'audio'">
        <div class="insp-row">
          <span class="k">音频素材</span>
          <select v-model="draft.action_audio">
            <option v-for="o in audioOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('action_audio')">{{ uploadBusy && uploadTarget === 'action_audio' ? '上传中…' : '上传音频' }}</button>
        </div>
        <p class="insp-note">从素材库里选一条，或直接上传；命中后直接播这段音频。</p>
      </template>

      <template v-else-if="draft.action_type === 'video'">
        <div class="insp-row">
          <span class="k">视频素材</span>
          <select v-model="draft.action_video">
            <option v-for="o in videoOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('action_video')">{{ uploadBusy && uploadTarget === 'action_video' ? '上传中…' : '上传视频' }}</button>
        </div>
        <BcVideoLook v-model:frame="draft.video_frame" v-model:trans="draft.video_trans" />
        <p class="insp-note">从素材库里选一条或直接上传；命中后放进直播窗口。显示方式 / 转场只在这条动作的视频播放时生效，「跟随全局设置」用直播间顶栏「视频素材」那一档。</p>
      </template>

      <template v-else-if="draft.action_type === 'scene'">
        <div class="insp-row">
          <span class="k">场景</span>
          <select v-model="draft.action_scene">
            <option v-for="o in sceneOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
        </div>
        <p class="insp-note">命中后把直播画面切到这一场（场景在「直播间」里建）；这个动作不播声音。</p>
      </template>

      <p v-if="!draft.enabled" class="insp-note">这条映射现在是停用状态：动作可以先不填直接保存，等启用前再来补全。</p>
    </template>

    <template v-else-if="section === 'cont'">
      <p class="insp-note">只有配了连续动作、且一次收到多个同款礼物时，才会按颗数重复执行；没配的话连击 xN 也只执行一次普通动作。</p>
      <div class="insp-row">
        <span class="k">类型</span>
        <div class="bc-radios">
          <label v-for="o in CONT_OPTIONS" :key="o.value" class="bc-radio" :class="{ on: draft.cont_type === o.value }">
            <input v-model="draft.cont_type" type="radio" name="gift-cont-type" :value="o.value" />
            <i class="dot"></i><span class="lb">{{ o.label }}</span>
          </label>
        </div>
      </div>

      <template v-if="draft.cont_type === 'text' || draft.cont_type === 'ai'">
        <div class="insp-row col">
          <span class="k">{{ draft.cont_type === 'ai' ? '连续动作 AI 提示词' : '连续动作文本' }}</span>
          <textarea v-model="draft.cont_text" rows="5" placeholder="支持 {用户名} {礼物名} {礼物数量}" spellcheck="false"></textarea>
        </div>
      </template>
      <template v-else-if="draft.cont_type === 'audio'">
        <div class="insp-row">
          <span class="k">连续动作音频</span>
          <select v-model="draft.cont_audio">
            <option v-for="o in audioOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('cont_audio')">{{ uploadBusy && uploadTarget === 'cont_audio' ? '上传中…' : '上传音频' }}</button>
        </div>
      </template>
      <template v-else-if="draft.cont_type === 'video'">
        <div class="insp-row">
          <span class="k">连续动作视频</span>
          <select v-model="draft.cont_video">
            <option v-for="o in videoOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('cont_video')">{{ uploadBusy && uploadTarget === 'cont_video' ? '上传中…' : '上传视频' }}</button>
        </div>
        <BcVideoLook v-model:frame="draft.cont_video_frame" v-model:trans="draft.cont_video_trans" />
        <p class="insp-note">连续动作视频的显示方式 / 转场只在这条连续动作播放时生效，「跟随全局设置」用直播间顶栏「视频素材」那一档。</p>
      </template>
      <template v-else-if="draft.cont_type === 'scene'">
        <div class="insp-row">
          <span class="k">连续动作场景</span>
          <select v-model="draft.cont_scene">
            <option v-for="o in sceneOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
        </div>
      </template>

      <div class="insp-row">
        <span class="k">最大连击</span>
        <input v-model="draft.max_repeat" type="number" min="1" max="50" step="1" />
        <span class="hint">次（1~50，默认 20）</span>
      </div>
      <p class="insp-note">连击最多按这里配置的次数执行（x99 最多也只播这么多次）；这个上限同时约束「连续动作 + 后续动作」的合成。</p>
    </template>

    <template v-else>
      <p class="insp-note">后续动作接在动作后面：连击时是接在连续动作后面。同类型会合成一份再播（视频 / 音频真的拼成一个文件），类型不同就先播动作再播它。</p>
      <div class="insp-row">
        <span class="k">类型</span>
        <div class="bc-radios">
          <label v-for="o in FOLLOW_OPTIONS" :key="o.value" class="bc-radio" :class="{ on: draft.follow_type === o.value }">
            <input v-model="draft.follow_type" type="radio" name="gift-follow-type" :value="o.value" />
            <i class="dot"></i><span class="lb">{{ o.label }}</span>
          </label>
        </div>
      </div>

      <template v-if="draft.follow_type === 'text' || draft.follow_type === 'ai'">
        <div class="insp-row col">
          <span class="k">{{ draft.follow_type === 'ai' ? '后续动作 AI 提示词' : '后续动作文本' }}</span>
          <textarea v-model="draft.follow_text" rows="5" placeholder="支持 {用户名} {礼物名} {礼物数量}" spellcheck="false"></textarea>
        </div>
      </template>
      <template v-else-if="draft.follow_type === 'audio'">
        <div class="insp-row">
          <span class="k">后续动作音频</span>
          <select v-model="draft.follow_audio">
            <option v-for="o in audioOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('follow_audio')">{{ uploadBusy && uploadTarget === 'follow_audio' ? '上传中…' : '上传音频' }}</button>
        </div>
      </template>
      <template v-else-if="draft.follow_type === 'video'">
        <div class="insp-row">
          <span class="k">后续动作视频</span>
          <select v-model="draft.follow_video">
            <option v-for="o in videoOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('follow_video')">{{ uploadBusy && uploadTarget === 'follow_video' ? '上传中…' : '上传视频' }}</button>
        </div>
        <BcVideoLook v-model:frame="draft.follow_video_frame" v-model:trans="draft.follow_video_trans" />
        <p v-if="draft.action_type === 'video' || draft.cont_type === 'video'" class="insp-note">后续动作和视频动作同类型时会合成一个视频，显示方式 / 转场沿用「动作」（连击时是「连续动作」）里的设置；只有后续动作单独播放时才用这里的设置。</p>
        <p v-else class="insp-note">后续动作的视频显示方式 / 转场只在这段后续视频单独播放时生效，「跟随全局设置」用直播间顶栏「视频素材」那一档。</p>
      </template>
      <p class="insp-note">后续动作不设置就只播动作。AI 即兴不参与合成：先播动作，等 AI 播报成功入队后再接后续动作。</p>
    </template>

    <input ref="fileEl" type="file" hidden @change="onFile" />

    <template #side>
      <div class="bc-prev">
        <div class="bc-prev-top">
          <span>触发预览</span>
          <span class="bc-prev-badge" :class="{ off: !draft.enabled }">{{ draft.enabled ? '已启用' : '已停用' }}</span>
        </div>
        <div class="bc-prev-gift">
          <span class="bc-prev-ico" :style="{ background: previewColor }">
            <img v-if="previewIcon" :src="previewIcon" :alt="previewName" />
            <template v-else>{{ previewInitial }}</template>
          </span>
          <span class="bc-prev-gift-text">
            <span class="bc-prev-name">{{ previewName }}</span>
            <span class="bc-prev-sub">{{ Number(draft.value) || 0 }} 钻 · {{ draft.match === 'fuzzy' ? '模糊匹配' : '精确匹配' }}</span>
          </span>
        </div>
        <div class="bc-prev-flow">
          <div class="bc-prev-step">
            <span class="n">1</span>
            <span class="tx"><span class="lbl">收到礼物</span><span class="val">{{ actionPreview }}</span></span>
          </div>
          <div class="bc-prev-step" :class="{ off: !draft.cont_type }">
            <span class="n">2</span>
            <span class="tx"><span class="lbl">连击（数量 &gt; 1）</span><span class="val">{{ contPreview }}</span></span>
          </div>
          <div class="bc-prev-step" :class="{ off: !draft.follow_type }">
            <span class="n">3</span>
            <span class="tx"><span class="lbl">紧接着</span><span class="val">{{ followPreview }}</span></span>
          </div>
        </div>
      </div>
      <p class="cam-prev-info">每 {{ everyText }} 个触发一次 · 冷却 {{ cooldownText }} 秒 · {{ draft.enabled ? '启用中' : '已停用' }}</p>
      <p class="cam-prev-tip">连击只有配了连续动作才会按颗数重复，最多 {{ maxRepeatText }} 次；动作后面接后续动作。点「保存」才写入配置。</p>
    </template>
  </BcRuleDialog>
</template>
