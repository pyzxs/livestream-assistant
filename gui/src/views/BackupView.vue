<template>
  <div class="page active">
    <!-- 2026-12 用户：上面的「备份数量 / 导入导出」两块统计卡去掉 -->
    <div class="panel">
      <span class="panel-title">
        备份与还原
        <span class="actions">
          <span class="hint">{{ current ? '已选择：' + current : '先在下方列表选择一条备份' }}</span>
        </span>
      </span>
      <div class="form-grid">
        <div class="field full">
          <span class="lbl">备份名称（留空按时间自动命名）</span>
          <input v-model="bkName" type="text" placeholder="例如：开播前稳定版" />
        </div>
      </div>
      <div class="btnrow" style="margin-top: 12px">
        <button class="btn primary" :disabled="busy" @click="createBackup">立即备份</button>
        <button class="btn icon-only" title="刷新备份列表" aria-label="刷新列表" @click="loadBackups">
          <UiIcon name="refresh" /><span class="sr-only">刷新列表</span>
        </button>
        <span class="sep"></span>
        <button class="btn" :disabled="busy" @click="restoreBackup">还原所选</button>
        <button class="btn" @click="openBackupDir">查看备份目录</button>
        <button class="btn danger" :disabled="busy" @click="deleteBackup">删除所选</button>
      </div>
    </div>

    <div class="panel" style="flex: 1; display: flex; flex-direction: column; min-height: 0">
      <span class="panel-title">已有备份</span>
      <div class="table-wrap" style="flex: 1; max-height: none">
        <div v-if="!backups.length" class="empty">
          <div class="t">还没有备份</div>
          <div class="s">点上方「立即备份」保存当前配置与话术</div>
        </div>
        <table v-else class="grid">
          <thead>
            <tr>
              <th>备份名称</th>
              <th style="width: 150px">内容</th>
              <th style="width: 170px">创建时间</th>
              <th class="center" style="width: 110px">大小</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="b in backups" :key="b.name" class="clickable"
                :class="{ selected: b.name === current }" @click="selectBackup(b)">
              <td>{{ b.name }}</td>
              <td>{{ b.has_db ? '含数据库' : '旧格式（仅配置）' }}</td>
              <td>{{ b.updated }}</td>
              <td class="center">{{ fmtSize(b.size) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2026-12 用户：「导入 / 导出配置」面板去掉（连同隐藏的 file input） -->
  </div>
</template>

<script setup>
/* 备份/还原：备份列表、新建备份、还原、删除、配置导入导出。
 * 对应旧前端 app.js 的 loadBackups / 备份 / 还原 / 删除。 */
import { onActivated, onMounted, ref } from 'vue';
import { api } from '../lib/http.js';
import { fmtSize } from '../lib/util.js';
import { flushSave, modal, reloadConfigQuiet, toast } from '../lib/store.js';
import UiIcon from '../components/UiIcon.vue';

const backups = ref([]);
const current = ref('');
const bkName = ref('');
const busy = ref(false);

async function loadBackups() {
  try {
    const r = await api('GET', '/backup');
    backups.value = r.backups || [];
  } catch (err) {
    backups.value = [];
    toast('读取备份列表失败：' + err.message, 'err');
  }
}

/* 选中的备份只表示「还原/删除的对象」，不回填到备份名称输入框：
 * 否则点「立即备份」会用同名覆盖这条已有备份（后端同名是直接删除重写）。 */
function selectBackup(b) {
  current.value = b.name;
}

async function createBackup() {
  busy.value = true;
  try {
    await flushSave();
    let name = String(bkName.value || '').trim();
    if (name) {
      if (name.toLowerCase().indexOf('.zip') !== name.length - 4) name += '.zip';
      if (backups.value.some((b) => b.name === name)) {
        const ok = await modal({
          title: '覆盖已有备份',
          text: '备份「' + name + '」已存在，继续会覆盖它，原来的内容找不回来（还原时会自动备份当前状态，但那不是这条）。确定覆盖吗？',
          okText: '覆盖备份',
        });
        if (!ok) {
          busy.value = false;
          return;
        }
      }
    }
    const r = await api('POST', '/backup', { name: name || null });
    backups.value = r.backups || backups.value;
    const created = (r.backup && r.backup.name) || name;
    bkName.value = '';
    toast('备份完成：' + created + ((r.backup && r.backup.has_db) ? '' : '（本次没抓到数据库快照，只有配置与话术）'), 'ok');
  } catch (err) {
    toast('备份失败：' + err.message, 'err');
  } finally {
    busy.value = false;
  }
}

async function restoreBackup() {
  const name = current.value || String(bkName.value || '').trim();
  if (!name) {
    toast('请先选择要还原的备份', 'warn');
    return;
  }
  const item = backups.value.find((b) => b.name === name);
  const fmt = item && item.has_db === false ? '旧格式包（只有配置与话术，不会动播报历史）' : '完整包（含数据库，会整库替换）';
  const ok = await modal({
    title: '还原备份',
    text: '将从「' + name + '」还原：' + fmt + '。当前的配置、话术与素材会被覆盖（还原前会自动把当前状态另存一份备份）。继续吗？',
    okText: '继续还原',
  });
  if (!ok) return;
  busy.value = true;
  try {
    const r = await api('POST', '/backup/restore', { name });
    await reloadConfigQuiet();
    await loadBackups();
    current.value = '';
    bkName.value = '';
    const saved = (r && r.result && r.result.safety) || '';
    toast('还原完成，已重新加载配置' + (saved ? '（还原前的状态已备份为 ' + saved + '）' : ''), 'ok');
  } catch (err) {
    toast('还原失败：' + err.message, 'err');
  } finally {
    busy.value = false;
  }
}

async function deleteBackup() {
  const name = current.value || String(bkName.value || '').trim();
  if (!name) {
    toast('请先选择要删除的备份', 'warn');
    return;
  }
  const ok = await modal({ title: '删除备份', text: '确定删除「' + name + '」吗？', okText: '删除' });
  if (!ok) return;
  try {
    await api('DELETE', '/backup/' + encodeURIComponent(name));
    current.value = '';
    await loadBackups();
    toast('已删除', 'ok');
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

async function openBackupDir() {
  try {
    const r = await api('POST', '/reveal', { kind: 'backup' });
    if (r && r.path) toast('已打开：' + r.path, 'ok');
  } catch (err) {
    toast('打开目录失败：' + err.message, 'err');
  }
}

onMounted(() => {
  loadBackups();
});

onActivated(() => {
  loadBackups();
});
</script>


