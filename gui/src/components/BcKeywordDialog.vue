<script setup>
/* 关键词设置弹窗（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）。
 *
 * 壳子是 BcRuleDialog（和 MtVideoDialog 同一张 880×620 分节弹窗）：基础设置 / 动作 / 连续动作，
 * 右侧是实时「触发预览」，底栏恢复默认 / 取消 / 保存。
 * 这里只改本地草稿；「保存」把整条规则交给 BcKeywords.vue 的 saveRule() 落盘，取消 / × / Esc 不写任何东西。
 * 素材下拉会在打开时用 /api/media/files 刷新，当前值不在列表里也会补成一个「素材不存在」选项，不会看着像丢了。 */
import { computed, ref, watch } from 'vue';
import BcRuleDialog from './BcRuleDialog.vue';
import BcVideoLook from './BcVideoLook.vue';
import { api } from '../lib/http.js';
import { state, toast } from '../lib/store.js';

const SECTIONS = [
  { key: 'basic', label: '基础设置' },
  { key: 'action', label: '动作' },
  { key: 'cont', label: '连续动作' },
];
const DEFAULT_MODES = { contains: '包含', exact: '全匹配', regex: '正则表达式' };
const TYPE_OPTIONS = [
  { value: 'text', label: '文本' },
  { value: 'voice', label: '语音' },
  { value: 'video', label: '视频' },
  { value: 'ai', label: 'AI 即兴' },
];
const CONT_OPTIONS = [
  { value: '', label: '不设置' },
  { value: 'text', label: '文本' },
  { value: 'audio', label: '音频' },
  { value: 'video', label: '视频' },
  { value: 'ai', label: 'AI 即兴' },
];
const HELP = '真生效：关键词与匹配模式、冷却时间、启用状态、动作类型与内容（文本 / 语音 / 视频 / AI 即兴）、连续动作。'
  + '动作是视频时，显示方式与转场方式也按分节里选的来；'
  + 'AI 即兴在没有可用模型时回退到上面填写的文本；连续动作是同一观众连续命中时从第 2 条起使用。'
  + '点「保存」才写入，取消 / × / Esc 都不保存。';
const UPLOAD_KIND = { voice: 'audio', video: 'video', cont_audio: 'audio', cont_video: 'video' };

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '' },
  initial: { type: Object, default: null },
  initialSection: { type: String, default: 'basic' },
  saving: { type: Boolean, default: false },
});
const emit = defineEmits(['close', 'save']);

const section = ref('basic');
const modes = computed(() => (state.meta && state.meta.keywordModes) || DEFAULT_MODES);

function emptyDraft() {
  return {
    keyword: '',
    mode: 'contains',
    cooldown: 5,
    enabled: true,
    type: 'text',
    text: '',
    voice: '',
    video: '',
    video_frame: '',
    video_trans: 'none',
    cont_kind: '',
    cont_text: '',
    cont_audio: '',
    cont_video: '',
    cont_video_frame: '',
    cont_video_trans: 'none',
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

function emptyMediaOptions(kind) {
  return [{ value: '', label: kind === 'video' ? '（还没选视频，点右边上传）' : '（还没选音频，点右边上传）' }];
}
function ensureOption(options, value, isVideo) {
  const cur = String(value || '');
  if (!cur || options.some((o) => o.value === cur)) return;
  options.push({ value: cur, label: (isVideo ? '视频 · ' : '音频 · ') + cur + '（素材不存在）' });
}
function seedOptions() {
  const a = emptyMediaOptions('audio');
  const v = emptyMediaOptions('video');
  ensureOption(a, draft.value.voice, false);
  ensureOption(v, draft.value.video, true);
  ensureOption(a, draft.value.cont_audio, false);
  ensureOption(v, draft.value.cont_video, true);
  audioOpts.value = a;
  videoOpts.value = v;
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
  ensureOption(a, draft.value.voice, false);
  ensureOption(v, draft.value.video, true);
  ensureOption(a, draft.value.cont_audio, false);
  ensureOption(v, draft.value.cont_video, true);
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
  seedOptions();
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
  const keyword = draft.value.keyword;
  draft.value = { ...emptyDraft(), keyword };
  toast('已恢复默认（关键词没动）；点保存才会生效', 'ok');
}
function buildPayload() {
  return {
    keyword: draft.value.keyword,
    mode: draft.value.mode || 'contains',
    cooldown: draft.value.cooldown,
    enabled: !!draft.value.enabled,
    type: draft.value.type,
    text: draft.value.text,
    voice: draft.value.voice,
    video: draft.value.video,
    video_frame: draft.value.video_frame,
    video_trans: draft.value.video_trans,
    cont_kind: draft.value.cont_kind,
    cont_text: draft.value.cont_text,
    cont_audio: draft.value.cont_audio,
    cont_video: draft.value.cont_video,
    cont_video_frame: draft.value.cont_video_frame,
    cont_video_trans: draft.value.cont_video_trans,
  };
}
function requestSave() {
  if (props.saving) return;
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
const keywordText = computed(() => String(draft.value.keyword || '').trim() || '（还没填关键词）');
const modeText = computed(() => modes.value[draft.value.mode] || draft.value.mode || '包含');
const cooldownText = computed(() => String(Math.max(0, Math.round(Number(draft.value.cooldown) || 0))));
const actionPreview = computed(() => {
  const d = draft.value;
  if (d.type === 'ai') {
    const s = clip(firstLine(d.text), 24);
    return s ? 'AI 即兴 · ' + s : 'AI 即兴 · 现场生成';
  }
  if (d.type === 'text') {
    const s = clip(firstLine(d.text), 24);
    return s ? '文本 · ' + s : '文本（未填）';
  }
  if (d.type === 'voice') return d.voice ? '语音 · ' + mediaName(d.voice) : '语音（未选素材）';
  return d.video ? '视频 · ' + mediaName(d.video) : '视频（未选素材）';
});
const contPreview = computed(() => {
  const d = draft.value;
  if (!d.cont_kind) return '未设置（连续命中仍用普通动作）';
  if (d.cont_kind === 'ai') {
    const s = clip(firstLine(d.cont_text), 24);
    return s ? 'AI 即兴 · ' + s : 'AI 即兴 · 现场生成';
  }
  if (d.cont_kind === 'text') {
    const s = clip(firstLine(d.cont_text), 24);
    return s ? '文本 · ' + s : '文本（未填）';
  }
  if (d.cont_kind === 'audio') return d.cont_audio ? '音频 · ' + mediaName(d.cont_audio) : '音频（未选素材）';
  return d.cont_video ? '视频 · ' + mediaName(d.cont_video) : '视频（未选素材）';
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
        <span class="k">关键词</span>
        <input v-model="draft.keyword" type="text" placeholder="弹幕里出现这个词就触发" />
      </div>
      <div class="insp-row">
        <span class="k">匹配模式</span>
        <select v-model="draft.mode">
          <option v-for="(label, key) in modes" :key="key" :value="key">{{ label }}</option>
        </select>
      </div>
      <div class="insp-row">
        <span class="k">冷却时间</span>
        <input v-model.number="draft.cooldown" type="number" min="0" step="1" />
        <span class="hint">秒 · 0 = 不限制</span>
      </div>
      <div class="insp-row">
        <span class="k">启用</span>
        <label class="chk"><input v-model="draft.enabled" type="checkbox" />命中后按这条规则回复</label>
      </div>
      <p class="insp-note">匹配模式决定弹幕怎么算命中；冷却时间从播报成功开始算，同一用户在这段时间里再命中就跳过。页面顶部的全局冷却和插队开关仍然生效。</p>
    </template>

    <template v-else-if="section === 'action'">
      <div class="insp-row">
        <span class="k">类型</span>
        <div class="bc-radios">
          <label v-for="o in TYPE_OPTIONS" :key="o.value" class="bc-radio" :class="{ on: draft.type === o.value }">
            <input v-model="draft.type" type="radio" name="kw-action-type" :value="o.value" />
            <i class="dot"></i><span class="lb">{{ o.label }}</span>
          </label>
        </div>
      </div>
      <p class="insp-note">文本 = 念你写的话（走 TTS）；语音 = 直接播上传的音频；视频 = 把画面放进绿幕窗口；AI 即兴 = 按弹幕实时生成一句。</p>

      <template v-if="draft.type === 'text' || draft.type === 'ai'">
        <div class="insp-row col">
          <span class="k">{{ draft.type === 'ai' ? 'AI 提示词 / 参考话术' : '回复文本' }}</span>
          <textarea
            v-model="draft.text"
            rows="7"
            :placeholder="draft.type === 'ai' ? '可留空；也可以写提示词、参考话术或固定片段' : '每行一条，命中时随机挑一条念'"
            spellcheck="false"
          ></textarea>
        </div>
        <p v-if="draft.type === 'ai'" class="insp-note">按弹幕现场生成一句；这里可以留空，AI 不可用时回退到这段文本。</p>
        <p v-else class="insp-note">每行一条，命中时随机挑一条念。</p>
      </template>

      <template v-else-if="draft.type === 'voice'">
        <div class="insp-row">
          <span class="k">语音素材</span>
          <select v-model="draft.voice">
            <option v-for="o in audioOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('voice')">{{ uploadBusy && uploadTarget === 'voice' ? '上传中…' : '上传语音' }}</button>
        </div>
        <p class="insp-note">命中直接播这段音频。换音频就点「上传语音」，传完自动选中。</p>
      </template>

      <template v-else>
        <div class="insp-row">
          <span class="k">视频素材</span>
          <select v-model="draft.video">
            <option v-for="o in videoOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('video')">{{ uploadBusy && uploadTarget === 'video' ? '上传中…' : '上传视频' }}</button>
        </div>
        <BcVideoLook v-model:frame="draft.video_frame" v-model:trans="draft.video_trans" />
        <p class="insp-note">显示方式 / 转场只在这条关键词的视频动作播放时生效；「跟随全局设置」用直播间顶栏「视频素材」那一档。转场是窗口当前画面切到这段视频时的入场效果。</p>
      </template>
    </template>

    <template v-else>
      <div class="insp-row">
        <span class="k">类型</span>
        <div class="bc-radios">
          <label v-for="o in CONT_OPTIONS" :key="o.value" class="bc-radio" :class="{ on: draft.cont_kind === o.value }">
            <input v-model="draft.cont_kind" type="radio" name="kw-cont-type" :value="o.value" />
            <i class="dot"></i><span class="lb">{{ o.label }}</span>
          </label>
        </div>
      </div>
      <p class="insp-note">连着几条弹幕都是这个关键词（中间没人发别的）时，第 2 条起改播这套动作；一旦有人发别的就重新算。不设置就还是用普通动作。</p>

      <template v-if="draft.cont_kind === 'text' || draft.cont_kind === 'ai'">
        <div class="insp-row col">
          <span class="k">{{ draft.cont_kind === 'ai' ? '连续动作 AI 提示词' : '连续动作文本' }}</span>
          <textarea v-model="draft.cont_text" rows="5" placeholder="每行一条，命中时随机挑一条" spellcheck="false"></textarea>
        </div>
      </template>
      <template v-else-if="draft.cont_kind === 'audio'">
        <div class="insp-row">
          <span class="k">连续动作音频</span>
          <select v-model="draft.cont_audio">
            <option v-for="o in audioOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('cont_audio')">{{ uploadBusy && uploadTarget === 'cont_audio' ? '上传中…' : '上传音频' }}</button>
        </div>
      </template>
      <template v-else-if="draft.cont_kind === 'video'">
        <div class="insp-row">
          <span class="k">连续动作视频</span>
          <select v-model="draft.cont_video">
            <option v-for="o in videoOpts" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <button class="mini" type="button" :disabled="uploadBusy" @click="pickMedia('cont_video')">{{ uploadBusy && uploadTarget === 'cont_video' ? '上传中…' : '上传视频' }}</button>
        </div>
        <BcVideoLook v-model:frame="draft.cont_video_frame" v-model:trans="draft.cont_video_trans" />
        <p class="insp-note">连续动作视频的显示方式 / 转场只在这条连续动作播放时生效；「跟随全局设置」用直播间顶栏「视频素材」那一档。</p>
      </template>
      <p v-if="draft.cont_kind === 'ai'" class="insp-note">连续命中时也能留空，AI 会按弹幕现场生成；填了文字就作为提示词 / 参考话术。</p>
    </template>

    <input ref="fileEl" type="file" hidden @change="onFile" />

    <template #side>
      <div class="bc-prev">
        <div class="bc-prev-top">
          <span>触发预览</span>
          <span class="bc-prev-badge" :class="{ off: !draft.enabled }">{{ draft.enabled ? '已启用' : '已停用' }}</span>
        </div>
        <div class="bc-prev-kw">{{ keywordText }}</div>
        <div class="bc-prev-sub">{{ modeText }} · 冷却 {{ cooldownText }} 秒</div>
        <div class="bc-prev-flow">
          <div class="bc-prev-step">
            <span class="n">1</span>
            <span class="tx"><span class="lbl">命中时</span><span class="val">{{ actionPreview }}</span></span>
          </div>
          <div class="bc-prev-step" :class="{ off: !draft.cont_kind }">
            <span class="n">2</span>
            <span class="tx"><span class="lbl">连续第 2 次起</span><span class="val">{{ contPreview }}</span></span>
          </div>
        </div>
      </div>
      <p class="cam-prev-info">{{ draft.enabled ? '启用中' : '已停用' }} · {{ modeText }} · 冷却 {{ cooldownText }} 秒</p>
      <p class="cam-prev-tip">这里按左栏当前填写实时预览；点「保存」才写入关键词库和配置，「取消」不保存。</p>
    </template>
  </BcRuleDialog>
</template>
