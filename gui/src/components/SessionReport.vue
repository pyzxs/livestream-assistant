<template>
  <!-- 单场复盘内容（2026-12 用户：单场复盘从复盘总览页搬到直播场次列表，点右侧「复盘」弹窗查看）：
       统计口径全在后端 db.session_report，这里只做展示，不自己算。
       复盘总览（ReviewPanel）与场次弹窗（LiveSessionsPanel）共用这一份，别各自抄一份。 -->
  <div class="srep">
    <div v-if="loading" class="hint">正在生成单场复盘…</div>
    <div v-else-if="error" class="hint">读取单场复盘失败：{{ error }}</div>
    <div v-else-if="!report" class="hint">这一场还没有复盘数据</div>
    <template v-else>
      <div class="rev-cards">
        <div class="rev-card"><span class="k">时长</span><b>{{ durSec(report.duration) }}</b></div>
        <div class="rev-card"><span class="k">弹幕</span><b>{{ (report.kinds || {}).chat || 0 }}</b></div>
        <div class="rev-card"><span class="k">礼物</span><b>{{ (report.kinds || {}).gift || 0 }}</b></div>
        <div class="rev-card"><span class="k">点赞</span><b>{{ (report.kinds || {}).like || 0 }}</b></div>
        <div class="rev-card"><span class="k">进场</span><b>{{ (report.kinds || {}).member || 0 }}</b></div>
        <div class="rev-card"><span class="k">播报</span><b>{{ sumBroadcasts(report) }}</b></div>
      </div>
      <div class="rev-sec-title">每 5 分钟互动</div>
      <div v-if="!hasBuckets" class="hint">这一场还没有互动数据</div>
      <div v-else class="rev-chart" :title="'柱子越高，该 5 分钟内的弹幕+礼物+点赞越多'">
        <div v-for="b in report.buckets" :key="b.minute" class="rev-bar-wrap" :title="'第 ' + b.minute + ' 分钟起：弹幕 ' + b.chat + ' · 礼物 ' + b.gift + ' · 点赞 ' + b.like">
          <div class="rev-bar" :style="{ height: barH(b) + '%' }"></div>
          <div class="rev-bar-label mono">{{ b.minute }}′</div>
        </div>
      </div>
      <div class="rev-cols">
        <div class="rev-col">
          <div class="rev-sec-title">本场 top 观众</div>
          <div class="table-wrap">
            <div v-if="!(report.topFans || []).length" class="hint">还没有观众互动</div>
            <table v-else class="grid rev-top">
              <thead><tr><th>观众</th><th class="center">发言</th><th class="center">礼物</th></tr></thead>
              <tbody>
                <tr v-for="f in report.topFans" :key="f.user + f.userId">
                  <td>{{ f.user || '—' }}</td>
                  <td class="center">{{ f.chats }}</td>
                  <td class="center">{{ f.gifts }}<span v-if="f.giftTotal" class="rev-sub"> · {{ f.giftTotal }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="rev-col">
          <div class="rev-sec-title">本场 top 礼物</div>
          <div class="table-wrap">
            <div v-if="!(report.topGifts || []).length" class="hint">这一场还没收到礼物</div>
            <table v-else class="grid rev-top">
              <thead><tr><th>礼物</th><th class="center">次数</th><th class="center">数量</th></tr></thead>
              <tbody>
                <tr v-for="g in report.topGifts" :key="g.name">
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
</template>

<script setup>
import { computed } from 'vue';

const props = defineProps({
  report: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
});

// 连续桶里可能全是 0（只有空桶）：那也算「没有互动数据」，别画一排空柱子
const hasBuckets = computed(() => ((props.report && props.report.buckets) || [])
  .some((b) => Number(b && b.total) > 0));

function durSec(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return (h ? h + ' 小时 ' : '') + (h || m ? m + ' 分 ' : '') + r + ' 秒';
}

function sumBroadcasts(r) {
  const b = (r && r.broadcasts) || {};
  return Object.keys(b).reduce((n, k) => n + Number(b[k] || 0), 0);
}

function barH(b) {
  const max = Math.max(1, ...((props.report && props.report.buckets) || []).map((x) => x.total));
  return Math.max(2, Math.round((b.total / max) * 100));
}
</script>

<style scoped>
.srep { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.rev-cards { display: flex; flex-wrap: wrap; gap: 8px; }
.rev-card {
  display: flex; flex-direction: column; gap: 2px; min-width: 92px; padding: 8px 12px;
  border: 1px solid var(--border); border-radius: 8px; background: var(--surface);
}
.rev-card .k { font-size: 11px; color: var(--muted); }
.rev-card b { font-size: 18px; line-height: 1.1; }
.rev-sec-title {
  display: flex; align-items: center; gap: 8px; font-size: 12px; font-weight: 600;
  color: var(--text-dim); margin-top: 4px;
}
.rev-cols { display: flex; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.rev-col { flex: 1 1 300px; min-width: 260px; display: flex; flex-direction: column; gap: 6px; }
.rev-sub { color: var(--muted); font-size: 11px; font-weight: 400; }
.rev-chart {
  display: flex; align-items: flex-end; gap: 3px; height: 110px; padding: 4px 2px 0;
  border: 1px solid var(--border); border-radius: 8px; background: var(--surface); overflow-x: auto;
}
.rev-bar-wrap { display: flex; flex-direction: column; align-items: center; gap: 2px; min-width: 18px; flex: 1 0 18px; height: 100%; justify-content: flex-end; }
.rev-bar { width: 100%; border-radius: 3px 3px 0 0; background: linear-gradient(180deg, var(--accent, #38bdf8), rgba(56, 189, 248, .35)); min-height: 2px; }
.rev-bar-label { font-size: 9.5px; color: var(--muted); line-height: 1; }
</style>
