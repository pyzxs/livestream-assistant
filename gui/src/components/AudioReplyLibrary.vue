<template>
  <!-- 素材库：默认管一个目录的音频；media 模式下是「一个库」——
       所有音频（播报回复 + 关键词回复）和所有视频（data/视频）一次列完，不再分目录。
       2026-12 按用户要求去掉三样：标题栏的「插入音频队列」、「一个素材库：N 个音频 + M 个视频」那行、
       以及列表上方的「文本框 + 生成克隆音频」——这块就是「看 / 传 / 试听 / 删」，合成去「音频话术」。 -->
  <div class="panel audio-lib" :class="{ fill }">
    <span class="panel-title">
      {{ title }}
      <span class="actions">
        <span class="hint">{{ countText }}</span>
        <button
          v-if="selectable"
          class="btn small"
          :disabled="!selectedCount"
          :title="'把选中的音频按文件名插入实时话术轮播池（' + (selectedCount || 0) + ' 条）'"
          @click="insertSelected"
        >插入轮播池{{ selectedCount ? '（' + selectedCount + '）' : '' }}</button>
        <button
          class="btn small primary"
          :title="media
            ? '本机文件放进来：音频（mp3 / wav / m4a / flac / ogg）归到素材库，视频（mp4 / mov / mkv / avi / webm / flv）归到 data/视频'
            : '本机文件放进来，支持 mp3 / wav / m4a / flac / ogg'"
          @click="pickUpload"
        >{{ media ? '上传素材' : '上传音频' }}</button>
        <button class="btn small icon-only" title="刷新素材列表" aria-label="刷新" @click="loadFiles">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
        <!-- 清空：把勾选 / 搜索 / 合成输入这些临时状态一次清掉（不动文件本身） -->
        <button class="btn small icon-only" :disabled="!clearable" :title="clearHint || '清空'" aria-label="清空" @click="clearTemps">
          <UiIcon name="trash" /><span class="sr-only">清空</span>
        </button>
      </span>
    </span>

    <!-- 整库视图不再写「一个素材库：N 个音频 + M 个视频」那行（用户要求去掉），
         但标题栏右侧的「N 个素材」还在，数量没丢 -->
    <div v-if="!media" class="row" style="margin-bottom: 8px">
      <div v-if="tabs.length > 1" class="seg">
        <button v-for="d in tabs" :key="d.value" :class="{ active: dir === d.value }" @click="switchDir(d.value)">
          {{ d.label }}
        </button>
      </div>
      <input
        v-if="searchable"
        v-model="q"
        class="grow search"
        :placeholder="'搜文件名或话术文件名（共 ' + files.length + ' 个素材）'"
      />
      <span class="grow"></span>
    </div>

    <div class="table-wrap" :style="fill ? null : 'max-height: 230px'">
      <div v-if="!files.length" class="empty" style="padding: 16px 10px">
        <div class="t">{{ emptyTitle }}</div>
        <div class="s">{{ emptyHint }}</div>
      </div>
      <div v-else-if="!shown.length" class="empty" style="padding: 16px 10px">
        <div class="t">没有匹配「{{ q }}」的音频</div>
        <div class="s">清空上面的搜索框就能看到全部 {{ files.length }} 个</div>
      </div>
      <table v-else class="grid">
        <thead>
          <tr>
            <th v-if="selectable" class="center" style="width: 40px">
              <input type="checkbox" :checked="allSelected" title="全选 / 取消全选" @change="toggleAll" />
            </th>
            <th>文件名</th>
            <!-- 素材库混着音频和视频：一眼看出哪条是能试听的，哪条只会放画面 -->
            <th v-if="media" class="center" style="width: 62px">类型</th>
            <th class="center" style="width: 92px">大小</th>
            <th style="width: 140px">修改时间</th>
            <th class="center" :style="{ width: (selectable ? 128 : 92) + 'px' }">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in shown" :key="relOf(f)">
            <td v-if="selectable" class="center">
              <input type="checkbox" :checked="isSelected(f)" :title="'选中：' + f.name" @change="toggleSelect(f)" />
            </td>
            <!-- 整库视图里同名文件会散在不同话术目录下，目录挂在文件名下面一行才不会看混 -->
            <td class="mono" :title="f.group ? f.group + '/' + f.name : f.name">
              <div class="lib-name">{{ f.name }}</div>
              <div v-if="showSub(f)" class="lib-sub">{{ f.group }}</div>
            </td>
            <td v-if="media" class="center">
              <span class="kind-badge" :class="{ video: f.kind === 'video' }">{{ f.kind === 'video' ? '视频' : '音频' }}</span>
            </td>
            <td class="center">{{ fmtSize(f.size) }}</td>
            <td>{{ f.updated }}</td>
            <td class="center">
              <!-- 图标按钮排在 .icon-acts 里才是一行（全局 .icon-btn 是 display:grid 块级，直接并排会竖着堆） -->
              <span class="icon-acts">
              <!-- 2026-11-29 用户标注：单条音频也能直接插进轮播池（不用先勾选、再点右上角「插入轮播池」） -->
              <button
                v-if="selectable && f.kind !== 'video'"
                class="icon-btn"
                :title="'插入轮播池：把「' + f.name + '」加进实时话术轮播池（播到它直接放这个音频文件）'"
                aria-label="插入轮播池"
                @click="insertOne(f)"
              ><UiIcon name="list-plus" /><span class="icon-label">插入轮播池</span></button>
              <button class="icon-btn" :title="f.kind === 'video' ? '放画面' : (isPlaying(f) ? '停止试听' : '试听（只预览，不进队列、不开启播报）')" :aria-label="f.kind === 'video' ? '放画面' : (isPlaying(f) ? '停止试听' : '试听')" @click="play(f)">
                <UiIcon :name="f.kind === 'video' ? 'monitor' : (isPlaying(f) ? 'stop' : 'play')" /><span class="icon-label">{{ f.kind === 'video' ? '放画面' : (isPlaying(f) ? '停止试听' : '试听') }}</span>
              </button>
              <button class="icon-btn danger" title="删除" aria-label="删除" @click="remove(f)"><UiIcon name="trash" /><span class="icon-label">删除</span></button>
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 2026-11-29 用户：底部那行静态说明去掉；只在真正有「试听提示」时露一句 -->
    <div v-if="playHint" class="row" style="margin-top: 8px">
      <span class="hint grow">{{ playHint }}</span>
    </div>
    <input ref="fileInput" type="file" :accept="acceptExts" style="display:none" @change="onUpload" />
  </div>
</template>

<script setup>
/* 素材库：列表 / 上传 / 试听 / 删除（四个动作，就这些）。
 * media 模式 = 「一个库」：/media/files 一次列出所有音频与视频，上传 / 试听 / 删除都走 /media/*，
 * 视频点「放画面」直接进绿幕窗口。 */
import { computed, onMounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import UiIcon from './UiIcon.vue';
import { modal, toast } from '../lib/store.js';
import { fmtSize } from '../lib/util.js';

/* dirs：只显示关心的几个目录（默认三个都给）。
 * 现在唯一的调用方（实时话术页）传 ['直播话术']，整个目录 tab 行因此不渲染（v-if="tabs.length > 1"）。
 * （原来的 dirOptions / defaultDir 两个「动态目录」属性随调用方下线一并删除，见 docs §13.10。） */
const props = defineProps({
  title: { type: String, default: '回复音频库' },
  dirs: { type: Array, default: () => ['播报回复', '直播话术', '关键词回复'] },
  /* recursive：一次列完目录下所有音频（含 data/直播话术/<话术文件名>/ 这些子目录）。
   * 「音频素材」tab 用它看整个库——素材本来就按话术文件分目录，界面上不必再让人选目录。
   * fill：表格撑满剩余高度（独占一个 tab 时用）；searchable：带一个搜索框。 */
  recursive: { type: Boolean, default: false },
  fill: { type: Boolean, default: false },
  searchable: { type: Boolean, default: false },
  filter: { type: String, default: '' },
  /* media：整个素材库（音频 + 视频）一次列完，不再分目录。
   * 主播眼里「播报回复 / 关键词回复」是同一批素材，分两个库等于让他记两套目录。 */
  media: { type: Boolean, default: false },
  /* selectable：素材表前加一列复选框，选中后可「插入轮播池」 */
  selectable: { type: Boolean, default: false },
});
const emit = defineEmits(['insert-pool']);

const DIRS = [
  { value: '播报回复', label: '播报回复' },
  { value: '直播话术', label: '直播话术' },
  { value: '关键词回复', label: '关键词回复' },
];
const tabs = computed(() => {
  const wanted = (props.dirs || []).filter((d) => DIRS.some((x) => x.value === d));
  return wanted.length ? DIRS.filter((d) => wanted.indexOf(d.value) >= 0) : DIRS;
});

const dir = ref((tabs.value[0] || DIRS[0]).value);
const files = ref([]);
const playHint = ref('');
const fileInput = ref(null);
const selected = ref([]);
const playingKey = ref('');
const selectedCount = computed(() => selected.value.length);
const allSelected = computed(() => props.selectable && shown.value.length > 0
  && shown.value.every((f) => selected.value.indexOf(relOf(f)) >= 0));

/* 文件在接口里的名字：普通目录就是文件名；整库视图是「话术文件名/音频文件」（rel），
 * 试听 / 插队列 / 删除都得用它，否则同名文件会串到别的目录去。 */
/* 副标题（所属话术目录）：和文件名（去掉扩展名）一样就不显示，避免同一名字上下重复两遍 */
function showSub(f) {
  const group = String((f && f.group) || '').trim();
  if (!group) return false;
  const stem = String((f && f.name) || '').replace(/\.[^.]+$/, '');
  return group !== stem;
}

function relOf(f) {
  return (f && (f.rel || f.name)) || '';
}

function isPlaying(f) {
  return playingKey.value === relOf(f);
}
function isSelected(f) {
  return selected.value.indexOf(relOf(f)) >= 0;
}
function toggleSelect(f) {
  const key = relOf(f);
  const at = selected.value.indexOf(key);
  if (at >= 0) selected.value.splice(at, 1);
  else selected.value.push(key);
}
function toggleAll() {
  if (allSelected.value) selected.value = [];
  else selected.value = shown.value.map((f) => relOf(f));
}
function insertSelected() {
  const picked = shown.value.filter((f) => isSelected(f));
  if (!picked.length) return;
  emit('insert-pool', picked);
  selected.value = [];
}

/* 单条插入轮播池：走同一个 'insert-pool' 事件，只是把这一条直接传出去。
 * 去重 / 提示由调用页（实时话术）统一处理，和勾选批量插入完全同一套逻辑。 */
function insertOne(f) {
  if (!f) return;
  emit('insert-pool', [f]);
}

/* 搜索框：整库视图里按 音频文件名 / 话术文件名 过滤，纯前端筛，不发请求 */
/* 搜索词：外部（文件表点「N 条」）会通过 filter 预填，挂载时就要带上，
 * 所以初值直接取 filter，watch 只管后续变化 */
const q = ref(String(props.filter || ''));
watch(() => props.filter, (v) => { q.value = String(v || ''); });
const shown = computed(() => {
  const key = String(q.value || '').trim().toLowerCase();
  if (!key) return files.value;
  return files.value.filter((f) => (f.name + ' ' + (f.group || '')).toLowerCase().indexOf(key) >= 0);
});

const countText = computed(() => {
  const key = String(q.value || '').trim();
  const suffix = props.media ? ' 个素材' : ' 个文件';
  return key ? shown.value.length + ' / ' + files.value.length + suffix : files.value.length + suffix;
});

const emptyTitle = computed(() => {
  if (props.media) return '素材库还是空的';
  return props.recursive ? 'data/' + dir.value + ' 下还没有音频' : '「' + dir.value + '」下还没有音频';
});
const emptyHint = computed(() => {
  if (props.media) return '点右上角「上传素材」放本机的音频或视频（音频进 data/播报回复，视频进 data/视频）';
  return props.recursive
    ? '在「音频话术」里勾上「存进素材」合成一遍，或者点右上角「上传音频」'
    : '点右上角「上传音频」放本机文件；要合成新的去「音频话术」';
});


/* 上传框接受的格式：素材库连视频一起放进来 */
const acceptExts = computed(() => (
  props.media ? '.mp3,.wav,.m4a,.flac,.ogg,.mp4,.mov,.mkv,.avi,.webm,.flv' : '.mp3,.wav,.m4a,.flac,.ogg'
));

/* 清空：只清这个面板里的临时状态（搜索关键字 / 上一句试听提示），不碰素材文件本身。
 * 勾选框和「插入音频队列」按钮 2026-12 按用户要求下线了（要排队就点「试听」）。 */
const clearable = computed(() => !!String(q.value || '').trim() || !!playHint.value);
const clearHint = computed(() => {
  const what = [];
  if (String(q.value || '').trim()) what.push('搜索关键字');
  if (playHint.value) what.push('试听提示');
  return what.length ? '清空' + what.join('、') + '，不会删除素材文件' : '没有可清空的东西';
});

function clearTemps() {
  q.value = '';
  playHint.value = '';
}

async function loadFiles() {
  try {
    const url = props.media
      ? '/media/files'
      : '/audio/files?dir=' + encodeURIComponent(dir.value) + (props.recursive ? '&recursive=1' : '');
    const r = await api('GET', url);
    files.value = r.files || [];
    selected.value = [];
    if (!props.media && r.dir) dir.value = r.dir;
  } catch (err) {
    files.value = [];
    selected.value = [];
    toast('读取回复音频失败：' + err.message, 'err');
  }
}

function switchDir(name) {
  if (dir.value === name) return;
  dir.value = name;
  playHint.value = '';
  loadFiles();
}

/* 外层换了对象（在「音频话术」里选了另一份话术文件）时 tabs 整个换掉：
 * 当前目录已经不属于这里，就自动切到第一个并重新拉列表，别停在一个不存在的目录上。 */
watch(
  () => tabs.value.map((d) => d.value).join('|'),
  () => {
    const list = tabs.value.map((d) => d.value);
    if (!list.length) return;
    if (list.indexOf(dir.value) < 0) switchDir(list[0]);
  },
);

/* 路径：素材库模式下 rel 已经是「播报回复/xxx.wav」「视频/礼物/xxx.mp4」这种相对 data 的路径，
 * 其它模式是「目录 + 文件名」（dir 由调用页指定）。 */
function pathOf(name) {
  return props.media ? name : dir.value + '/' + name;
}

async function play(f) {
  const key = relOf(f);
  /* 正在试听的这一条再点一次 = 停止 */
  if (playingKey.value === key) {
    try {
      await api('POST', '/media/preview/stop');
      playHint.value = '已停止试听';
    } catch (err) {
      toast('停止失败：' + err.message, 'err');
    }
    playingKey.value = '';
    return;
  }
  try {
    if (props.media) {
      if (f.kind === 'video') {
        const r = await api('POST', '/media/preview', { name: pathOf(key), preview_only: true });
        if (r && r.kind === 'video') {
          toast('已放进绿幕窗口：' + f.name, 'ok');
          playHint.value = '视频正在绿幕窗口里播放（没看到窗口就去「直播间 › 画面」点「打开窗口」）';
        }
        return;
      }
      playingKey.value = key;
      toast('正在试听：' + f.name, 'ok');
      playHint.value = '仅试听：不进播报队列，也不会开启播报';
      try {
        await api('POST', '/media/preview', { name: pathOf(key), preview_only: true });
      } finally {
        if (playingKey.value === key) playingKey.value = '';
      }
      return;
    }
    playingKey.value = key;
    toast('正在试听：' + f.name, 'ok');
    playHint.value = '仅试听：不进播报队列，也不会开启播报';
    try {
      await api('POST', '/audio/play', { name: pathOf(key), preview_only: true });
    } finally {
      if (playingKey.value === key) playingKey.value = '';
    }
  } catch (err) {
    if (playingKey.value === key) playingKey.value = '';
    toast((props.media ? '预览失败：' : '试听失败：') + err.message, 'err');
  }
}

async function remove(f) {
  const isVideo = f.kind === 'video';
  const ok = await modal({
    title: isVideo ? '删除视频素材' : '删除音频素材',
    text: '确定删除「' + f.name + '」吗？' + (isVideo ? '被关键词 / 音画同步引用的规则会失效。' : ''),
    okText: '删除',
  });
  if (!ok) return;
  try {
    const url = props.media
      ? '/media/file?name=' + encodeURIComponent(relOf(f))
      : '/audio/file?name=' + encodeURIComponent(relOf(f)) + '&dir=' + encodeURIComponent(dir.value);
    await api('DELETE', url);
    toast('已删除', 'ok');
    await loadFiles();
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

/* 让父页面在生成音频后主动刷新列表（不用整页重载） */
defineExpose({ reload: loadFiles });

function pickUpload() {
  if (fileInput.value) fileInput.value.click();
}

/* 上传接口是「原始字节直传 + query 参数」，不能用 api()（它会带 JSON Content-Type） */
async function onUpload(ev) {
  const input = ev && ev.target ? ev.target : fileInput.value;
  const file = input && input.files ? input.files[0] : null;
  if (input) input.value = '';
  if (!file) return;
  const url = props.media
    ? '/api/media/upload?name=' + encodeURIComponent(file.name)
    : '/api/audio/upload?name=' + encodeURIComponent(file.name) + '&dir=' + encodeURIComponent(dir.value);
  try {
    const res = await fetch(url, { method: 'POST', body: file });
    if (!res.ok) {
      let detail = 'HTTP ' + res.status;
      try {
        const data = await res.json();
        detail = (data && (data.detail || data.error)) || detail;
      } catch (e) {
        /* 非 JSON 响应，保留状态码 */
      }
      throw new Error(detail);
    }
    toast('上传成功：' + file.name, 'ok');
    await loadFiles();
  } catch (err) {
    toast('上传失败：' + err.message, 'err');
  }
}

onMounted(loadFiles);
</script>

<style scoped>
.audio-lib { display: flex; flex-direction: column; min-height: 0; }
/* 独占一个 tab 时：面板和表格都吃掉剩余高度，列表自己滚（不写死 max-height） */
.audio-lib.fill { flex: 1 1 auto; height: 100%; }
.audio-lib.fill .table-wrap { flex: 1 1 auto; min-height: 0; max-height: none; }
.lib-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lib-sub { font-size: 11px; color: var(--muted); margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.search { min-width: 180px; max-width: 320px; height: 28px; }
/* 素材类型徽标：音频是中性灰，视频用强调色——两种素材在这张表里只差这一列 */
.kind-badge { display: inline-block; padding: 0 6px; border-radius: 999px; font-size: 11px; line-height: 18px; color: var(--muted); background: var(--surface-3); border: 1px solid var(--border); }
.kind-badge.video { color: var(--accent-2); background: var(--accent-weak); border-color: transparent; }
/* 2026-11-29 用户：「试听 / 删除」要在一行里——.icon-btn 是 display:grid（块级），
 * 放进 td 会上下堆起来，这里改回行内块 */
.audio-lib td.center { white-space: nowrap; }
.audio-lib td.center > .icon-btn { display: inline-grid; vertical-align: middle; margin: 0 2px; }
</style>
