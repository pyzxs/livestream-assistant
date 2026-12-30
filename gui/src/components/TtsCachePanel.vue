<template>
  <!-- 缓存管理 › 音频：data/cache/audio 目录的浏览 / 试听 / 删除 / 一键清空，删掉不影响话术与配置。 -->
  <div class="panel tts-cache-panel">
    <span class="panel-title">
      音频缓存
      <span class="actions">
        <span class="hint">{{ files.length }} 个文件<span v-if="totalSize"> · 共 {{ totalSize }}</span></span>
        <button class="btn small icon-only" title="刷新" aria-label="刷新" @click="loadFiles">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
        <button class="btn small danger icon-only" title="清空缓存" aria-label="清空缓存" :disabled="!files.length" @click="clearAll">
          <UiIcon name="trash" /><span class="sr-only">清空缓存</span>
        </button>
      </span>
    </span>
    <div class="panel-hint">
      TTS 合成出来的 wav 都存在 <b class="mono">data/cache/audio</b>；删掉不会影响话术与配置，下次播报会重新合成。
      试听走播报队列（播报中会排队，没开播则立刻出声）。
    </div>
    <div class="table-wrap" style="flex: 1; min-height: 200px">
      <div v-if="!files.length" class="empty">
        <div class="t">缓存是空的</div>
        <div class="s">试听或播报一条话术后会在这里看到合成出来的 wav</div>
      </div>
      <table v-else class="grid">
        <thead>
          <tr>
            <th>文件名</th>
            <th class="center" style="width: 100px">大小</th>
            <th style="width: 160px">修改时间</th>
            <th class="center" style="width: 130px">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in pagedFiles" :key="f.name">
            <td class="mono">{{ f.name }}</td>
            <td class="center">{{ fmtSize(f.size) }}</td>
            <td>{{ f.updated }}</td>
            <td class="center">
              <button class="btn small" @click="play(f)">试听</button>
              <button class="btn small danger" @click="remove(f)">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <!-- 分页：一百多个 wav 不能一次铺满，表头写的是总数，这里只管翻页 -->
    <div v-if="files.length" class="cache-pager">
      <span class="hint">第 {{ page }} / {{ totalPages }} 页</span>
      <label class="cache-page-size">
        每页
        <select :value="pageSize" @change="changePageSize($event.target.value)">
          <option :value="10">10</option>
          <option :value="20">20</option>
          <option :value="50">50</option>
          <option :value="100">100</option>
        </select>
      </label>
      <span class="grow"></span>
      <button class="btn small" :disabled="page <= 1" @click="page -= 1">上一页</button>
      <button
        v-for="n in pageNumbers"
        :key="n"
        class="btn small cache-page-num"
        :class="{ primary: n === page }"
        @click="page = n"
      >{{ n }}</button>
      <button class="btn small" :disabled="page >= totalPages" @click="page += 1">下一页</button>
    </div>
    <div v-if="playHint" class="row" style="margin-top: 8px"><span class="hint">{{ playHint }}</span></div>
  </div>
</template>

<script setup>
/* 合成缓存 panel：数据源是 /audio/files?dir=tts_cache，删除走 /audio/file，整目录清空走 /tts/cache/clear。
 * 与「音频管理」页共用同一套后端接口，只是这里固定盯 tts_cache 目录。
 * 2026-12 用户：「音频缓存和视频缓存增加分页」——一次只铺一页，翻页在前端切（接口本来就把整个目录一次给全）。 */
import { computed, onMounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import UiIcon from './UiIcon.vue';
import { modal, toast } from '../lib/store.js';
import { fmtSize } from '../lib/util.js';

const DIR = 'cache/audio';
const files = ref([]);
const playHint = ref('');

const totalSize = computed(() => {
  const sum = files.value.reduce((acc, f) => acc + (Number(f.size) || 0), 0);
  return sum ? fmtSize(sum) : '';
});

/* 分页：默认每页 20 条；切每页条数回到第 1 页，删到当前页空了就往前收一页。 */
const page = ref(1);
const pageSize = ref(20);
const totalPages = computed(() => Math.max(1, Math.ceil(files.value.length / pageSize.value)));
const pagedFiles = computed(() => {
  const start = (page.value - 1) * pageSize.value;
  return files.value.slice(start, start + pageSize.value);
});
const pageNumbers = computed(() => {
  const total = totalPages.value;
  let start = Math.max(1, page.value - 2);
  const end = Math.min(total, start + 4);
  start = Math.max(1, end - 4);
  const out = [];
  for (let n = start; n <= end; n += 1) out.push(n);
  return out;
});
function changePageSize(raw) {
  const n = Number(raw);
  pageSize.value = [10, 20, 50, 100].includes(n) ? n : 20;
  page.value = 1;
}
watch(totalPages, (n) => { if (page.value > n) page.value = n; });

async function loadFiles() {
  try {
    const r = await api('GET', '/audio/files?dir=' + encodeURIComponent(DIR));
    files.value = r.files || [];
  } catch (err) {
    files.value = [];
    toast('读取合成缓存失败：' + err.message, 'err');
  }
}

async function play(f) {
  try {
    const r = await api('POST', '/audio/play', { name: DIR + '/' + f.name });
    toast((r && r.queued ? '已加入播放队列：' : '正在试听：') + f.name, 'ok');
    playHint.value = r && r.queued ? '播报中 · 已排队' : '播报未开始：试听会立刻出声，不占用队列';
  } catch (err) {
    toast('试听失败：' + err.message, 'err');
  }
}

async function remove(f) {
  const ok = await modal({ title: '删除缓存文件', text: '确定删除「' + f.name + '」吗？下次播报会重新合成。', okText: '删除' });
  if (!ok) return;
  try {
    await api('DELETE', '/audio/file?name=' + encodeURIComponent(f.name) + '&dir=' + encodeURIComponent(DIR));
    toast('已删除', 'ok');
    await loadFiles();
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

async function clearAll() {
  const ok = await modal({
    title: '清空合成缓存',
    text: '会删掉 ' + files.value.length + ' 个 wav 文件，话术与配置不受影响，下次播报重新合成。',
    okText: '清空',
  });
  if (!ok) return;
  try {
    const r = await api('POST', '/tts/cache/clear');
    toast('已清空合成缓存：' + (r.cleared === undefined ? 0 : r.cleared) + ' 个文件', 'ok');
    await loadFiles();
  } catch (err) {
    toast('清空缓存失败：' + err.message, 'err');
  }
}

onMounted(loadFiles);
</script>

<style scoped>
.tts-cache-panel { display: flex; flex-direction: column; min-height: 0; }
.tts-cache-panel .table-wrap { max-height: max(240px, calc(100vh - 300px)); }
.tts-cache-panel .cache-pager {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border);
}
.cache-page-size { display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); }
.cache-page-size select { height: 24px; padding: 0 6px; }
.cache-page-num { min-width: 30px; }
.cache-page-num.primary {
  color: #fff;
  background: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
}
</style>
