<template>
  <!-- 直播复盘（数据总览 + 场次复盘 + 粉丝档案）：
       数据来自本地库 events / broadcasts / live_sessions / fans / daily_stats，
       这里只做展示和粉丝备注维护；不在前端自己算统计口径。 -->
  <div class="panel rev-panel">
    <span class="panel-title">
      直播复盘
      <span class="actions">
        <span class="rev-tabs">
          <button class="btn small" :class="{ primary: tab === 'overview' }" @click="setTab('overview')">数据总览</button>
          <button class="btn small" :class="{ primary: tab === 'fans' }" @click="setTab('fans')">粉丝档案</button>
        </span>
        <select v-if="tab === 'overview'" v-model.number="days" class="rev-sel" title="统计范围" @change="loadOverview()">
          <option :value="7">近 7 天</option>
          <option :value="14">近 14 天</option>
          <option :value="30">近 30 天</option>
        </select>
        <button class="btn small icon-only" :disabled="loading" title="刷新" aria-label="刷新" @click="refresh()">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
      </span>
    </span>
    <div class="panel-hint">
      近 {{ days }} 天的互动数据与收入榜；单场复盘到「系统设置 › 直播场次」列表点右侧「复盘」弹窗查看；粉丝档案记录了每位观众的发言 / 礼物累计与主播备注，备注和标签会自动带进 AI 回复。
    </div>

    <!-- ── 数据总览 ── -->
    <div v-if="tab === 'overview'" class="rev-body">
      <div v-if="!overview" class="empty" style="padding: 20px 10px">
        <div class="t">暂无复盘数据</div>
        <div class="s">开始监听 / 开始播报后，弹幕、礼物和播报都会记到这里</div>
      </div>
      <template v-else>
        <div class="rev-cards">
          <div class="rev-card"><span class="k">弹幕</span><b>{{ overview.totals.messages || 0 }}</b></div>
          <div class="rev-card"><span class="k">礼物</span><b>{{ overview.totals.gifts || 0 }}</b></div>
          <div class="rev-card"><span class="k">点赞</span><b>{{ overview.totals.likes || 0 }}</b></div>
          <div class="rev-card"><span class="k">关注</span><b>{{ overview.totals.follows || 0 }}</b></div>
          <div class="rev-card"><span class="k">进场</span><b>{{ overview.totals.members || 0 }}</b></div>
          <div class="rev-card"><span class="k">粉丝团</span><b>{{ overview.totals.fansclub || 0 }}</b></div>
          <div class="rev-card"><span class="k">播报</span><b>{{ overview.totals.broadcasts || 0 }}</b></div>
          <div class="rev-card"><span class="k">活跃观众</span><b>{{ overview.activeFans || 0 }}</b></div>
          <div class="rev-card"><span class="k">粉丝档案</span><b>{{ overview.fanTotal || 0 }}</b></div>
          <div class="rev-card"><span class="k">场次</span><b>{{ overview.sessions ? overview.sessions.count : 0 }}</b>
            <span class="sub">{{ durSec(overview.sessions ? overview.sessions.duration : 0) }}</span>
          </div>
        </div>

        <div class="rev-sec-title">每日趋势</div>
        <div class="table-wrap rev-daily-wrap">
          <div v-if="!(overview.daily || []).length" class="hint">这个时间段还没有每日数据</div>
          <table v-else class="grid rev-daily">
            <thead>
              <tr>
                <th>日期</th>
                <th class="center">弹幕</th>
                <th class="center">礼物</th>
                <th class="center">点赞</th>
                <th class="center">关注</th>
                <th class="center">进场</th>
                <th class="center">粉丝团</th>
                <th class="center">播报</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in overview.daily" :key="row.date">
                <td class="mono">{{ row.date }}</td>
                <td class="center">{{ row.messages || 0 }}</td>
                <td class="center">{{ row.gifts || 0 }}</td>
                <td class="center">{{ row.likes || 0 }}</td>
                <td class="center">{{ row.follows || 0 }}</td>
                <td class="center">{{ row.members || 0 }}</td>
                <td class="center">{{ row.fansclub || 0 }}</td>
                <td class="center">{{ row.broadcasts || 0 }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="rev-cols">
          <div class="rev-col">
            <div class="rev-sec-title">互动最多的观众</div>
            <div class="table-wrap">
              <div v-if="!(overview.topFans || []).length" class="hint">还没有观众互动</div>
              <table v-else class="grid rev-top">
                <thead>
                  <tr><th>观众</th><th class="center">发言</th><th class="center">礼物</th><th>标签 / 备注</th></tr>
                </thead>
                <tbody>
                  <tr v-for="f in overview.topFans" :key="f.user + f.userId">
                    <td>
                      <div class="rev-name">{{ f.user || '—' }}</div>
                      <div v-if="f.userId" class="rev-sub mono">{{ f.userId }}</div>
                    </td>
                    <td class="center">{{ f.chats }}</td>
                    <td class="center">{{ f.gifts }}<span v-if="f.giftTotal" class="rev-sub"> · {{ f.giftTotal }}</span></td>
                    <td>
                      <span v-for="t in (f.tags || [])" :key="t" class="rev-tag">{{ t }}</span>
                      <span v-if="f.note" class="rev-note">{{ f.note }}</span>
                      <span v-if="!(f.tags || []).length && !f.note" class="muted">—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
          <div class="rev-col">
            <div class="rev-sec-title">收到的礼物（按数量）</div>
            <div class="table-wrap">
              <div v-if="!(overview.topGifts || []).length" class="hint">这个时间段还没收到礼物</div>
              <table v-else class="grid rev-top">
                <thead>
                  <tr><th>礼物</th><th class="center">次数</th><th class="center">数量</th></tr>
                </thead>
                <tbody>
                  <tr v-for="g in overview.topGifts" :key="g.name">
                    <td>{{ g.name }}</td>
                    <td class="center">{{ g.times }}</td>
                    <td class="center">{{ g.total }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </template>
    </div>

    <!-- ── 粉丝档案 ── -->
    <div v-else class="rev-body">
      <div class="rev-fans-bar">
        <input v-model="q" class="rev-search" type="search" placeholder="搜索昵称 / 用户 ID / 标签 / 备注"
               @keyup.enter="searchFans()" />
        <select v-model="sort" class="rev-sel" @change="searchFans()">
          <option value="last">最近活跃</option>
          <option value="active">活跃度最高</option>
          <option value="chat">发言最多</option>
          <option value="gift">礼物最多</option>
          <option value="first">最早认识</option>
        </select>
        <button class="btn small" @click="searchFans()">搜索</button>
        <span class="grow"></span>
        <span class="hint">共 {{ fanTotal }} 位观众</span>
      </div>
      <div class="table-wrap">
        <div v-if="!fans.length" class="empty" style="padding: 20px 10px">
          <div class="t">还没有粉丝档案</div>
          <div class="s">收到弹幕 / 礼物 / 关注后会自动建档，这里可以给观众写备注和标签</div>
        </div>
        <table v-else class="grid rev-fans">
          <thead>
            <tr>
              <th>观众</th>
              <th>标签</th>
              <th style="width: 150px">主播备注</th>
              <th class="center" style="width: 64px">发言</th>
              <th class="center" style="width: 64px">礼物</th>
              <th class="center" style="width: 64px">关注</th>
              <th class="center" style="width: 70px">粉丝团</th>
              <th style="width: 128px">最近活跃</th>
              <th class="center" style="width: 130px">操作</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="f in fans" :key="f.key">
              <tr>
                <td>
                  <div class="rev-name">{{ f.name || '—' }}</div>
                  <div v-if="f.key !== f.name" class="rev-sub mono">{{ f.key }}</div>
                </td>
                <td>
                  <span v-for="t in f.tags" :key="t" class="rev-tag">{{ t }}</span>
                  <span v-if="!f.tags.length" class="muted">—</span>
                </td>
                <td class="rev-note-cell">{{ f.note || '—' }}</td>
                <td class="center">{{ f.chatCount }}</td>
                <td class="center">{{ f.giftCount }}</td>
                <td class="center">{{ f.socialCount }}</td>
                <td class="center">{{ f.fansclubCount }}</td>
                <td class="mono">{{ fmt(f.lastSeen) }}</td>
                <td class="center">
                  <button class="btn small" @click="openFan(f)">{{ expanded === f.key ? '收起' : '详情 / 备注' }}</button>
                </td>
              </tr>
              <tr v-if="expanded === f.key" :key="'detail-' + f.key" class="rev-detail-row">
                <td colspan="9">
                  <div class="rev-detail">
                    <div class="rev-detail-info">
                      <div><b>{{ f.name || f.key }}</b> <span v-if="f.lastMessage" class="rev-sub">最近一句：{{ f.lastMessage }}</span></div>
                      <div class="rev-detail-meta">
                        <span>首次出现 {{ fmt(f.firstSeen) }}</span>
                        <span>累计互动 {{ (f.chatCount + f.giftCount + f.likeCount + f.socialCount + f.memberCount + f.fansclubCount) }} 次</span>
                      </div>
                      <div class="rev-detail-edit">
                        <label>标签 <input v-model="editTags" class="rev-input" placeholder="用逗号分隔，如：大哥, 老粉" /></label>
                        <label>备注 <textarea v-model="editNote" class="rev-textarea" rows="2" placeholder="主播自己记的备注，AI 回复时会带上"></textarea></label>
                        <div class="rev-detail-acts">
                          <button class="btn small primary" :disabled="saving" @click="saveFan(f)">保存</button>
                          <button class="btn small danger" @click="removeFan(f)">删除档案</button>
                        </div>
                      </div>
                    </div>
                    <div class="rev-detail-events">
                      <div class="rev-sec-title">最近事件</div>
                      <div v-if="detailLoading" class="hint">加载中…</div>
                      <div v-else-if="!detailEvents.length" class="hint">还没有事件记录</div>
                      <div v-else class="rev-event-list">
                        <div v-for="(e, i) in detailEvents" :key="i" class="rev-event">
                          <span class="mono rev-event-time">{{ fmt(e.ts) }}</span>
                          <span class="rev-event-kind">{{ KIND_LABEL[e.kind] || e.kind }}</span>
                          <span class="rev-event-text">{{ e.giftName ? (e.giftName + (e.giftCount ? ' ×' + e.giftCount : '')) : (e.content || '—') }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div class="rev-pager">
        <span class="hint">共 {{ fanTotal }} 位 · 第 {{ page }} / {{ pageCount }} 页</span>
        <span class="grow"></span>
        <button class="btn small" :disabled="page <= 1 || loading" @click="go(page - 1)">上一页</button>
        <button class="btn small" :disabled="page >= pageCount || loading" @click="go(page + 1)">下一页</button>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 直播复盘：数据总览 / 粉丝档案（单场复盘在直播场次列表的「复盘」弹窗，见 SessionReport.vue）。
 * - 统计口径全部在后端（db.report_overview / db.session_report / db.fan_list），这里不自己算；
 * - 粉丝备注保存走 POST /fans/update，刷新后立即回写列表里的那一行。 */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { api } from '../lib/http.js';
import { onEvent, modal, toast } from '../lib/store.js';
import { pad2 } from '../lib/util.js';
import UiIcon from './UiIcon.vue';

const KIND_LABEL = {
  chat: '弹幕', gift: '礼物', like: '点赞', social: '关注', member: '进场',
  fansclub: '粉丝团', emoji: '表情', room_stats: '房间统计', online_stats: '在线人数',
};

const tab = ref('overview');
const days = ref(7);
const loading = ref(false);

// 总览（单场复盘已搬到「系统设置 › 直播场次」列表的「复盘」弹窗，见 SessionReport.vue）
const overview = ref(null);

// 粉丝档案
const fans = ref([]);
const fanTotal = ref(0);
const page = ref(1);
const pageSize = 20;
const pageCount = computed(() => Math.max(1, Math.ceil(fanTotal.value / pageSize)));
const q = ref('');
const sort = ref('last');
const expanded = ref('');
const detailEvents = ref([]);
const detailLoading = ref(false);
const editNote = ref('');
const editTags = ref('');
const saving = ref(false);
let unsub = null;

function fmt(ts) {
  if (!ts) return '—';
  const d = new Date(Number(ts) * 1000);
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
    + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}

function durSec(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return (h ? h + ' 小时 ' : '') + (h || m ? m + ' 分 ' : '') + r + ' 秒';
}

function setTab(next) {
  tab.value = next === 'fans' ? 'fans' : 'overview';
  if (tab.value === 'fans' && !fans.value.length) loadFans();
}

async function loadOverview(silent = false) {
  loading.value = true;
  try {
    const r = (await api('GET', '/reports/overview?days=' + days.value)) || {};
    overview.value = r && r.ok ? r : null;
  } catch (err) {
    if (!silent) toast('读取复盘总览失败：' + err.message, 'err');
  } finally {
    loading.value = false;
  }
}

async function loadFans(silent = false) {
  loading.value = true;
  try {
    const r = (await api('GET', '/fans?q=' + encodeURIComponent(q.value.trim()) + '&sort=' + sort.value
      + '&limit=' + pageSize + '&offset=' + ((page.value - 1) * pageSize))) || {};
    fans.value = r.fans || [];
    fanTotal.value = Number(r.total != null ? r.total : fans.value.length);
    if (!fans.value.length && page.value > 1) {
      page.value = Math.max(1, pageCount.value);
      loading.value = false;
      return loadFans(silent);
    }
    if (expanded.value && !fans.value.some((f) => f.key === expanded.value)) expanded.value = '';
  } catch (err) {
    if (!silent) toast('读取粉丝档案失败：' + err.message, 'err');
  } finally {
    loading.value = false;
  }
}

function searchFans() {
  page.value = 1;
  expanded.value = '';
  loadFans();
}

function go(p_) {
  const next = Math.max(1, Math.min(pageCount.value, Number(p_) || 1));
  if (next === page.value) return;
  page.value = next;
  expanded.value = '';
  loadFans();
}

async function openFan(f) {
  if (expanded.value === f.key) {
    expanded.value = '';
    return;
  }
  expanded.value = f.key;
  editNote.value = f.note || '';
  editTags.value = (f.tags || []).join(', ');
  detailEvents.value = [];
  detailLoading.value = true;
  try {
    const r = (await api('GET', '/fans/detail?key=' + encodeURIComponent(f.key) + '&limit=30')) || {};
    detailEvents.value = r.events || [];
  } catch (err) {
    toast('读取粉丝详情失败：' + err.message, 'err');
  } finally {
    detailLoading.value = false;
  }
}

async function saveFan(f) {
  saving.value = true;
  try {
    const r = (await api('POST', '/fans/update', { key: f.key, note: editNote.value, tags: editTags.value })) || {};
    const updated = r.fan || {};
    const idx = fans.value.findIndex((x) => x.key === f.key);
    if (idx >= 0 && updated.key) fans.value.splice(idx, 1, updated);
    toast('已保存备注', 'ok');
  } catch (err) {
    toast('保存失败：' + err.message, 'err');
  } finally {
    saving.value = false;
  }
}

async function removeFan(f) {
  const ok = await modal({
    title: '删除粉丝档案',
    text: '删除「' + (f.name || f.key) + '」的档案？备注 / 标签 / 累计数据都会一起删掉，之后收到他的消息会重新建档。',
    okText: '删除',
  });
  if (!ok) return;
  try {
    await api('POST', '/fans/delete', { key: f.key });
    if (expanded.value === f.key) expanded.value = '';
    toast('已删除档案', 'ok');
    loadFans();
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

function refresh() {
  if (tab.value === 'fans') return loadFans();
  return loadOverview();
}

onMounted(() => {
  loadOverview();
  unsub = onEvent((msg) => {
    if (!msg || !msg.type) return;
    if (msg.type === 'session' && tab.value === 'overview') loadOverview(true);
  });
});
onUnmounted(() => {
  if (unsub) unsub();
  unsub = null;
});
</script>

<style scoped>
.rev-panel { min-width: 0; }
.rev-tabs { display: inline-flex; gap: 4px; margin-right: 8px; }
.rev-sel {
  height: 24px; font-size: 11.5px; border: 1px solid var(--border); border-radius: 5px;
  background: var(--surface); color: var(--text); padding: 0 6px;
}
.rev-body { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.rev-cards { display: flex; flex-wrap: wrap; gap: 8px; }
.rev-card {
  display: flex; flex-direction: column; gap: 2px; min-width: 92px; padding: 8px 12px;
  border: 1px solid var(--border); border-radius: 8px; background: var(--surface);
}
.rev-card .k { font-size: 11px; color: var(--muted); }
.rev-card b { font-size: 18px; line-height: 1.1; }
.rev-card .sub { font-size: 11px; color: var(--muted); }
.rev-sec-title {
  display: flex; align-items: center; gap: 8px; font-size: 12px; font-weight: 600;
  color: var(--text-dim); margin-top: 4px;
}
.rev-daily-wrap { max-height: 260px; }
.rev-cols { display: flex; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.rev-col { flex: 1 1 300px; min-width: 260px; display: flex; flex-direction: column; gap: 6px; }
.rev-name { font-weight: 600; }
.rev-sub { color: var(--muted); font-size: 11px; font-weight: 400; }
.rev-tag {
  display: inline-block; padding: 0 6px; margin: 0 3px 2px 0; border-radius: 999px;
  font-size: 11px; border: 1px solid var(--border); color: var(--text-dim);
}
.rev-note { color: var(--text-dim); font-size: 12px; }
.rev-note-cell { max-width: 180px; white-space: normal; word-break: break-all; font-size: 12px; }
.rev-fans-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rev-search {
  height: 26px; min-width: 220px; flex: 1 1 220px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--surface); color: var(--text); padding: 0 8px; font-size: 12px;
}
.rev-fans th, .rev-fans td { white-space: nowrap; }
.rev-detail-row td { background: var(--surface-2); padding: 8px 14px 10px; white-space: normal; }
.rev-detail { display: flex; gap: 16px; flex-wrap: wrap; align-items: flex-start; }
.rev-detail-info { flex: 1 1 320px; display: flex; flex-direction: column; gap: 6px; min-width: 280px; }
.rev-detail-meta { display: flex; gap: 12px; font-size: 11.5px; color: var(--muted); flex-wrap: wrap; }
.rev-detail-edit { display: flex; flex-direction: column; gap: 6px; }
.rev-detail-edit label { display: flex; flex-direction: column; gap: 3px; font-size: 11.5px; color: var(--muted); }
.rev-input, .rev-textarea {
  border: 1px solid var(--border); border-radius: 6px; background: var(--surface);
  color: var(--text); padding: 5px 8px; font-size: 12px; font-family: inherit;
}
.rev-textarea { resize: vertical; }
.rev-detail-acts { display: flex; gap: 6px; }
.rev-detail-events { flex: 1 1 280px; min-width: 240px; }
.rev-event-list { display: flex; flex-direction: column; gap: 2px; max-height: 190px; overflow-y: auto; }
.rev-event { display: flex; gap: 8px; align-items: baseline; font-size: 12px; }
.rev-event-time { color: var(--muted); font-size: 11px; flex: none; }
.rev-event-kind { color: var(--text-dim); flex: none; }
.rev-event-text { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rev-pager { display: flex; align-items: center; gap: 8px; padding-top: 4px; }
.muted { color: var(--muted); }
</style>
