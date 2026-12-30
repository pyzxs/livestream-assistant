<template>
  <!-- 缓存管理 › 数字人视频：预合成出来的口播 mp4（data/cache/video）。
       和音频缓存在同一个 tab 里，删掉只是下次要重新录，不影响话术配置。 -->
  <div class="panel dh-cache-panel">
    <span class="panel-title">
      数字人视频缓存
      <span class="actions">
        <span class="hint">{{ files.length }} 个视频<span v-if="totalSize"> · 共 {{ totalSize }}</span></span>
        <button class="btn small icon-only" title="刷新" aria-label="刷新" @click="loadFiles">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
        <button class="btn small danger icon-only" title="清空缓存" aria-label="清空缓存" :disabled="!files.length" @click="clearAll">
          <UiIcon name="trash" /><span class="sr-only">清空缓存</span>
        </button>
      </span>
    </span>
    <div class="panel-hint">
      预合成的口播 mp4 存在 <b class="mono">data/cache/video</b>：同一句话（音频内容相同）只录一次，直播时直接播片。
      删掉不影响话术与关键词配置，只是这句话下次要重新预合成（或者退回实时送给 LiveTalking）。
    </div>
    <div class="table-wrap" style="flex: 1; min-height: 200px">
      <!-- 2026-11-28 主播反馈「这里只写没有缓存记录，不知道卡在哪」：
           空的时候按 3 个前置条件逐条告诉他缺什么。 -->
      <div v-if="!files.length" class="empty dh-cache-empty">
        <div class="t">还没有预合成的口播视频</div>
      </div>
      <table v-else class="grid">
        <thead>
          <tr>
            <th>那句话</th>
            <th style="width: 200px">文件名</th>
            <th class="center" style="width: 100px">大小</th>
            <th style="width: 150px">录制时间</th>
            <th class="center" style="width: 100px">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in pagedFiles" :key="f.name">
            <td class="dh-line" :title="f.text">{{ f.text || '（没有记下这句话）' }}</td>
            <td class="mono hint">{{ f.name }}</td>
            <td class="center">{{ fmtSize(f.size) }}</td>
            <td class="hint">{{ fmtTime(f.mtime) }}</td>
            <td class="center">
              <button class="btn small danger" @click="remove(f)">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <!-- 分页：和音频缓存同一套翻页条；表头写总数，这里只管翻页 -->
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
  </div>
</template>

<script setup>
/* 数字人缓存 panel：数据源 /api/digital-human/cache（后端只认 data/视频/数字人 下的 mp4），
 * 删一个走 DELETE /cache/file?name=，整目录清空走 POST /cache/clear。
 * 2026-12 用户：「音频缓存和视频缓存增加分页」——和音频缓存用同一套翻页条。 */
import { computed, onMounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import UiIcon from './UiIcon.vue';
import { modal, toast } from '../lib/store.js';
import { fmtSize } from '../lib/util.js';

const files = ref([]);
/* 视频缓存为空时用来告诉主播缺哪一步（后端 /digital-human/cache 一并下发） */
const ready = ref({ enabled: false, record_dir: '', record_dir_ok: false, auto_cache: true, preset_enabled: true, provider: '' });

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

function fmtTime(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '';
  const d = new Date(n * 1000);
  const p = (v) => String(v).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

async function loadFiles() {
  try {
    const r = await api('GET', '/digital-human/cache');
    files.value = r.files || [];
    if (r.ready) ready.value = r.ready;
  } catch (err) {
    files.value = [];
    toast('读取数字人缓存失败：' + err.message, 'err');
  }
}

async function remove(f) {
  const ok = await modal({ title: '删除数字人缓存', text: '确定删除「' + (f.text || f.name) + '」的口播视频吗？下次要重新预合成。', okText: '删除' });
  if (!ok) return;
  try {
    await api('DELETE', '/digital-human/cache/file?name=' + encodeURIComponent(f.name));
    toast('已删除', 'ok');
    await loadFiles();
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

async function clearAll() {
  const ok = await modal({
    title: '清空数字人缓存',
    text: '会删掉 ' + files.value.length + ' 个口播视频，话术与配置不受影响，下次播报改为实时送给 LiveTalking（或重新预合成）。',
    okText: '清空',
  });
  if (!ok) return;
  try {
    const r = await api('POST', '/digital-human/cache/clear');
    toast('已清空数字人缓存：' + (r.cleared === undefined ? 0 : r.cleared) + ' 个视频', 'ok');
    await loadFiles();
  } catch (err) {
    toast('清空缓存失败：' + err.message, 'err');
  }
}

onMounted(loadFiles);
</script>

<style scoped>
.dh-cache-panel { display: flex; flex-direction: column; min-height: 0; }
.dh-cache-panel .table-wrap { max-height: max(240px, calc(100vh - 300px)); }
.dh-line { max-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 空状态里的「缺哪一步」清单：满足的绿点、没满足的红字，一眼看出先改哪个 */
.dh-cache-empty { align-items: stretch; text-align: left; padding: 8px 12px; }
.dh-cache-empty .t { text-align: center; margin-bottom: 8px; }
.dh-cache-why { list-style: none; margin: 0 0 8px; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.dh-cache-why li { position: relative; padding-left: 18px; font-size: 12.5px; line-height: 1.5; }
.dh-cache-why li::before {
  content: ''; position: absolute; left: 4px; top: 7px;
  width: 7px; height: 7px; border-radius: 50%; background: var(--muted);
}
.dh-cache-why li.ok::before { background: #16a34a; }
.dh-cache-why li.bad { color: #b91c1c; }
.dh-cache-why li.bad::before { background: #dc2626; }
.dh-cache-empty .s { text-align: center; }
.dh-cache-panel .cache-pager {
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
