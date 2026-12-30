<template>
  <!-- 直播场次（2026-11-29 用户：系统设置里加一页「直播场次」）：
       开始监听 / 开始语音播报时自动开一场，停止或退出时结束；这里只看记录 + 收尾。
       「清理数据」只删这一场的弹幕 / 礼物 / 播报回复，不动话术文件、音频素材和缓存。 -->
  <div class="panel">
    <span class="panel-title">
      直播场次
      <span class="actions">
        <span class="hint">{{ total }} 场 · {{ active ? '当前 #' + active.id + ' 进行中' : '当前没有进行中的场次' }}</span>
        <button class="btn small danger" :disabled="loading || !total" title="删除所有已结束场次及其弹幕 / 礼物 / 播报（进行中的那场保留）" @click="clearAll">一键清空</button>
        <button class="btn small icon-only" :disabled="loading" title="刷新场次列表" aria-label="刷新" @click="load()">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
      </span>
    </span>
    <div class="panel-hint">
      开始监听或开始语音播报时自动记一场，停止监听 / 停播（另一边也没在跑）或退出程序时结束。
      每场都带操作记录（开始/停止播报、打开/关闭视频播报、清理等）；点右侧「复盘」弹窗看这一场的时长、互动曲线与 top 观众 / 礼物。
    </div>

    <div class="table-wrap sess-wrap">
      <div v-if="!list.length" class="empty" style="padding: 20px 10px">
        <div class="t">还没有直播场次</div>
        <div class="s">去「直播平台」点「开始监听」，或顶栏点「语音播报」，这里就会记下第一场</div>
      </div>
      <table v-else class="grid sess-table">
        <thead>
          <tr>
            <th style="width: 62px">场次</th>
            <th style="width: 130px">直播类型</th>
            <th style="width: 150px">开始</th>
            <th style="width: 150px">结束</th>
            <th style="width: 104px">时长</th>
            <th style="width: 82px">状态</th>
            <th class="center" style="width: 196px">本场数据</th>
            <th class="center" style="width: 272px">操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="s in list" :key="s.id">
            <tr :class="{ 'sess-live-row': s.live }">
              <td class="mono">#{{ s.id }}</td>
              <td>
                <div>{{ s.sourceName || '本地' }}</div>
                <div class="sess-sub">{{ s.trigger === 'source' ? '开始监听' : '开始播报' }}</div>
              </td>
              <td class="mono">{{ fmt(s.startedAt) }}</td>
              <td class="mono">{{ s.live ? '—' : fmt(s.endedAt) }}</td>
              <td>{{ dur(s) }}</td>
              <td><span class="sess-tag" :class="s.live ? 'live' : 'done'">{{ s.live ? '直播中' : '已结束' }}</span></td>
              <td class="center sess-nums" :title="'弹幕 ' + s.chats + ' 条 · 礼物 ' + s.gifts + ' 条 · 播报 ' + s.broadcasts + ' 条'">
                弹幕 {{ s.chats }} · 礼物 {{ s.gifts }} · 播报 {{ s.broadcasts }}
              </td>
              <td class="center sess-acts">
                <button class="btn small" title="看这一场的复盘：时长、互动曲线、top 观众 / 礼物" @click="openReport(s)">复盘</button>
                <button class="btn small" :title="'看这一场的操作记录（' + (s.ops ? s.ops.length : 0) + ' 条）'" @click="toggle(s)">
                  {{ expanded === s.id ? '收起' : '记录' + (s.ops && s.ops.length ? ' ' + s.ops.length : '') }}
                </button>
                <button v-if="s.live" class="btn small" title="手动结束这一场：之后的弹幕和播报会算到下一场" @click="stopSession(s)">结束本场</button>
                <template v-else>
                  <button class="btn small" :disabled="!s.events && !s.broadcasts" title="只删这一场产生的弹幕 / 礼物 / 播报回复，不动话术、素材和缓存" @click="purge(s)">清理数据</button>
                  <button class="btn small danger" title="删除这场记录（连同本场数据）" @click="remove(s)">删除</button>
                </template>
              </td>
            </tr>
            <tr v-if="expanded === s.id" :key="'ops-' + s.id" class="sess-ops-row">
              <td colspan="8">
                <div v-if="!s.ops || !s.ops.length" class="hint">这一场还没有操作记录</div>
                <div v-else class="sess-ops">
                  <div v-for="(o, i) in s.ops.slice().reverse()" :key="i" class="sess-op">
                    <span class="mono sess-op-time">{{ clockOf(o.ts) }}</span>
                    <b>{{ o.action }}</b>
                    <span v-if="o.detail" class="sess-op-detail">{{ o.detail }}</span>
                  </div>
                </div>
                <div v-if="s.note" class="hint">结束原因：{{ s.note }}</div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <div class="sess-pager">
      <span class="hint">共 {{ total }} 场 · 第 {{ page }} / {{ pageCount }} 页</span>
      <span class="grow"></span>
      <button class="btn small" :disabled="page <= 1 || loading" @click="go(page - 1)">上一页</button>
      <button class="btn small" :disabled="page >= pageCount || loading" @click="go(page + 1)">下一页</button>
    </div>

    <!-- 单场复盘弹窗：点列表右侧「复盘」打开，内容与复盘总览同源（SessionReport） -->
    <div v-if="reportOpen" class="modal-mask" @click.self="closeReport">
      <div class="modal sess-report-dlg" role="dialog" aria-modal="true" aria-label="单场复盘">
        <div class="modal-head">
          单场复盘 {{ reportTitle }}
          <button class="close" title="关闭" aria-label="关闭" @click="closeReport">×</button>
        </div>
        <div class="modal-body">
          <SessionReport :report="report" :loading="reportLoading" :error="reportError" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 直播场次：列表 / 手动结束 / 清理本场数据 / 删除记录。
 * 场次由后端自动开（runtime.start_source / start_broadcast），这里只负责展示和收尾，
 * 不在前端自己算边界——否则界面刷新一下就会多出一场。 */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { api } from '../lib/http.js';
import { onEvent, modal, toast } from '../lib/store.js';
import { clockOf, pad2 } from '../lib/util.js';
import UiIcon from './UiIcon.vue';
import SessionReport from './SessionReport.vue';

const list = ref([]);
const active = ref(null);
const loading = ref(false);
const expanded = ref(0);
const page = ref(1);
const pageSize = 20;
const total = ref(0);
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)));
// 单场复盘弹窗（2026-12 用户：单场复盘在直播场次列表点右侧「复盘」弹窗看）
const reportOpen = ref(false);
const reportSession = ref(null);
const report = ref(null);
const reportLoading = ref(false);
const reportError = ref('');
const reportTitle = computed(() => {
  const s = reportSession.value;
  if (!s) return '';
  return '#' + s.id + ' · ' + (s.sourceName || '本地') + ' · ' + fmt(s.startedAt);
});
let unsub = null;

function fmt(ts) {
  if (!ts) return '—';
  const d = new Date(Number(ts) * 1000);
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
    + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}

function dur(s) {
  const end = Number(s.endedAt || 0) || (s.live ? Date.now() / 1000 : Number(s.startedAt || 0));
  const sec = Math.max(0, Math.round(end - Number(s.startedAt || 0)));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const r = sec % 60;
  return (h ? h + ' 小时 ' : '') + (h || m ? m + ' 分 ' : '') + r + ' 秒';
}

async function load(silent = false) {
  loading.value = true;
  try {
    const r = (await api('GET', '/sessions?limit=' + pageSize + '&offset=' + ((page.value - 1) * pageSize))) || {};
    list.value = r.sessions || [];
    total.value = Number(r.total != null ? r.total : list.value.length);
    active.value = r.active || null;
    if (!list.value.length && page.value > 1) {
      page.value = Math.max(1, pageCount.value);
      loading.value = false;
      return load(silent);
    }
    if (expanded.value && !list.value.some((s) => s.id === expanded.value)) expanded.value = 0;
  } catch (err) {
    if (!silent) toast('读取直播场次失败：' + err.message, 'err');
  } finally {
    loading.value = false;
  }
}

function go(p) {
  const next = Math.max(1, Math.min(pageCount.value, Number(p) || 1));
  if (next === page.value) return;
  page.value = next;
  load();
}

async function clearAll() {
  const ok = await modal({
    title: '一键清空直播场次',
    text: '删除所有已结束场次及其弹幕 / 礼物 / 播报数据；进行中的那一场会保留。此操作不可撤销。',
    okText: '全部清空',
  });
  if (!ok) return;
  try {
    const r = await api('POST', '/sessions/clear');
    const c = (r && r.cleared) || {};
    toast('已清空 ' + (c.sessions || 0) + ' 场（弹幕/礼物 ' + (c.events || 0) + ' 条、播报 ' + (c.broadcasts || 0) + ' 条）', 'ok');
    page.value = 1;
  } catch (err) {
    toast('清空失败：' + err.message, 'err');
  }
  load();
}

function toggle(s) {
  expanded.value = expanded.value === s.id ? 0 : s.id;
}

async function stopSession(s) {
  const ok = await modal({
    title: '结束本场直播',
    text: '把 #' + s.id + '（' + (s.sourceName || '本地') + '）现在结束？结束之后的弹幕和播报会算到下一场。',
    okText: '结束本场',
  });
  if (!ok) return;
  try {
    await api('POST', '/sessions/' + s.id + '/stop');
    toast('已结束本场直播', 'ok');
  } catch (err) {
    toast('结束失败：' + err.message, 'err');
  }
  load();
}

async function purge(s) {
  const ok = await modal({
    title: '清理本场数据',
    text: '删除 #' + s.id + ' 产生的弹幕 / 礼物 ' + s.events + ' 条、播报 ' + s.broadcasts
      + ' 条。话术文件、音频素材、缓存都不动，这项操作不可撤销。',
    okText: '清理',
  });
  if (!ok) return;
  try {
    const r = await api('POST', '/sessions/' + s.id + '/purge');
    const c = (r && r.cleared) || {};
    toast('已清理：弹幕 / 礼物 ' + (c.events || 0) + ' 条、播报 ' + (c.broadcasts || 0) + ' 条', 'ok');
  } catch (err) {
    toast('清理失败：' + err.message, 'err');
  }
  load();
}

async function remove(s) {
  const ok = await modal({
    title: '删除场次记录',
    text: '#' + s.id + '（' + (s.sourceName || '本地') + '）的记录连同本场数据（弹幕 / 礼物 '
      + s.events + ' 条、播报 ' + s.broadcasts + ' 条）一起删掉，不可撤销。',
    okText: '删除',
  });
  if (!ok) return;
  try {
    await api('DELETE', '/sessions/' + s.id);
    toast('已删除场次 #' + s.id, 'ok');
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
  load();
}

async function fetchReport(s, silent = false) {
  const id = s && s.id;
  // 请求返回时弹窗可能已切到别的场次 / 已关闭：只认当前这场的结果，别把旧场次写进来
  const current = () => reportSession.value && reportSession.value.id === id;
  try {
    const r = (await api('GET', '/reports/session/' + id)) || {};
    if (current()) {
      report.value = r && r.ok ? r : null;
      reportError.value = '';
    }
  } catch (err) {
    if (current()) reportError.value = err && err.message ? err.message : '未知错误';
    if (!silent) toast('读取单场复盘失败：' + err.message, 'err');
  } finally {
    // 只清自己这场请求的 loading；切场后后台还会给新场次置 true
    if (current()) reportLoading.value = false;
  }
}

function openReport(s) {
  reportSession.value = s;
  reportOpen.value = true;
  report.value = null;
  reportError.value = '';
  reportLoading.value = true;
  fetchReport(s);
}

function closeReport() {
  reportOpen.value = false;
  reportSession.value = null;
  report.value = null;
  reportError.value = '';
  reportLoading.value = false;
}

function onKeydown(ev) {
  if (ev && ev.key === 'Escape' && reportOpen.value) closeReport();
}

onMounted(() => {
  load();
  window.addEventListener('keydown', onKeydown);
  unsub = onEvent((msg) => {
    if (msg && msg.type === 'session') {
      load(true);
      /* 弹窗开着时来场次事件（开始 / 结束 / 清理），把当前这场的复盘也跟着刷新 */
      if (reportOpen.value && reportSession.value) fetchReport(reportSession.value, true);
    }
  });
});
onUnmounted(() => {
  if (unsub) unsub();
  unsub = null;
  window.removeEventListener('keydown', onKeydown);
});
</script>

<style scoped>
.sess-wrap { max-height: none; }
.sess-pager { display: flex; align-items: center; gap: 8px; padding-top: 8px; }
.sess-table th, .sess-table td { white-space: nowrap; }
.sess-sub { color: var(--muted); font-size: 11px; margin-top: 2px; }
.sess-tag {
  display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px;
  border: 1px solid var(--border); color: var(--muted);
}
.sess-tag.live { color: var(--ok); border-color: rgba(16, 185, 129, .38); background: rgba(16, 185, 129, .08); }
.sess-nums { font-size: 12px; color: var(--text-dim); }
.sess-acts .btn { margin: 0 2px; }
.sess-live-row td { background: rgba(16, 185, 129, .04); }
.sess-ops-row td { background: var(--surface-2); padding: 6px 14px 10px; }
.sess-ops { display: flex; flex-direction: column; gap: 3px; }
.sess-op { font-size: 12px; color: var(--text-dim); display: flex; gap: 8px; align-items: baseline; }
.sess-op-time { color: var(--muted); font-size: 11px; }
.sess-op-detail { color: var(--muted); }
.sess-report-dlg { width: 920px; }
</style>
