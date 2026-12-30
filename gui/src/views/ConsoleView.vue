<template>
  <div class="page active console-page" :class="{ 'log-open': logOpen }">
    <!-- 1. 运行状态速览：一行铺满，扫一眼就知道整体状态 -->
    <div class="stat-grid console-stats">
      <div class="stat" :class="broadcastAny ? 'ok' : ''">
        <div class="k">播报</div>
        <div class="v small">{{ broadcastStatusText }}</div>
        <div class="sub" :title="currentText">{{ currentText }}</div>
      </div>
      <div class="stat" :class="sourceLevel" :title="srcTitle">
        <div class="k">直播源</div>
        <div class="v small">{{ sourceRunning ? '已连接' : '未连接' }}</div>
        <div class="sub">{{ srcText }}</div>
      </div>
      <div class="stat" :class="queueNum ? 'accent' : ''">
        <div class="k">播报队列</div>
        <div class="v">{{ queueNum }}</div>
        <div class="sub">{{ queueSummary }}</div>
      </div>
      <div class="stat" :class="videoState.running ? 'ok' : (videoState.enabled ? 'accent' : '')">
        <div class="k">视频画面</div>
        <div class="v small">{{ videoText }}</div>
        <div class="sub">{{ videoSub }}</div>
      </div>
    </div>

    <!-- 2. 播报操作条（单独包在 .console-top 里：整页 grid 行数写死 4 行，见 styles.css）。
         2026-12 用户圈图要求「本次已丢失 N 条」不要压在播报操作条上面，挪到页面底部
         （运行日志面板底部右侧）；"丢失"是事后统计，和日志放在一起看，横幅不再占顶部主视觉。 -->
    <div class="console-top">
      <!-- 播报操作：开播 / 停播只在顶栏那一个入口，这里只放中控专属动作
           （同样的开关放两处，主播永远在猜该点哪个） -->
      <div class="panel console-bar">
      <span class="cb-title">播报操作</span>
      <button class="btn small" title="测试播报：每次随机念一句，确认声音、音色和断句是否正常" aria-label="测试播报" @click="testBroadcast">测试播报</button>
      <span class="sep"></span>
      <button class="btn small" title="刷新队列" aria-label="刷新队列" @click="refreshQueue(true)">刷新队列</button>
      <!-- 暂停 / 继续只管队列：播报器保持 running（右上角仍是「停止直播」），队列暂停期间不消耗新条目 -->
      <button class="btn small" :class="{ primary: paused }" :disabled="!queueRunning" :title="paused ? '继续队列：接着播队列里剩下的（直播状态不变）' : '暂停队列：当前这句念完就停，队列内容一条不删；不影响右上角开始 / 停止直播'" :aria-label="paused ? '继续队列' : '暂停队列'" @click="paused ? resumeQueue() : pauseQueue()">{{ paused ? '继续队列' : '暂停队列' }}</button>
      <span class="sep"></span>
      <button class="btn small" title="清空队列" aria-label="清空队列" @click="clearQueue">清空队列</button>
      <label class="switch" title="自动话术播报直接丢弃，礼物/弹幕回复照旧出声">
        <input type="checkbox" :checked="suppressOn('script')" @change="toggleSuppress('script', $event.target.checked)" />
        <span class="track"></span>抑制话术
      </label>
      <label class="switch" title="AI 回复（弹幕问答）直接丢弃；礼物回复、关键词回复照旧出声，也不影响直播话术">
        <input type="checkbox" :checked="suppressOn('ai_reply')" @change="toggleSuppress('ai_reply', $event.target.checked)" />
        <span class="track"></span>抑制AI回复
      </label>
      </div>
    </div>

    <!-- 3. 主区：左边队列（吃掉剩余宽度与高度），右栏回避/效果/优先级
         设备选择是一次性配置、不随开播变，已搬到「系统设置 › 音频设备」 -->
    <div class="console-main">
      <!-- 队列管理（用户 2026-12：标题去掉「音频」二字，这里也会排队视频/话术等条目） -->
      <div class="panel console-queue">
        <span class="panel-title">
          队列管理
          <span class="actions">
            <span class="tag">{{ queueModeLabel }}</span>
            <span class="tag">{{ queueSummary }}</span>
          </span>
        </span>
        <div class="table-wrap">
          <table class="grid">
            <thead>
              <tr>
                <th style="width: 96px">事件</th><th>内容</th>
                <th class="center" style="width: 126px" title="分阶段显示：刚进来 = 大模型；转音频 = 声音克隆服务商；口型同步 = 数字人服务商；完成 / 播放中保留最后那家">服务商</th>
                <th class="center" style="width: 64px" title="文本 = 先做文本转语音；音频 = 现成音频直接播；视频 = 交给绿幕窗口">类型</th>
                <th class="center" style="width: 70px">优先级</th>
                <th class="center" style="width: 74px">状态</th>
                <th class="center" style="width: 70px">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="q in queue" :key="q.id === undefined ? q.text : q.id">
                <td>{{ q.label }}</td>
                <td>
                  <!-- AI 回复这一行要同时看清「在回哪条弹幕」和「回复了什么」，其余类型仍只显示播报内容 -->
                  <div v-if="q.askText" class="q-dialog">
                    <div class="q-ask" :title="'用户弹幕' + (q.askUser ? '（' + q.askUser + '）' : '') + '：' + q.askText">
                      <span class="q-ask-tag">弹幕</span>
                      <span v-if="q.askUser" class="q-ask-user">{{ q.askUser }}：</span><span class="q-ask-text">{{ q.askText }}</span>
                    </div>
                    <div class="q-reply" :title="'回复：' + q.text">
                      <span class="q-reply-tag">回复</span><span class="q-reply-text">{{ q.text }}</span>
                    </div>
                  </div>
                  <template v-else>{{ q.text }}</template>
                </td>
                <td class="center q-channel-cell">
                  <!-- 2026-11-28 用户：这一列要分阶段说话——
                       刚进来（排队中）= 大模型服务商；转音频 = 声音克隆服务商；
                       口型同步 / 播放中 / 完成 = 数字人服务商（没有就保留转音频那家），不再显示「—」 -->
                  <span v-if="q.providerNow" class="q-channel-name" :title="q.providerTitle">{{ q.providerNow }}</span>
                  <span v-else class="q-channel-pending" title="还没分配服务商">—</span>
                </td>
                <td class="center">
                  <span class="q-media-label" :class="'is-' + q.media" :title="q.mediaText">{{ q.mediaLabel }}</span>
                </td>
                <td class="center">{{ q.priority }}</td>
                <td class="center" :class="'q-' + q.state">{{ q.stateText }}</td>
                <td class="center">
                  <button
                    class="icon-btn danger"
                    :disabled="q.id === currentId || q.id === undefined"
                    :title="q.id === currentId ? '正在合成或播放，不能删除' : '只删这一条，不影响别的队列条目'"
                    aria-label="删除"
                    @click="removeQueueItem(q)"
                  ><UiIcon name="trash" /><span class="icon-label">删除</span></button>
                </td>
              </tr>
              <tr v-if="!queue.length">
                <td colspan="7">
                  <div class="empty">
                    <div class="t">队列是空的</div>
                    <div class="s">弹幕触发回复或话术播放后，文本 / 音频 / 视频内容会排队出现在这里</div>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="console-side">
        <!-- 音频回避（要靠麦克风电平，留在中控） -->
        <div class="panel">
          <span class="panel-title">音频回避</span>
          <div class="row" style="margin-bottom: 10px">
            <label class="switch"><input v-model="duckEnabled" type="checkbox" /><span class="track"></span>启用音频回避</label>
          </div>
          <div class="form-grid">
            <div class="field">
              <span class="lbl">阈值 (dB)</span>
              <NumInput :model-value="numVal('audio.duck.threshold')" :step="1" integer @update:model-value="setNum('audio.duck.threshold', $event, 'i')" />
            </div>
            <div class="field">
              <span class="lbl">压低 (%)</span>
              <NumInput :model-value="numVal('audio.duck.reduction')" :step="5" integer @update:model-value="setNum('audio.duck.reduction', $event, 'i')" />
            </div>
            <div class="field">
              <span class="lbl">延时 (秒)</span>
              <NumInput :model-value="numVal('audio.duck.delay')" :step="0.1" @update:model-value="setNum('audio.duck.delay', $event, 'f')" />
            </div>
          </div>
          <!-- 电平条：只看「当前电平 -42.3 dB」这种数字，主播判断不出麦克风到底收不收到声；
               带一条阈值竖线的条子，开口就看得出来越过没越过。刻度按 dBFS 线性铺 -60 → 0
               （按线性幅度铺的话 -40 dB 只剩 1%，正常说话条子永远是空的）。 -->
          <div class="mic-meter" :class="{ live: micRunning, hot: micHot }">
            <div class="mic-meter-head">
              <span class="mic-meter-k">麦克风电平<span v-if="micHot" class="mic-meter-tag">说话中</span></span>
              <span class="mic-meter-v">{{ micValueText }}</span>
            </div>
            <div
              class="mic-meter-track"
              :title="'阈值 ' + thrDb + ' dB：电平越过这条竖线就算你在说话，播报音量自动压低 ' + duckReduction + '%'"
            >
              <div class="mic-meter-fill" :style="{ width: micPct + '%' }"></div>
              <span class="mic-meter-thr" :style="{ left: thrPct + '%' }"></span>
            </div>
            <div class="mic-meter-foot">{{ micFoot }}</div>
          </div>
        </div>

        <!-- 音频效果控制 -->
        <div class="panel">
          <span class="panel-title">音频效果控制</span>
          <div class="form-grid">
            <div class="field">
              <span class="lbl" title="对所有播报再乘一层倍率：素材 / 关键词音频和 AI 合成语音都按它变速（克隆管理里的语速已合并到这里）。改完点「应用」立刻生效（缓存按语速分开，不重放老音频）">整体语速（0.5 ~ 2.0）</span>
              <NumInput :model-value="numVal('audio.effects.speed')" :step="0.05" :min="0.5" :max="2" @update:model-value="setSpeed($event)" />
            </div>
            <div class="field">
              <span class="lbl" title="播放期的整体音量；音频回避压低音量时还会再乘一次。合成时烧进 wav 的音量在「设置 → 克隆管理」，两件事">播放音量（0 ~ 2.0）</span>
              <NumInput :model-value="numVal('audio.effects.volume')" :step="0.05" :min="0" :max="2" @update:model-value="setNum('audio.effects.volume', $event, 'f')" />
            </div>
            <div class="field">
              <span class="lbl">语速抖动（0 ~ 30%）</span>
              <NumInput :model-value="jitterPct('audio.speed_jitter')" :step="1" :min="0" :max="30" integer @update:model-value="setJitter('audio.speed_jitter', $event)" />
            </div>
            <div class="field">
              <span class="lbl">音量抖动（0 ~ 30%）</span>
              <NumInput :model-value="jitterPct('audio.volume_jitter')" :step="1" :min="0" :max="30" integer @update:model-value="setJitter('audio.volume_jitter', $event)" />
            </div>
          </div>
          <!-- 2026-12-03 用户圈图：这一栏的灰字说明去掉，只留输入框和按钮 -->
          <div class="btnrow" style="margin-top: 10px">
            <button class="icon-btn" title="应用" aria-label="应用" @click="fxApply"><UiIcon name="check" /><span class="icon-label">应用</span></button>
            <button class="icon-btn" title="重置" aria-label="重置" @click="fxReset"><UiIcon name="undo" /><span class="icon-label">重置</span></button>
            <label class="switch" title="每条播报的语速/音量在抖动范围内随机浮动，避免听起来机械">
              <input type="checkbox" :checked="jitterOn" @change="setJitterEnabled($event.target.checked)" />
              <span class="track"></span>随机变化
            </label>
          </div>
        </div>

        <!-- 音频优先级：一行一个「名称 + 数字」，比表格省一半高度 -->
        <div class="panel console-prio">
          <span class="panel-title">
            音频优先级
            <span class="actions"><span class="tag" title="每一格是一个独立的播报类型；数字越大越先播。左右两列只是排版，不是开关、也不会联动。">每类独立 · 数字越大越优先</span></span>
          </span>
          <div class="prio-grid">
            <label v-for="row in prioRows" :key="row.key" class="prio-item" :title="row.label">
              <span class="prio-k">{{ row.label }}</span>
              <NumInput :model-value="row.value" :step="1" :min="1" integer @update:model-value="setPriority(row.key, $event)" />
            </label>
            <div v-if="!prioRows.length" class="hint">暂无优先级配置</div>
          </div>
        </div>
      </div>
    </div>

    <!-- 4. 底部：运行日志（整行铺满） -->
    <div class="console-bottom">
      <!-- 运行日志 -->
      <div class="panel console-log">
        <span class="panel-title">
          运行日志
          <span class="actions">
            <span class="hint">最近 {{ logs.length }} 条</span>
            <button
              class="icon-btn"
              :title="logOpen ? '收起运行日志' : '展开运行日志（更高，能多看几行）'"
              :aria-label="logOpen ? '收起' : '展开'"
              @click="toggleLogOpen"
            ><UiIcon :name="logOpen ? 'chevron-up' : 'chevron-down'" /><span class="icon-label">{{ logOpen ? '收起' : '展开' }}</span></button>
          </span>
        </span>
        <div class="row" style="margin-bottom: 8px">
          <button class="icon-btn" title="刷新日志" aria-label="刷新日志" @click="loadLogs"><UiIcon name="refresh" /><span class="icon-label">刷新日志</span></button>
          <button class="icon-btn" title="清空日志" aria-label="清空日志" @click="clearLogs"><UiIcon name="trash" /><span class="icon-label">清空日志</span></button>
          <label class="switch"><input v-model="logAuto" type="checkbox" /><span class="track"></span>自动滚动</label>
        </div>
        <div ref="logWrap" class="table-wrap logbox">
          <div v-if="!logs.length" class="empty">
            <div class="t">还没有日志</div>
            <div class="s">开始语音播报后，运行记录会实时追加到这里</div>
          </div>
          <div v-for="(l, i) in logs" :key="i" class="log-line">
            <span class="ts">{{ l.time || '' }}</span>{{ l.message || '' }}
          </div>
        </div>
        <!-- 丢弃统计挪到日志区底部右侧（2026-12 用户圈图要求）：只在有丢弃时出现，正常不占高度 -->
        <div v-if="dropTotal" class="hint drop-warn" :title="dropTitle">
          本次已丢失 {{ dropTotal }} 条：消息总线 {{ dropBus }} · 播报队列 {{ dropBroadcast }} · 写库 {{ dropDb }}{{ dropFailed ? '（失败 ' + dropFailed + '）' : '' }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 中控台：音频设备 / 音频回避 / 音频效果 / 优先级 / 播报队列 / 运行状态 / 运行日志。
 * 对应旧的 web/app.js（已移除）的 loadDevices + renderPriority + renderQueue + refreshStatus。 */
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { useConsoleMic } from '../lib/console-mic.js';
import { state, toast, onEvent, flushSave } from '../lib/store.js';
import { getPath, setPath, clampInt, clampNum } from '../lib/util.js';
import { startWallPoll, stopWallPoll, videoQueueOn } from '../lib/videoWall.js';
import UiIcon from '../components/UiIcon.vue';
import NumInput from '../components/NumInput.vue';

const MAX_LOGS = 200;

/* ───────────── 运行状态 ───────────── */
const sourceRunning = computed(() => !!getPath(state.status, 'source.running'));
/* 语音播报 / 视频播报任一在跑都不算「已停止」。
 * 2026-12-25 用户：窗口的显示 / 隐藏不算播报状态变化——这里用 videoQueueOn（播报器在跑且
 * mode=video），不再用 wallShown（窗口开着 / 藏着）。 */
const audioOn = computed(() => !!(state.light.broadcasting && state.light.broadcastMode !== 'video'));
const queueModeLabel = computed(() => (state.light.broadcastMode === 'video' ? '视频队列' : '音频队列'));
/* 丢弃计数来自 /status/light 的 drops 段。count 只在真的丢过时才 > 0，正常运行时整行不渲染。 */
const drops = computed(() => (state.light && state.light.drops) || {});
const dropBus = computed(() => Number((drops.value.bus || {}).dropped || 0));
const dropBroadcast = computed(() => Number((drops.value.broadcast || {}).dropped || 0));
const dropDb = computed(() => Number((drops.value.db || {}).dropped || 0));
const dropFailed = computed(() => Number((drops.value.db || {}).failed || 0));
/* 失败也算丢失（没写进库），否则「只有 failed」时这一行不出现 */
const dropTotal = computed(() => dropBus.value + dropBroadcast.value + dropDb.value + dropFailed.value);
const dropTitle = computed(() => {
  const parts = [];
  if (dropBus.value) parts.push('消息总线：前端消费不过来时丢弃最旧的消息（WS 队列 500 条）');
  if (dropBroadcast.value) parts.push('播报队列：未开播 / 冷却 / 重复 / 排队超时 / 队列满被丢弃的播报');
  if (dropDb.value) parts.push('写库：后台写队列满（20000 条）时丢弃的事件');
  if (dropFailed.value) parts.push('写库失败：坏数据或数据库不可写');
  return parts.join('；') || '本次运行没有丢弃';
});
const broadcastAny = computed(() => !!(audioOn.value || videoQueueOn.value));
const broadcastStatusText = computed(() => {
  const audio = !!audioOn.value;
  const video = !!videoQueueOn.value;
  if (audio && video) return '播报中';
  if (audio) return '语音播报中';
  if (video) return '视频播报中';
  return '已停止';
});
/* 直播源健康（P1-2）：后端 SourceManager.health() 给出事件数 / 重连次数 / 空闲秒数 / 断流告警，
 * 中控台只读展示；断流自动切换与礼物漏收告警由后端做，这里给出可读状态与告警悬停。 */
const srcHealth = computed(() => {
  const src = getPath(state.status, 'source') || {};
  return (src && src.health) || {};
});
const sourceLevel = computed(() => {
  if (!sourceRunning.value) return 'err';
  const lvl = srcHealth.value.level;
  return lvl === 'warn' ? 'accent' : (lvl === 'down' ? 'err' : 'ok');
});
const srcTitle = computed(() => {
  const h = srcHealth.value;
  const list = Array.isArray(h.alerts) ? h.alerts : [];
  if (!list.length) return '直播源健康：正常';
  return '最近告警：\n' + list.map((a) => a.message || String(a)).join('\n');
});
const srcText = computed(() => {
  const src = getPath(state.status, 'source') || {};
  if (!src.running) return '未连接直播源';
  const h = srcHealth.value;
  const parts = ['直播源 ' + (src.label || '')];
  if (h.events !== undefined) parts.push('事件 ' + (h.events || 0));
  if (h.reconnects) parts.push('重连 ' + h.reconnects);
  if (h.stalled) parts.push('疑似断流');
  else if (h.idleSeconds !== undefined && h.idleSeconds > 5) parts.push('空闲 ' + Math.round(h.idleSeconds) + 's');
  return parts.join(' · ');
});
/* 「视频画面」要分三种状态：真的在放 / 音画同步开着但还没轮到 / 根本没开。
 * 以前只判断 running，于是主播明明打开了音画同步，看到的一直是「未运行」，以为坏了。 */
const videoState = computed(() => {
  const v = getPath(state.status, 'video') || (state.light && state.light.video) || {};
  const confOn = !!getPath(state.cfg, 'video_sync.enabled');
  return {
    running: !!v.running,
    enabled: v.enabled === undefined ? confOn : !!v.enabled,
    current: v.current || '',
  };
});
const videoText = computed(() => {
  const s = videoState.value;
  if (s.running) return s.current ? '播放中 ' + s.current : '播放中';
  return s.enabled ? '已开启 · 待触发' : '未开启';
});
const videoSub = computed(() => {
  const s = videoState.value;
  if (s.running) return '音画同步 · 正在放画面';
  if (s.enabled) return '念到带 {变量} 的话术，或弹幕里点名变量，才切画面';
  return '到「直播间 › 画面」打开';
});
/* 绿幕画面窗口（Electron 子窗口 /wall）的「视频播报 / 停止视频播报」按钮：
 * 状态和逻辑放在 src/lib/videoWall.js —— 顶栏也放了一颗同样的按钮（用户要求「停止播报后面要有一个」），
 * 两边共用一份状态才不会一边写「隐藏」一边还写「打开」。 */

/* 「播报」状态卡的副标题：后端 `/api/status/light` 的 current 是 Outbound.to_dict()
 * 的整条对象（{id, category, text, priority, source, state, ts}），直接插值会被 Vue
 * 序列化成一段 JSON（{"id":77,"category":"ai_reply",…}）铺在卡片上，主播看不懂也没用。
 * 这里只取 text 正文压成一行，和队列表「内容」列说的是同一件事。 */
const currentText = computed(() => {
  const cur = (state.light && state.light.current) || null;
  const raw = typeof cur === 'string' ? cur : (cur && cur.text) || '';
  const text = String(raw).replace(/\s+/g, ' ').trim();
  if (!text) return '当前没有在播内容';
  return text.length > 40 ? text.slice(0, 40) + '…' : text;
});

const { duckEnabled, micStatus, micRunning, micError, thrDb, duckReduction, dbToPct,
  micPct, thrPct, micHot, micValueText, micFoot, startMicPoll, stopMicPoll } = useConsoleMic({ state, api, getPath, setPath });

/* ───────────── 数值输入 ───────────── */
function numVal(path) {
  const v = getPath(state.cfg, path);
  return v === undefined || v === null ? '' : v;
}

function setNum(path, raw, kind) {
  if (raw === '' || raw === null || raw === undefined) return; // 与旧前端一致：清空不写
  setPath(state.cfg, path, kind === 'i' ? clampInt(raw, 0) : clampNum(raw, 0));
}

/* 整体语速（audio.effects.speed）：对所有播报生效的倍率。只收 0.5~2.0，
 * 0 / 负数进配置会让 ffmpeg 的 atempo 直接报错，整条播报就没声了。 */
function setSpeed(raw) {
  if (raw === '' || raw === null || raw === undefined) return;   // 清空不写，与 setNum 一致
  const v = Math.max(0.5, Math.min(2, clampNum(raw, 1)));
  setPath(state.cfg, 'audio.effects.speed', Math.round(v * 100) / 100);
}

/* ───────────── 音频效果 ───────────── */
/* 随机变化：抖动用后端 audio.random_enabled + speed_jitter/volume_jitter 实现，
 * 不再像旧前端那样把 audio.effects.speed 改成一个随机值（那是一次性的、还会污染配置）。 */
const jitterOn = computed(() => !!getPath(state.cfg, 'audio.random_enabled'));

/* 后端存 0~0.3 的比例，界面按百分比显示 */
function jitterPct(path) {
  const v = Number(getPath(state.cfg, path));
  return Number.isFinite(v) && v > 0 ? Math.round(v * 100) : 0;
}

async function setJitterEnabled(on) {
  setPath(state.cfg, 'audio.random_enabled', !!on);
  await nextTick();
  await flushSave();
  toast(on ? '已开启语速/音量随机变化' : '已关闭随机变化', 'ok');
}

async function setJitter(path, raw) {
  if (raw === '' || raw === null || raw === undefined) return;   // 清空不写，与 setNum 一致
  const pct = Math.max(0, Math.min(30, clampInt(raw, 0)));        // 界面 0~30% → 后端 0~0.3
  setPath(state.cfg, path, pct / 100);
  await nextTick();
  await flushSave();
}

async function fxApply() {
  await nextTick();
  await flushSave();
  toast('音频效果已应用', 'ok');
}

async function fxReset() {
  setPath(state.cfg, 'audio.effects.speed', 1);
  setPath(state.cfg, 'audio.effects.volume', 1);
  setPath(state.cfg, 'audio.speed_jitter', 0.06);
  setPath(state.cfg, 'audio.volume_jitter', 0.08);
  await nextTick();
  await flushSave();
  toast('已重置为默认值（语速/音量 1.0，抖动 6% / 8%）', 'ok');
}

/* ───────────── 音频优先级 ───────────── */
const prioRows = computed(() => {
  const prio = getPath(state.cfg, 'audio.priority') || {};
  const cats = (state.meta && state.meta.categories) || {};
  return Object.keys(prio).map((key) => ({ key: key, label: cats[key] || key, value: prio[key] }));
});

function setPriority(key, raw) {
  if (raw === '' || raw === null || raw === undefined) return;
  const prio = Object.assign({}, getPath(state.cfg, 'audio.priority') || {});
  prio[key] = clampInt(raw, 3);
  setPath(state.cfg, 'audio.priority', prio);
}


/* ───────────── 播报队列 ───────────── */
const queue = ref([]);
const queueSizeLocal = ref(0);
const playingOverride = ref('');
/* 当前条目（已经出队、正在合成或正在出声的那条）：它不在后端队列里，删不掉 */
const currentId = ref(null);

const queueSizeText = computed(() => {
  const l = state.light || {};
  return l.queueSize === undefined || l.queueSize === null ? queueSizeLocal.value : l.queueSize;
});

/* 状态卡用：队列条数按 light/本地缓存二选一，避免 0 与 undefined 混着显示 */
const queueNum = computed(() => Number(queueSizeText.value || 0));
const queueSummary = computed(() => {
  if (playingOverride.value) return playingOverride.value;
  const l = state.light || {};
  const cur = l.current && (l.current.text || l.current);
  return '队列 ' + (queueSizeText.value || 0) + ' · 播放中 ' + (cur ? String(cur).slice(0, 20) : '-');
});

/* 队列条目状态：后端 Outbound.state → 界面中文，前四个就是队列管理的四个状态。
   排队中 = 还在队列里等 → 请求中 = 正在文本转语音 → 请求完成 = 语音已生成、等出声
   → 播放中 = 正在播放语音。done/error/dropped 是播完之后的历史记录。 */
const QUEUE_STATE_LABELS = {
  queued: '排队中',
  requesting: '转音频请求中',
  ready: '转音频请求完成',
  /* 2026-12 用户：「这个状态要加上数字人渲染 / 数字人渲染完成」——视频队列里这条交给数字人
     预合成 / 渲染 mp4 的过程，队列状态就写「数字人渲染中 / 数字人渲染完成」（原来是「请求」） */
  digital: '数字人渲染中',
  digital_ready: '数字人渲染完成',
  playing: '播放中',
  done: '已播完',
  error: '失败',
  dropped: '已丢弃',
};

function stateLabel(s) {
  return QUEUE_STATE_LABELS[s] || '排队中';
}

/* 队列「类型」列：文本 / 音频 / 视频，判定只在后端 Outbound.to_dict() 的 media 里。 */
const QUEUE_MEDIA_LABEL = { text: '文本', audio: '音频', video: '视频' };
const QUEUE_MEDIA_TEXT = {
  text: '文本：入队后先做文本转语音，合成好才出声',
  audio: '音频：现成音频文件，入队后直接播，不用等合成',
  video: '视频：交给绿幕窗口播放，不占 TTS 合成',
};

/* 话术轮播的取材来源（后端 Outbound.scriptFrom = ScriptLoop 的 meta.from）：
 * 队列「事件」列原来一律显示「直播话术」，用户在轮播池里改完话术、排队里却是
 * 话术条目里那句老的，看不出播的到底是哪一份（2026-12 用户反馈）。 */
const SCRIPT_FROM_LABEL = {
  pool: '轮播池',
  items: '话术条目',
  library: '话术库',
  auto: '自动来源',
};

/* 服务商显示名：轮播通道只带引擎键（kokoro / moss_tts / custom_ab12…），
 * 用后端 meta.services（TTS_SERVICES + 自定义服务商的平台名称）翻成中文名。 */
function providerLabel(key) {
  const dict = (state.meta && state.meta.services) || {};
  return String(dict[key] || key || '').trim();
}
function queueRow(item, priority) {
  const labels = (state.meta && state.meta.categories) || {};
  // media 只有后端 Outbound.to_dict() 有；旧缓存里的半截对象一律当文本
  const media = ['audio', 'video'].includes(item.media) ? item.media : 'text';
  const channel = item.channel || '';
  const channelService = item.channelService || '';
  const channelVoice = item.channelVoice || '';
  const channelDetail = [channelService, channelVoice].filter(Boolean).join(' · ');
  /* 这一列显示服务商（用户 2026-12：没有「服务」的概念，队列里直接显示服务商） */
  const channelProvider = providerLabel(channelService);
  const channelTitle = [
    channelProvider ? '服务商：' + channelProvider : '',
    channelVoice ? '音色：' + channelVoice : '',
    channel ? '通道：' + channel : '',
    item.channelUrl || '',
  ].filter(Boolean).join('\n');
  const globalProvider = providerLabel((state.cfg && state.cfg.tts && state.cfg.tts.current_service) || '');
  const globalTitle = globalProvider
    ? '未启用多通道池：使用全局引擎（' + globalProvider + '）'
    : '未启用多通道池：使用全局引擎 / 回复专用引擎';

  /* 2026-11-28 用户：队列「服务商」按阶段显示
   *   刚进来（queued）        → 大模型（这条是谁写的）
   *   转音频（requesting）    → 声音克隆服务商
   *   口型同步（digital*）    → 数字人服务商
   *   转音频完成 / 播放中 / 已播完 → 保留最后那家（数字人接过就显示数字人），不再显示「—」
   */
  const aiModel = String(item.aiModel || '');
  const aiProvider = String(item.aiProvider || '');
  const dhProvider = String(item.dhProvider || '');
  const aiText = aiProvider || aiModel;
  const ttsText = channelProvider || (channel ? String(channel) : '') || globalProvider;
  const st = item.state || 'queued';
  let providerNow = '';
  let providerTitle = '';
  if (st === 'queued') {
    providerNow = aiText;
    providerTitle = aiText ? '大模型：' + aiText + (aiModel && aiProvider && aiModel !== aiProvider ? '（' + aiModel + '）' : '') : '';
  } else if (st === 'requesting') {
    providerNow = ttsText;
    providerTitle = channelTitle || (ttsText ? '声音克隆服务商：' + ttsText : '');
  } else if (st === 'digital' || st === 'digital_ready') {
    providerNow = dhProvider || ttsText;
    providerTitle = '数字人服务商：' + (dhProvider || ttsText);
  } else {
    /* ready / playing / done：数字人接过就显示它，否则还是 TTS 那家 */
    providerNow = dhProvider || ttsText;
    providerTitle = dhProvider ? '数字人服务商：' + dhProvider : (ttsText ? '声音克隆服务商：' + ttsText : '');
  }
  const baseLabel = labels[item.category] || item.category || '-';
  const fromLabel = item.category === 'script' ? (SCRIPT_FROM_LABEL[item.scriptFrom] || '') : '';
  /* AI 回复的触发弹幕：后端 Outbound.to_dict() 从 meta 带出的 user / userMessage。
     只有 ai_reply 这一类显示「弹幕 → 回复」两行，别的类型（关键词 / 礼物 / 欢迎…）
     照旧只显示播报内容。 */
  const askText = item.category === 'ai_reply' ? String(item.userMessage || '') : '';
  return {
    id: item.id,
    label: fromLabel ? baseLabel + ' · ' + fromLabel : baseLabel,
    text: item.text || '',
    askUser: askText ? String(item.user || '') : '',
    askText,
    priority: priority === undefined ? '-' : priority,
    media,
    mediaLabel: QUEUE_MEDIA_LABEL[media] || '文本',
    mediaText: QUEUE_MEDIA_TEXT[media],
    state: item.state || 'queued',
    stateText: stateLabel(item.state),
    channel,
    channelService,
    channelVoice,
    channelDetail,
    channelProvider,
    channelTitle,
    globalProvider,
    globalTitle,
    aiModel,
    aiProvider,
    dhProvider,
    providerNow,
    providerTitle,
  };
}

/* 队列条数同时写本地缓存与 light：状态卡/标题 tag 都读 light，别等下一次 2.5s 轮询才更新 */
function setQueueSize(size) {
  if (typeof size !== 'number') return;
  queueSizeLocal.value = size;
  if (state.light) state.light.queueSize = size;
}

/* 入队抑制：被抑制的播报类型（后端 POST /broadcast/suppress 与 /status 都带回这个列表） */
const suppressedKinds = ref([]);
const SUPPRESS_LABELS = { script: '话术', ai_reply: 'AI回复', timer: '定时播报' };

function applySuppressed(list) {
  suppressedKinds.value = Array.isArray(list) ? list.slice() : [];
}

function suppressOn(kind) {
  return suppressedKinds.value.includes(kind);
}

async function toggleSuppress(kind, on) {
  const label = SUPPRESS_LABELS[kind] || kind;
  try {
    const r = await api('POST', '/broadcast/suppress', { kinds: [kind], enabled: !!on });
    applySuppressed((r && r.suppressed) || []);
    toast(on ? '已抑制' + label + '播报' : '已恢复' + label + '播报', on ? 'warn' : 'ok');
  } catch (err) {
    toast('切换抑制失败：' + err.message, 'err');
    refreshQueue(true);           // 失败时按后端实际状态回填，别让开关谎报
  }
}

function applyQueue(b) {
  applySuppressed((b && b.suppressed) || []);
  const rows = [];
  const cur = b && b.current;
  currentId.value = cur && cur.id !== undefined ? cur.id : null;
  if (cur) rows.push(queueRow(cur, cur.priority));
  ((b && b.queue) || []).forEach((entry) => {
    rows.push(queueRow((entry && entry.item) || {}, entry && entry.priority));
  });
  queue.value = rows;
  setQueueSize((b && b.queueSize) || 0);
}

/* 新入队的一条：插在「当前条目」之后，按优先级从高到低就位（和后端堆顺序一致） */
function insertQueueRow(item) {
  if (!item || item.id === undefined) return;
  if (queue.value.some((row) => row.id === item.id)) {
    patchQueueRow(item);
    return;
  }
  const row = queueRow(item, item.priority);
  const prio = Number(row.priority);
  let at = queue.value.length;
  if (Number.isFinite(prio)) {
    for (let i = 1; i < queue.value.length; i += 1) {
      const p = Number(queue.value[i].priority);
      if (Number.isFinite(p) && p < prio) {
        at = i;
        break;
      }
    }
  }
  queue.value.splice(at, 0, row);
}

/* 只有一条能是「播放中」：新的行开始playing时，把之前还挂着 playing 的行改成「已播完」，
 * 免得漏掉一条 play_done 事件时队列里同时亮着好几行「播放中」（2026-12 用户反馈）。 */
function demoteOtherPlaying(id) {
  let changed = false;
  queue.value = queue.value.map((row) => {
    if (row.id === id || row.state !== 'playing') return row;
    changed = true;
    return { ...row, state: 'done', stateText: stateLabel('done') };
  });
  return changed;
}

/* 单行状态变化（排队中 ↔ 请求中 ↔ 请求完成）就地改这一行，不打断顶部提示 */
function patchQueueRow(item) {
  if (!item || item.id === undefined) return;
  const idx = queue.value.findIndex((row) => row.id === item.id);
  if (idx < 0) {
    insertQueueRow(item);
    return;
  }
  if (item.state === 'playing') demoteOtherPlaying(item.id);
  queue.value.splice(idx, 1, queueRow(item, item.priority));
}

/* 当前条目换状态：置顶那只亮着的行，界面实时看到 请求中 → 请求完成 → 播放中 */
function applyCurrent(item, size) {
  if (typeof size === 'number') setQueueSize(size);
  if (!item || item.id === undefined) return;
  currentId.value = item.id;
  demoteOtherPlaying(item.id);
  const idx = queue.value.findIndex((row) => row.id === item.id);
  if (idx >= 0) queue.value.splice(idx, 1);
  queue.value.unshift(queueRow(item, item.priority));
}

async function refreshQueue(silent) {
  try {
    const st = await api('GET', '/status');
    state.status = st || {};
    playingOverride.value = '';
    applyQueue((st && st.broadcaster) || {});
  } catch (err) {
    if (!silent) toast('获取播报队列失败：' + err.message, 'err');
  }
}

/* 测试播报：每次换一句（2026-12-05 用户：「随机的文本内容，不是固定」）。
 * 文本由后端 /broadcast/test 随机挑（回包带回 text），固定一句反复念在命中 TTS 缓存时
 * 听起来一模一样，主播没法确认声音是不是真的通了；这里只管把「这次念的是哪一句」显示出来。 */
async function testBroadcast() {
  try {
    const r = await api('POST', '/broadcast/test', {});
    if (r && r.ok) toast('测试播报：' + (r.text || '已加入队列'), 'ok');
    else toast('测试播报失败：' + ((r && r.error) || '未知原因'), 'err');
  } catch (err) {
    toast('测试播报失败：' + err.message, 'err');
  }
  refreshQueue(true);
}

/* 暂停 / 继续队列（2026-12 用户：「暂停播报和继续播报是停止队列，和右上角的开始直播和停止直播无关」）：
 * 后端 /broadcast/pause|resume 只挡 Broadcaster._loop 取新条目，播报器保持 running，
 * 所以顶部「开始 / 停止直播」不会被队列暂停连带改变；当前这条念完就停，队列一条不丢。 */
const queueRunning = computed(() => !!(state.light && state.light.broadcasting));
const paused = computed(() => !!(state.light && state.light.queuePaused));

async function pauseQueue() {
  if (!queueRunning.value) {
    toast('直播还没开始，队列没有在跑', 'warn');
    return;
  }
  try {
    await api('POST', '/broadcast/pause');
    if (state.light) state.light.queuePaused = true;
    const n = queueNum.value;
    toast('队列已暂停' + (n ? '，还有 ' + n + ' 条等着' : '') + '；当前这句念完就停，直播状态不变', 'warn');
  } catch (err) {
    toast(err.message, 'err');
  }
  refreshQueue(true);
}

async function resumeQueue() {
  if (!paused.value) return;
  try {
    await api('POST', '/broadcast/resume');
    if (state.light) state.light.queuePaused = false;
    toast('队列已继续，直播状态不变', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
  refreshQueue(true);
}

async function clearQueue() {
  try {
    const r = await api('POST', '/broadcast/clear');
    toast('已清空 ' + ((r && r.cleared) || 0) + ' 条', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
  refreshQueue(true);
}

/* 只删队列里的一条（正在播放的排在列表最前，由后端拒绝，按钮也已禁用） */
async function removeQueueItem(row) {
  if (!row || row.id === undefined || row.id === currentId.value) return;
  try {
    const r = await api('POST', '/broadcast/queue/remove', { id: row.id });
    if (r && r.ok) {
      queue.value = queue.value.filter((item) => item.id !== row.id);
      setQueueSize(typeof r.size === 'number' ? r.size : Math.max(0, queueSizeLocal.value - 1));
      toast('已删除这条队列', 'ok');
    } else {
      toast('这条已经开始播放或不在队列里', 'warn');
      refreshQueue(true);
    }
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

/* ───────────── 运行日志 ───────────── */
const logs = ref([]);
const logAuto = ref(true);
const logWrap = ref(null);

/* 运行日志默认折叠（矮），点「展开」后底部日志区变高；纯界面偏好，记在 localStorage 不进配置 */
const LOG_OPEN_KEY = 'livestream.consoleLogOpen';
const logOpen = ref(localStorage.getItem(LOG_OPEN_KEY) === '1');
function toggleLogOpen() {
  logOpen.value = !logOpen.value;
  try {
    localStorage.setItem(LOG_OPEN_KEY, logOpen.value ? '1' : '0');
  } catch (err) {
    /* 隐私模式写不了 localStorage，不影响折叠本身 */
  }
  if (logOpen.value) nextTick(scrollLogs);
}

function scrollLogs() {
  const el = logWrap.value;
  if (el && logAuto.value) el.scrollTop = el.scrollHeight;
}

function pushLog(rec) {
  if (!rec) return;
  logs.value.push(rec);
  if (logs.value.length > MAX_LOGS) logs.value.splice(0, logs.value.length - MAX_LOGS);
  nextTick(scrollLogs);
}

async function loadLogs() {
  try {
    const r = await api('GET', '/logs?limit=200');
    const list = (r && r.logs) || [];
    logs.value = list.slice(-MAX_LOGS);
  } catch (err) {
    /* 静默：日志拉取失败不打扰用户 */
  }
  nextTick(scrollLogs);
}

async function clearLogs() {
  try {
    await api('DELETE', '/logs');
    logs.value = [];
    toast('日志已清空', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ───────────── WebSocket 事件 ───────────── */
let unsub = null;

function handleWs(msg) {
  if (!msg || !msg.type) return;
  if (msg.type === 'hello') {
    if (msg.status) {
      state.status = msg.status;
      applyQueue((msg.status && msg.status.broadcaster) || {});
    }
    if (Array.isArray(msg.logs)) {
      logs.value = msg.logs.slice(-MAX_LOGS);
      nextTick(scrollLogs);
    }
    return;
  }
  if (msg.type === 'log') {
    // 后端目前不会主动推 log，这里保留分支以便以后增量追日志
    pushLog({ time: msg.time || '', message: msg.message || String(msg.text || '') });
    return;
  }
  if (msg.type === 'queued') {
    insertQueueRow(msg.item);
    setQueueSize(msg.size || 0);
    return;
  }
  if (msg.type === 'queue_cleared') {
    refreshQueue(true);
    return;
  }
  if (msg.type === 'play_dropped') {
    // 排队太久被跳过的自动播报：那一行直接移除（后端已从堆里弹出）
    queue.value = queue.value.filter((row) => row.id !== msg.id);
    setQueueSize(msg.size || 0);
    return;
  }
  if (msg.type === 'queue_removed') {
    queue.value = queue.value.filter((row) => row.id !== msg.id);
    setQueueSize(msg.size);
    return;
  }
  if (msg.type === 'queue_update') {
    patchQueueRow(msg.item);
    return;
  }
  if (msg.type === 'current') {
    // 当前条目换状态：请求中（正在合成）→ 请求完成（语音已生成，等出声）
    applyCurrent(msg.item, msg.size);
    return;
  }
  if (msg.type === 'suppressed') {
    applySuppressed(msg.kinds);
    return;
  }
  if (msg.type === 'play_start') {
    // 真的开始出声了：当前条目那一行改成「播放中」
    if (msg.item) {
      playingOverride.value = '正在播放：' + String(msg.item.text || '').slice(0, 24);
      applyCurrent(msg.item, msg.size);
    }
    return;
  }
  if (msg.type === 'play_done' || msg.type === 'play_error') {
    if (msg.type === 'play_error' && msg.error) toast('播报失败：' + msg.error, 'err');
    refreshQueue(true);
    return;
  }
  if (msg.type === 'broadcast') {
    refreshQueue(true);
  }
}

/* ───────────── 生命周期 ───────────── */
let timer = null;

function startTimer() {
  if (timer) return;
  // 中控台可见时每 5 秒追一次日志（后端没有 log 类型 WS 推送）。
  // 3 → 5 秒：2026-12-05 用户看网络面板说定时请求太多；日志不是实时字幕，慢两秒看不出来。
  timer = setInterval(() => {
    if (document.visibilityState === 'hidden') return;
    if (state.tab === 'console') loadLogs();
  }, 5000);
}

function stopTimer() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

/* 绿幕窗口状态轮询是「读者计数」：start 一次 +1、stop 一次 -1。
 * 本页 onMounted 和 onActivated 都会 start（KeepAlive 下两者都会触发），而 stop 只有
 * onDeactivated / onUnmounted 各一次 —— 每次进出中控台净 +1，计数永远回不到 0，
 * 谁也停不掉那两条 2 秒 / 5 秒的定时器。这里自己配对，保证只占一个名额。 */
let wallPolling = false;
function startWallPollOnce() {
  if (wallPolling) return;
  wallPolling = true;
  startWallPoll();
}
function stopWallPollOnce() {
  if (!wallPolling) return;
  wallPolling = false;
  stopWallPoll();
}

onMounted(async () => {
  unsub = onEvent(handleWs);
  refreshQueue(true);
  loadLogs();
  startTimer();
  startMicPoll();
  startWallPollOnce();
});

onActivated(() => {
  refreshQueue(true);
  loadLogs();
  startTimer();
  startMicPoll();
  startWallPollOnce();
});

onDeactivated(() => {
  stopTimer();
  stopMicPoll();
  stopWallPollOnce();
});

onUnmounted(() => {
  stopTimer();
  stopMicPoll();
  stopWallPollOnce();
  if (unsub) unsub();
  unsub = null;
});
</script>

<style scoped>
/* 丢弃计数：挪到运行日志面板底部右侧，只有真的丢过才出现（v-if），正常运行时这一行不占版面 */
.console-page .drop-warn { margin: 6px 0 0; color: var(--warn); line-height: 1.5; text-align: right; }
/* 图标按钮只显示图标：文字留给读屏 / 自动化检查 */
.icon-label {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}
</style>
