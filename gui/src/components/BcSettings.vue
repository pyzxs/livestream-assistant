<template>
  <div class="subpage page active" id="bc-settings">
    <div class="cols bc-cols" style="flex:1;min-height:0">
      <!-- 四类播报的页签（上面开关 + 间隔，下面一行一条的文本域）+ 关键词回复 -->
      <div class="col grow" style="width:100%">
        <div class="bc-mid-stack">
          <AiFilterRules />
          <div class="panel card-rotator-list" style="display:flex; flex-direction:column; min-height:0">
            <!-- 2026-12 用户：四个页签移到左侧；标题行只留当前项 + 条数 + 折叠 -->
            <div class="bc-rotator-head">
              <span class="bc-rotator-title"><UiIcon :name="tabMeta.icon" /><b>{{ tabTitle }}</b></span>
              <span class="grow"></span>
              <span class="hint">{{ tabCount }} 条</span>
              <button class="btn small icon-only bc-fold" type="button" :title="cardFolded ? '展开播报内容' : '收起播报内容'" :aria-label="cardFolded ? '展开播报内容' : '收起播报内容'" @click="cardFolded = !cardFolded">
                <UiIcon :name="cardFolded ? 'chevron-down' : 'chevron-up'" />
              </button>
            </div>
            <div v-show="!cardFolded" class="bc-rotator-body bc-fold-body">
              <div class="bc-tabs bc-side">
                <button v-for="t in TABS" :key="t.key" type="button" class="bc-tab" :class="{ active: tab === t.key }" @click="switchTab(t.key)">
                  <UiIcon :name="t.icon" />
                  <span>{{ t.label }}</span>
                </button>
              </div>
              <div class="bc-main">
                <div class="bc-tab-ops">
                  <label class="switch" :title="'打开后 ' + tabMeta.label + ' 这类事件才播报'">
                    <input type="checkbox" :checked="tabEnabled" @change="setTabEnabled($event.target.checked)" /><span class="track"></span>启用{{ tabMeta.label }}
                  </label>
                  <span class="hint">最小间隔</span>
                  <NumInput class="bc-num" :model-value="intervalOf('min_interval')" :step="1" :min="0" integer title="最小间隔（秒）" @update:model-value="setNum(intervalPath('min_interval'), $event)" />
                  <span class="hint">秒 · 最大间隔</span>
                  <NumInput class="bc-num" :model-value="intervalOf('max_interval')" :step="1" :min="0" integer title="最大间隔（秒）" @update:model-value="setNum(intervalPath('max_interval'), $event)" />
                  <span class="hint">秒（填 0 = 不限）</span>
                </div>
                <!-- 2026-12-05 用户：进场 / 关注 / 点赞 / 随机插播 也要像关键词回复一样能选 文本 / 音频 / 视频 -->
                <div class="bc-type-row">
                  <span class="hint">类型</span>
                  <div class="bc-types">
                    <button v-for="t in TYPES" :key="t.key" type="button" class="bc-type" :class="{ active: tabType === t.key }" @click="setTabType(t.key)">{{ t.label }}</button>
                  </div>
                </div>
                <div class="hint">{{ tabHint }}</div>
                <textarea v-if="tabType === 'text' || tabType === 'ai'" :value="tabText" class="bc-text bc-tab-text" :placeholder="tabType === 'ai' ? '每行一条 AI 提示词 / 参考话术，可留空（播的时候实时生成一句）' : tabMeta.placeholder"
                  @input="onTabInput" @focus="onTabFocus" @blur="onTabBlur"></textarea>
                <div v-else class="bc-media-row">
                  <select :value="tabMedia" title="从素材库里选，或点右边上传新的" @change="setTabMedia($event.target.value)">
                    <option v-for="o in mediaOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
                  </select>
                  <button class="btn small" :disabled="uploading" @click="pickMedia">{{ tabType === 'video' ? '上传视频' : '上传音频' }}</button>
                  <input ref="mediaInput" type="file" style="display:none"
                    :accept="tabType === 'video' ? '.mp4,.mov,.mkv,.avi,.webm,.flv' : '.mp3,.wav,.m4a,.flac,.ogg'"
                    @change="onMediaUpload" />
                </div>
              </div>
            </div>
          </div>

          <!-- 关键词回复 2026-11-27 按用户要求放到「随机插播列表」下面（原来是整页底部通栏） -->
          <BcKeywords />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 播报设置：播报库文件管理 + 随机插播/播报间隔 + 事件播报模板 + 关键词回复 + 播放器。
 * 2026-12 按用户要求：原来独立的「关键词回复」子页签并进来（BcKeywords.vue 现在只是一块面板），
 * 素材库（一条 AudioReplyLibrary + media）2026-12 也按用户要求下线了：关键词规则改成在弹窗里选类型
 * （文本 / 语音 / 视频）并当场上传素材，播报设置页不再单独维护一张素材表。
 * 原来那块「播报总开关」（开始/停止播报）已按用户要求去掉——顶栏和中控台都有同一个开关。
 * 「播放器」（BcPlayer.vue）后来按用户要求从这一页搬到了「数字人」页（画面和数字人共用绿幕，
 * 放一起改才不会两边尺寸 / 背景对不上）；配置仍是 cfg.video_sync.*。
 * 与旧前端 page-broadcast / bc-settings 一一对应（app.js: loadLibrary('broadcast')、initBroadcastPage、renderBcFiles、saveBcContent）。 */
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { modal, saveState as saveBar, state, toast } from '../lib/store.js';
import AiFilterRules from './AiFilterRules.vue';
import { clampNum, getPath, setPath } from '../lib/util.js';
import BcKeywords from './BcKeywords.vue';
import NumInput from './NumInput.vue';
import UiIcon from './UiIcon.vue';



/* 2026-11-29 用户：进场 / 关注 / 点赞 / 随机插播 四类播报收成一个带页签的面板。
 * 上面是这一类自己的开关和间隔，下面是「一行一条」的文本域。
 * 文案写进 cfg.templates.enter / follow / fansclub / like / timer（进场播的是 enter，welcome 那份是旧版遗留）；
 * 间隔仍用 cfg.broadcast.<key>.*；开关写 broadcast.welcome_enabled / follow_enabled / fansclub_enabled / like_enabled / random_insert_enabled。
 * 2026-12-05 用户：这几类也要像关键词回复一样选播报类型（文本 / 音频 / 视频 / AI 即兴）——
 * 类型写 cfg.templates.<tpl>_type，素材写 cfg.templates.<tpl>_media（相对 data 的路径）。
 * 文本列表始终保留：切成音频 / 视频 / AI 只是换播法，素材丢了后端会自动回退文本。 */
const TABS = [
  {
    key: 'welcome', label: '进场', icon: 'enter', tpl: 'enter', interval: 'welcome', enable: 'welcome_enabled',
    hint: '新观众进直播间时从下面随机播一条；列表清空时由 AI 现写一句。可用变量：{用户名} {在线人数} {当前时间}。',
    placeholder: '每行一条进场播报，例如：{用户名}来了。',
  },
  {
    key: 'follow', label: '关注', icon: 'heart', tpl: 'follow', interval: 'follow', enable: 'follow_enabled',
    hint: '有人关注直播间时从下面随机播一条；可用变量：{用户名} {在线人数}。',
    placeholder: '每行一条关注播报，例如：感谢{用户名}的关注。',
  },
  {
    key: 'fansclub', label: '粉丝团', icon: 'star', tpl: 'fansclub', interval: 'fansclub', enable: 'fansclub_enabled',
    hint: '有人点亮 / 续费粉丝团时从下面随机播一条；列表清空时由 AI 现写一句。可用变量：{用户名} {在线人数}。',
    placeholder: '每行一条粉丝团播报，例如：感谢{用户名}点亮粉丝团。',
  },
  {
    key: 'like', label: '点赞', icon: 'thumb', tpl: 'like', interval: 'like', enable: 'like_enabled',
    hint: '有人点赞时从下面随机播一条；可用变量：{用户名} {在线人数}。',
    placeholder: '每行一条点赞播报，例如：谢谢{用户名}的点赞。',
  },
  {
    key: 'timer', label: '随机插播', icon: 'shuffle', tpl: 'timer', interval: 'timer', enable: 'random_insert_enabled',
    hint: '按上面的间隔随机挑一条插播；可用变量：{用户名} {当前时间} {在线人数} {当前星期} {年月日} {下个整点}。',
    placeholder: '每行一条随机插播内容，例如：家人们，现在是{当前时间}，整点福利到了。',
  },
];
const tab = ref('welcome');
/* 卡片折叠（2026-12 用户：「1 条」后面加图标，能收起 / 展开播报内容）；记在 localStorage */
function readCardFolded() {
  try { return localStorage.getItem('livestream.bcFolded') === '1'; } catch (err) { return false; }
}
const cardFolded = ref(readCardFolded());
watch(cardFolded, (value) => {
  try { localStorage.setItem('livestream.bcFolded', value ? '1' : '0'); } catch (err) { /* 隐私模式忽略 */ }
});
const tabMeta = computed(() => TABS.find((t) => t.key === tab.value) || TABS[0]);
const tabTitle = computed(() => tabMeta.value.label + (tabMeta.value.key === 'timer' ? '' : '播报'));
/* 这一类的播报类型：文本 / 音频 / 视频（2026-12-05）。没有这两个字段的老配置默认文本。 */
const TYPES = [
  { key: 'text', label: '文本' },
  { key: 'audio', label: '音频' },
  { key: 'video', label: '视频' },
  { key: 'ai', label: 'AI 即兴' },
];
const tabType = computed(() => {
  const v = String(getPath(state.cfg, 'templates.' + tabMeta.value.tpl + '_type') || 'text').trim();
  return v === 'audio' || v === 'video' || v === 'ai' ? v : 'text';
});
const tabMedia = computed(() => String(getPath(state.cfg, 'templates.' + tabMeta.value.tpl + '_media') || ''));
const tabHint = computed(() => {
  if (tabType.value === 'text') return tabMeta.value.hint;
  if (tabType.value === 'ai') return 'AI 即兴：把下面文本列表当提示词 / 参考话术，事件触发时实时生成一句；AI 不可用时自动回退列表文案。可用变量：{用户名} {在线人数} {当前时间}。';
  return tabType.value === 'video'
    ? '直接放这段视频（和关键词回复的视频一样进绿幕窗口）；下面「文本」里的列表仍保留，素材丢失或视频窗口没开时自动回退文本。'
    : '直接播这段音频，不再走语音合成；下面「文本」里的列表仍保留，素材丢了自动回退文本。';
});

function setTabType(kind) {
  if (!state.cfg) return;
  const next = ['audio', 'video', 'ai'].includes(kind) ? kind : 'text';
  if (next === tabType.value) return;
  /* 切走前先把文本域里的草稿收进配置，别让刚敲的字丢掉 */
  stopTabCommitTimer();
  commitTabDraft();
  setPath(state.cfg, 'templates.' + tabMeta.value.tpl + '_type', next);
}

function setTabMedia(rel) {
  if (!state.cfg) return;
  setPath(state.cfg, 'templates.' + tabMeta.value.tpl + '_media', String(rel || ''));
}

/* 素材下拉：从 /media/files 里只列同类（音频或视频），当前值不在列表里也要带上，免得看着像丢了 */
const mediaFiles = ref([]);
const mediaOptions = computed(() => {
  const isVideo = tabType.value === 'video';
  const cur = tabMedia.value;
  const out = [{
    value: '',
    label: isVideo ? '（还没选视频，点右边「上传视频」）' : '（还没选音频，点右边「上传音频」）',
  }];
  (mediaFiles.value || []).forEach((f) => {
    if ((f.kind === 'video') !== isVideo) return;
    out.push({ value: f.rel, label: (isVideo ? '视频 · ' : '音频 · ') + f.rel });
  });
  if (cur && !out.some((o) => o.value === cur)) {
    out.push({ value: cur, label: (isVideo ? '视频 · ' : '音频 · ') + cur + '（素材不存在）' });
  }
  return out;
});

async function loadMediaFiles() {
  try {
    const r = await api('GET', '/media/files');
    mediaFiles.value = r.files || [];
  } catch (err) {
    mediaFiles.value = [];
  }
}

/* 上传：和弹窗里的素材字段一样走 /media/upload（原始字节 + name 查询参数），传完自动选中 */
const mediaInput = ref(null);
const uploading = ref(false);

function pickMedia() {
  if (uploading.value) return;
  const el = mediaInput.value;
  if (!el) return;
  el.value = '';
  el.click();
}

async function onMediaUpload(ev) {
  const input = ev && ev.target ? ev.target : mediaInput.value;
  const file = input && input.files ? input.files[0] : null;
  if (input) input.value = '';
  if (!file) return;
  const tpl = tabMeta.value.tpl;
  const kind = tabType.value;
  uploading.value = true;
  try {
    const res = await fetch('/api/media/upload?name=' + encodeURIComponent(file.name), { method: 'POST', body: file });
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) throw new Error((data && (data.detail || data.error)) || ('HTTP ' + res.status));
    const rel = data && data.rel ? String(data.rel) : '';
    if (!rel) throw new Error('服务器没有返回素材路径');
    if (!mediaFiles.value.some((f) => f.rel === rel)) mediaFiles.value.push({ rel, kind });
    if (state.cfg) setPath(state.cfg, 'templates.' + tpl + '_media', rel);
    toast('已上传：' + rel, 'ok');
  } catch (err) {
    toast('上传失败：' + err.message, 'err');
  } finally {
    uploading.value = false;
  }
}
const tabLines = computed(() => {
  const arr = getPath(state.cfg, 'templates.' + tabMeta.value.tpl);
  return Array.isArray(arr) ? arr : [];
});
/* 文本域用「本地草稿」，不能直接把 v-model 绑在「配置里的行数组」上：
 * 2026-11-29 用户现场——光标停在第一句末尾按回车不能换行。原因是 setter 每敲一个键就把
 * 文本 split 成行 + trim + 去空行，回车产生的空行立刻被吃掉，getter 又把文本域打回原样。
 * 现在输入只写草稿（空行保留），失焦 / 切页签 / 离开页面再把这些非空行写回配置；
 * 配置里的行数组仍然只存有效内容，播报侧不用改。 */
const tabDraft = ref('');
const tabEditing = ref(false);
let tabCommitTimer = null;

function linesOf(value) {
  return String(value || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

const tabText = computed(() => (tabEditing.value ? tabDraft.value : tabLines.value.join('\n')));
/* 条数：文本态是配置里的有效行数；音频 / 视频态是「这一条素材」（没选素材算 0） */
const tabCount = computed(() => {
  if (tabEditing.value) return linesOf(tabDraft.value).length;
  if (tabType.value === 'audio' || tabType.value === 'video') return tabMedia.value ? 1 : 0;
  return tabLines.value.length;
});

function onTabFocus() {
  tabDraft.value = tabLines.value.join('\n');
  tabEditing.value = true;
}

function onTabInput(ev) {
  tabDraft.value = ev && ev.target ? ev.target.value : '';
  /* 停顿 800ms 先落一次配置（相当于旧版「边打边存」），窗口被直接关掉也不丢最后一句；
     显示仍走草稿，回写结果不会把刚敲的空行冲掉。 */
  if (tabCommitTimer) clearTimeout(tabCommitTimer);
  tabCommitTimer = setTimeout(() => {
    tabCommitTimer = null;
    commitTabDraft(false);
  }, 800);
}

function stopTabCommitTimer() {
  if (!tabCommitTimer) return;
  clearTimeout(tabCommitTimer);
  tabCommitTimer = null;
}

function onTabBlur() {
  stopTabCommitTimer();
  commitTabDraft();
}

/* 把草稿收成「一行一条」写回 cfg；没改就不写，免得每次点一下文本框都触发一次自动保存。
 * endEditing=false 是输入停顿时的中途落盘：人还在文本框里，草稿继续负责显示。 */
function commitTabDraft(endEditing = true) {
  if (!tabEditing.value) return;
  if (endEditing) tabEditing.value = false;
  if (!state.cfg) return;
  const next = linesOf(tabDraft.value);
  const current = tabLines.value;
  if (next.length === current.length && next.every((line, i) => line === current[i])) return;
  if (!state.cfg.templates) state.cfg.templates = {};
  state.cfg.templates[tabMeta.value.tpl] = next;
}

/* 切页签前先用旧页签的 tabMeta 收尾，再换（页签按钮点击时 blur 通常已经先提交过一次） */
function switchTab(key) {
  if (key === tab.value) return;
  stopTabCommitTimer();
  commitTabDraft();
  tab.value = key;
  tabEditing.value = false;
  tabDraft.value = '';
}
const tabEnabled = computed(() => !!getPath(state.cfg, 'broadcast.' + tabMeta.value.enable));
function setTabEnabled(on) {
  setPath(state.cfg, 'broadcast.' + tabMeta.value.enable, !!on);
}
function intervalPath(field) {
  return 'broadcast.' + tabMeta.value.interval + '.' + field;
}
function intervalOf(field) {
  const v = getPath(state.cfg, intervalPath(field));
  return v === undefined ? '' : v;
}

const files = ref([]);
const current = ref('');
const text = ref('');
/* 播报内容的保存状态借底栏右侧那一格显示（模板里不再有徽标）：
   文件名 / 条数这些信息看面板标题，状态只写「未保存 / 已保存 / 失败」。 */
const dirty = ref(false);
let saveTimer = null;


/* ───── 播报库文件 ───── */
async function loadLibrary() {
  try {
    const r = await api('GET', '/library/broadcast');
    files.value = r.files || [];
  } catch (err) {
    files.value = [];
    toast('读取素材失败：' + err.message, 'err');
  }
  if (files.value.length && !files.value.some((f) => f.name === current.value)) {
    current.value = files.value[0].name;
    dirty.value = false;
    fill(files.value[0]);
    return;
  }
  const cur = files.value.find((f) => f.name === current.value);
  if (cur && !dirty.value) fill(cur);
}

function fill(file) {
  text.value = file.text || '';
  saveBar.note = '';
  dirty.value = false;
}

function selectFile(file) {
  if (dirty.value) saveNow();
  current.value = file.name;
  fill(file);
}


async function saveNow() {
  if (saveTimer) {
    clearTimeout(saveTimer);
    saveTimer = null;
  }
  const name = current.value;
  if (!name) return;
  const body = text.value;
  try {
    const r = await api('PUT', '/library/broadcast', { name, text: body });
    const list = r.files || [];
    if (list.length) files.value = list;
    /* 切文件后本次保存的回包不要改写新文件的状态 */
    if (name !== current.value) return;
    dirty.value = false;
    const cur = files.value.find((f) => f.name === name);
    const count = cur ? cur.count : (r.file && r.file.lines ? r.file.lines.length : 0);
    saveBar.note = '播报内容已自动保存 · ' + count + ' 条';
  } catch (err) {
    if (name === current.value) saveBar.note = '播报内容保存失败：' + err.message;
  }
}

function refresh() {
  loadLibrary().then(() => toast('已刷新播报内容', 'ok'));
}

async function createFile() {
  const r = await modal({
    title: '新建播报文件',
    fields: [{ key: 'name', label: '文件名（不含扩展名）', value: '新播报' }],
  });
  if (!r || !String(r.name || '').trim()) return;
  const name = String(r.name).trim().replace(/\.txt$/i, '');
  const exist = files.value.find((f) => f.name === name);
  if (exist) {
    // 同名文件已存在：PUT text:'' 会把已有播报内容清空，这里只切换过去
    current.value = exist.name;
    dirty.value = false;
    fill(exist);
    toast('播报文件已存在，已切换到「' + exist.name + '」', 'warn');
    return;
  }
  try {
    const saved = await api('PUT', '/library/broadcast', { name, text: '' });
    current.value = (saved.file && saved.file.name) || name;
    dirty.value = false;
    await loadLibrary();
    toast('已创建：' + current.value + '.txt', 'ok');
  } catch (err) {
    toast('创建失败：' + err.message, 'err');
  }
}

async function renameFile() {
  const name = current.value;
  if (!name) {
    toast('请先选择一个文件', 'warn');
    return;
  }
  if (dirty.value) await saveNow();
  const r = await modal({
    title: '重命名播报文件',
    fields: [{ key: 'new_name', label: '新文件名（不含扩展名）', value: name }],
  });
  if (!r || !String(r.new_name || '').trim()) return;
  try {
    const res = await api('POST', '/library/broadcast/rename', {
      name,
      new_name: String(r.new_name).trim().replace(/\.txt$/i, ''),
    });
    current.value = (res.file && res.file.name) || String(r.new_name).trim();
    dirty.value = false;
    await loadLibrary();
    toast('已重命名', 'ok');
  } catch (err) {
    toast('重命名失败：' + err.message, 'err');
  }
}




/* ───── 事件播报模板 ───── */
const tplKey = ref('welcome');
const tplText = ref('');
let tplTimer = null;

function loadTpl() {
  const arr = getPath(state.cfg, 'templates.' + tplKey.value) || [];
  tplText.value = (Array.isArray(arr) ? arr : []).join('\n');
}



/* 「新增一行 / 删除末行」两个按钮已去掉（2026-12）：多行模板直接在文本域里回车 / 退格就行，
 * 多两个按钮反而让人以为要靠它们才能加行。 */

watch(tplKey, loadTpl);

/* ───── 数值输入：留空不写回配置，避免把空串塞进 float 字段 ───── */
function setNum(path, ev) {
  const raw = ev && ev.target ? ev.target.value : ev;
  if (raw === '' || raw === null || raw === undefined) return;
  setPath(state.cfg, path, clampNum(raw, 0));
}

onMounted(() => {
  loadTpl();
  loadLibrary();
  loadMediaFiles();
});

onActivated(() => {
  loadLibrary();
  loadMediaFiles();
});

onDeactivated(async () => {
  stopTabCommitTimer();
  commitTabDraft();
  if (dirty.value) await saveNow();
  /* 离开这一页就把底栏那格状态交还给通用的「已自动保存 时间」 */
  saveBar.note = '';
});

onUnmounted(() => {
  stopTabCommitTimer();
  commitTabDraft();
  if (saveTimer) clearTimeout(saveTimer);
  if (tplTimer) clearTimeout(tplTimer);
  if (dirty.value) saveNow();
});
</script>

<style scoped>
/* 两栏各自堆叠：左栏「文件列表」吃满剩余高度（内部滚动），右栏卡片按内容高度排。
 * 之前用 subgrid 做「左右按行对齐」，第 1 行是 1fr，会把「播报内容」拉到和左边文件列表一样高——
 * 文本框固定 140px 后，卡片下半截就空出一大块（用户截图里那块空白）。改成 flex 后卡片贴身。 */
.cols.bc-cols {
  display: flex;
  align-items: stretch;
  gap: 10px 12px;
}
.cols.bc-cols > .col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
/* 卡片高度跟着内容走，别被拉长 */
.cols.bc-cols > .col > .panel {
  min-height: 0;
}
/* 随机插播列表 + 关键词回复绑成一列，嵌进「回复设置」三栏时整块作为中间列，
   关键词永远紧跟在随机插播列表下面，不再被右栏播报间隔的高度撑开。 */
.bc-right-stack {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
/* 随机插播的控制挤在标题栏：开关 + 两个窄数字框（2026-11-29 用户要求合并） */
.rotator-actions { gap: 8px; flex-wrap: nowrap; }
.rotator-actions .bc-num { width: 62px; text-align: right; }
.bc-mid-stack {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
/* 播报内容：压到 140px 左右（可手动拉高到 170），把高度让给事件模板和回复音频 */
.bc-text {
  width: 100%;
  height: 140px;
  min-height: 120px;
  max-height: 170px;
  resize: vertical;
}

/* 2026-12 用户：四个页签移到左侧（竖排，图标 + 文字）；标题行只留当前项 / 条数 / 折叠 */
.bc-rotator-head { display: flex; align-items: center; gap: 8px; margin: 0 0 10px; }
.bc-rotator-title { display: flex; align-items: center; gap: 6px; min-width: 0; font-size: 13px; color: var(--text); }
.bc-rotator-title b { font-weight: 600; white-space: nowrap; }
.bc-rotator-title :deep(svg) { color: var(--accent); }
.bc-fold { flex: none; }
.bc-rotator-body { display: flex; gap: 14px; min-height: 0; align-items: stretch; }
.bc-fold-body { min-height: 0; }
.bc-side {
  flex: none; width: 112px; display: flex; flex-direction: column; gap: 3px;
  padding-right: 12px; border-right: 1px solid var(--border);
}
.bc-tabs { display: flex; flex-direction: column; gap: 3px; }
.bc-tab {
  display: flex; align-items: center; gap: 7px; width: 100%;
  padding: 8px 9px; border: 0; border-radius: 8px;
  background: transparent; color: var(--text-dim);
  font-size: 12.5px; text-align: left; cursor: pointer;
}
.bc-tab:hover { background: var(--surface-3); color: var(--text); }
.bc-tab.active { background: var(--accent-weak); color: var(--accent); font-weight: 600; }
.bc-tab :deep(svg) { flex: none; }
.bc-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; }
.bc-tab-ops { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 2px 0 6px; }
.bc-tab-ops .bc-num { width: 64px; text-align: right; }
/* 2026-12-05 用户：四类播报也能选 文本 / 音频 / 视频（样子和上面的页签一致，小一号） */
.bc-type-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 2px 0 6px; }
.bc-types { display: flex; gap: 4px; }
.bc-type {
  padding: 3px 12px; border: 1px solid var(--border); border-radius: 999px;
  background: var(--surface); color: var(--text-dim); cursor: pointer; font-size: 12px;
}
.bc-type:hover { border-color: var(--accent); color: var(--accent); }
.bc-type.active { background: var(--accent); border-color: var(--accent); color: #fff; }
.bc-media-row { display: flex; align-items: center; gap: 6px; margin-top: 8px; }
.bc-media-row select { flex: 1 1 auto; min-width: 0; }
/* 2026-12 用户：四个页签的文本框只留 4 行高，多了在框内滚动，别把卡片撑长 */
.bc-tab-text { height: 104px; min-height: 104px; max-height: 104px; margin-top: 6px; overflow-y: auto; resize: none; }
</style>
