<template>
  <div class="page active">
    <div v-if="!ready" class="panel">
      <span class="panel-title">系统设置</span>
      <div class="hint">正在加载配置……</div>
    </div>

    <template v-else>
      <!-- ───────────── 子页签：模型 / TTS / 数字人 / 音频 / 缓存 / 直播场次 ─────────────
           原来独立成页的「AI 语音」并到这里；「回复设置」后来又整块搬到「开播准备」——
           回复策略和人设、本场商品是一件事，跟系统级配置放一起会让人找不到。
           TTS 由 TtsChannelsView 自己出（2026-12 取消了音色弹窗，参数在行内展开改）。 -->
      <div class="st-tabs">
        <button
          v-for="t in SETTINGS_TABS"
          :key="t.key"
          class="st-tab"
          :class="{ active: tab === t.key }"
          :title="t.hint"
          @click="tab = t.key"
        >{{ t.label }}</button>
      </div>

      <!-- 模型设置：参照克隆管理页，左边全局 / 默认模型，右边模型列表（新增 / 编辑） -->
      <ModelSettingsView v-show="tab === 'model'" />

      <!-- ───────────── 克隆管理：直接嵌原页面组件 ─────────────
           第一次点进来才挂载（visited 标记），之后只切 v-show 的显隐——
           这样切走再切回不会丢状态（试听结果），也不用再套一层 KeepAlive。 -->
      <div v-show="tab === 'tts'" class="st-embed">
        <TtsChannelsView v-if="visited.tts" />
      </div>

      <!-- 数字人管理：从原「数字人」页的「数字人设置」搬过来，排在克隆管理后面 -->
      <div v-show="tab === 'dh'" class="st-embed">
        <DhChannelsView v-if="visited.dh" />
      </div>

      <!-- ───────────── 音频设备（从「直播中控」搬过来） ─────────────
           设备是开播前配一次的东西，不随队列/播报状态变；中控那页只留要看实时电平的音频回避。 -->
      <div v-show="tab === 'audio'" class="panel">
        <span class="panel-title">
          音频设备
          <span class="actions">
            <button class="btn small icon-only" :disabled="devLoading" title="刷新设备列表" aria-label="刷新设备列表" @click="refreshDevices">
          <UiIcon name="refresh" /><span class="sr-only">刷新设备列表</span>
        </button>
          </span>
        </span>
        <div class="panel-hint">
          播报声音从「输出设备」出：要送进直播软件就选虚拟声卡（如 CABLE Input）。
          「输入设备」是监听麦克风用，音频回避和电平表都看它。改动自动保存，下一次播报起生效。
        </div>
        <div class="form-grid audio-dev">
          <div class="field">
            <span class="lbl">输出设备（播报声音从这里出）</span>
            <select :value="outDevice" :disabled="devLoading" @change="outDevice = $event.target.value">
              <option v-for="d in outList" :key="d.value" :value="d.value">{{ d.label }}</option>
            </select>
          </div>
          <div class="field">
            <span class="lbl">输入设备（监听麦克风用）</span>
            <select :value="inDevice" :disabled="devLoading" @change="inDevice = $event.target.value">
              <option v-for="d in inList" :key="d.value" :value="d.value">{{ d.label }}</option>
            </select>
          </div>
        </div>
        <label class="check" style="margin-top: 12px" title="勾选后连没插线的虚拟声卡也会列出来">
          <input type="checkbox" :checked="showAll" @change="setShowAll($event.target.checked)" />显示全部设备（含虚拟声卡）
        </label>

        <!-- 2026-12 用户：播完一条会停顿一下才播第二条 —— 根因是 TTS 引擎每条音频两端
             自带 0.1~0.9 秒数字静音，合成时裁掉，开关放这里（默认开）。 -->
        <label class="check" style="margin-top: 10px" title="TTS 合成的音频两端自带静音，裁掉后两条播报之间不再平白停顿一秒">
          <input type="checkbox" :checked="trimSilence" @change="setTrimSilence($event.target.checked)" />合成时裁掉首尾静音（推荐）
        </label>
        <div class="hint" style="margin-top: 4px">
          引擎（尤其 Edge TTS）每条都会在头尾留 0.1~0.9 秒静音，裁掉后句间只留「播报间隔」，连续播报不再「播完一条停一下」。
          关掉就是原样播；切换后新的合成按新设置走（已缓存的旧音频会重新合成）。
        </div>
      </div>

      <!-- ───────────── 缓存管理（2026-12 用户：音频 + 数字人视频合成一个 tab，统一放 data/cache） ───────────── -->
      <div v-if="tab === 'cache'" class="cache-stack">
        <TtsCachePanel />
        <DhCachePanel />
      </div>

      <!-- ───────────── 直播场次（2026-11-29 用户：加一页场次记录） ─────────────
           开始监听 / 开始语音播报时后端自动开一场，这里看开始 / 结束、操作记录，
           并能结束本场、清理本场产生的弹幕 / 礼物 / 播报回复、删除记录。 -->
      <div v-if="tab === 'sessions'" class="st-embed">
        <LiveSessionsPanel />
      </div>

      <!-- ───────────── 直播复盘：近 7/30 天数据总览、单场复盘曲线、粉丝档案 ───────────── -->
      <div v-if="tab === 'review'" class="st-embed">
        <ReviewPanel />
      </div>

    </template>
  </div>
</template>

<script setup>
/* 系统设置页：模型设置由 ModelSettingsView 独立渲染（列表 + 新增 / 编辑），
 * 这里保留音频设备、合成缓存等通用设置，以及 TTS / 数字人两个嵌入页。
 *
 * 约定：
 * - 配置全部直接绑 state.cfg，App.vue 里 installAutoSave 的 deep watch 会自动防抖落盘（700ms）；
 * - 需要「已保存再执行」的动作先 await nextTick() + flushSave()，否则后端读到的还是上一版配置。 */
import { computed, nextTick, reactive, ref, watch } from 'vue';
import { flushSave, state, toast } from '../lib/store';
import { api } from '../lib/http';
import UiIcon from '../components/UiIcon.vue';
import { clampInt, clampNum, getPath, setPath } from '../lib/util';
import TtsChannelsView from './TtsChannelsView.vue';
import DhChannelsView from './DhChannelsView.vue';
import ModelSettingsView from './ModelSettingsView.vue';
import TtsCachePanel from '../components/TtsCachePanel.vue';
import DhCachePanel from '../components/DhCachePanel.vue';
import LiveSessionsPanel from '../components/LiveSessionsPanel.vue';
import ReviewPanel from '../components/ReviewPanel.vue';

const ready = computed(() => !!(state.cfg && state.cfg.ai));

/* ───────────── 音频设备（从「直播中控」搬过来） ─────────────
 * 设备是开播前配一次的东西，不随队列/播报状态变，所以归到系统设置；
 * 中控那页只留「音频回避」这种要靠麦克风电平实时看的东西。 */
const devLoading = ref(false);
const outList = ref([{ value: 'default', label: '系统默认设备' }]);
const inList = ref([{ value: 'default', label: '系统默认设备' }]);

const showAll = computed(() => !!getPath(state.cfg, 'audio.show_all_devices'));

/* 合成时裁首尾静音（audio.trim_silence，后端默认开）：
 * TTS 引擎每条都自带 0.1~0.9 秒数字静音，不裁的话队列两条播报之间会平白多出将近一秒空白
 * （2026-12 用户报「播完一条停顿一下才播第二条」）。关掉 = 老行为；
 * 这个开关进 TTS 缓存 key，所以切换后旧音频不再命中，会按新设置重新合成。 */
const trimSilence = computed(() => getPath(state.cfg, 'audio.trim_silence') !== false);
function setTrimSilence(v) {
  setPath(state.cfg, 'audio.trim_silence', !!v);
}

const outDevice = computed({
  get: () => getPath(state.cfg, 'audio.output_device') || 'default',
  set: (v) => setPath(state.cfg, 'audio.output_device', v || 'default'),
});
const inDevice = computed({
  get: () => getPath(state.cfg, 'audio.input_device') || 'default',
  set: (v) => setPath(state.cfg, 'audio.input_device', v || 'default'),
});

/* 与旧前端 fillDeviceSelect 一致：先给「系统默认设备」，再列真实设备，
 * 已选中但当前列表里没有的设备补一条「（未找到）」，避免选择被悄悄重置 */
function fillDeviceSelect(list, value) {
  const out = [{ value: 'default', label: '系统默认设备' }];
  (list || []).forEach((d) => {
    const name = String((d && d.name) || '');
    if (!name) return;
    const ch = d && d.max_output_channels ? ' (' + d.max_output_channels + 'ch)' : '';
    out.push({ value: name, label: name + ch });
  });
  const cur = String(value || 'default');
  if (cur !== 'default' && !out.some((o) => o.value === cur)) {
    out.push({ value: cur, label: cur + '（未找到）' });
  }
  return out;
}

async function loadDevices() {
  devLoading.value = true;
  try {
    const r = await api('GET', '/devices');
    const all = showAll.value;
    const outs = all ? r.all || r.outputs : r.outputs;
    const ins = all ? r.all || r.inputs : r.inputs;
    outList.value = fillDeviceSelect(outs, getPath(state.cfg, 'audio.output_device'));
    inList.value = fillDeviceSelect(ins, getPath(state.cfg, 'audio.input_device'));
  } catch (err) {
    toast('获取音频设备失败：' + err.message, 'err');
  } finally {
    devLoading.value = false;
  }
}

async function refreshDevices() {
  await loadDevices();
  toast('设备列表已刷新', 'ok');
}

async function setShowAll(v) {
  setPath(state.cfg, 'audio.show_all_devices', !!v);
  await nextTick();
  await flushSave();
  await loadDevices();
}

/* ───────────── 子页签：模型 / TTS / 数字人 / 音频 / 缓存 / 直播场次 ─────────────
 * 「AI 语音」原来是独立侧栏页，并进来当子页签；「回复设置」曾在这里，后来整块搬到
 * 「开播准备 › 回复设置」（人设 / 商品 / 回复策略是同一件事，系统级配置里找不到它）。
 * tab 存在 store 的 state.settingsTab：顶栏状态栏点「模型」「音色」也能切到对应子页签。 */
const SETTINGS_TABS = [
  { key: 'model', label: '模型设置', hint: '模型列表：新增 / 编辑；默认模型与多模型轮询' },
  { key: 'tts', label: '克隆管理', hint: 'TTS 通道：引擎 / 端口 / 音色，列表 + 新增' },
  { key: 'dh', label: '数字人管理', hint: '数字人服务商：LiveTalking（本地）/ Vidu（云端），服务地址、形象 id、云端密钥' },
  { key: 'audio', label: '音频设备', hint: '播报输出设备、监听输入设备、是否显示虚拟声卡' },
  /* 缓存按用户要求拆成两份：音频（TTS 出来的 wav）和数字人（预合成出来的 mp4），
   * 两边目录、体积、删除语义都不一样，合在一个 tab 里主播分不清删的是哪一类 */
  { key: 'cache', label: '缓存管理', hint: 'data/cache 下的音频 wav 与数字人视频 mp4，可试听 / 删除 / 一键清空' },
  /* 2026-11-29 用户：加一页「直播场次」——记录直播类型、开始 / 停止和操作，
   * 并能删除记录、清理本场产生的数据（监听弹幕、回复消息、直播话术） */
  { key: 'sessions', label: '直播场次', hint: '每一场直播的开始 / 停止、操作记录；点右侧「复盘」弹窗看单场数据，可结束本场、清理本场数据、删除记录' },
  { key: 'review', label: '直播复盘', hint: '近 7/14/30 天数据总览与粉丝档案 / 备注；单场复盘在「直播场次」列表点右侧「复盘」弹窗查看' },
];
const tab = computed({
  get: () => (SETTINGS_TABS.some((t) => t.key === state.settingsTab) ? state.settingsTab : 'model'),
  set: (v) => { state.settingsTab = v; },
});
/* 嵌进来的整页组件第一次点到才挂载，之后只切显隐：
 * 直接用 KeepAlive 会因为外面还有一层 App 的 KeepAlive 报 deactivate 错误，这里用 visited 标记更稳。 */
const visited = reactive({ tts: false, dh: false });
watch(tab, (v) => {
  if (v === 'tts') visited[v] = true;
  if (v === 'dh') visited[v] = true;
  if (v === 'audio') loadDevices();
}, { immediate: true });
/* 配置是异步加载的：切到设备页时 cfg 可能还没到，到了再刷一次设备列表 */
watch(ready, (v) => {
  if (v && tab.value === 'audio') loadDevices();
});

/* 数字输入统一走 :value + @change，传入的是事件对象本身 */
function rawOf(src) {
  if (src && typeof src === 'object' && src.target) return src.target.value;
  return src;
}

function writeBack(src, val) {
  if (src && typeof src === 'object' && src.target) src.target.value = val;
}

function updInt(obj, key, src, dflt) {
  const n = clampInt(rawOf(src), dflt);
  obj[key] = n;
  writeBack(src, n);
}

function updNum(obj, key, src, dflt) {
  const n = clampNum(rawOf(src), dflt);
  obj[key] = n;
  writeBack(src, n);
}
</script>

<style scoped>
.save-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 12px 0 0;
  padding: 0 2px;
}
.kv-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 4px 0;
  font-size: 12.5px;
}
.kv-line .k {
  flex: none;
  width: 62px;
  color: var(--muted);
  font-size: 12px;
}
.kv-line .v {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-dim);
}
.kv-line .v.ok { color: var(--ok); }
.kv-line .v.err { color: var(--err); }
.kv-line .v.warn { color: var(--warn); }
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.chips .chip {
  cursor: pointer;
}

/* ───────────── 子页签条 ───────────── */
.st-tabs {
  display: flex; gap: 6px; flex-wrap: wrap; align-self: flex-start;
  padding: 4px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface-2);
}
.st-tab {
  height: 30px; padding: 0 16px; border: 0; border-radius: 6px; cursor: pointer;
  background: transparent; color: var(--text-dim); font-size: 12.5px; font-weight: 500;
  transition: background var(--dur) var(--ease), color var(--dur) var(--ease);
}
.st-tab:hover { color: var(--text); background: var(--surface); }
.st-tab.active { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow-1); }
/* 嵌进来的整页组件（.page 是 flex 列，这里只负责撑满宽度） */
.st-embed { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
/* 音频设备：两个下拉各占一格，别被 .form-grid 拉成一整行超宽 */
.audio-dev { margin-top: 12px; grid-template-columns: repeat(auto-fit, minmax(240px, 460px)); }
/* 2026-11-28 用户：音频缓存 / 数字人视频缓存并排，各占一半宽 */
.cache-stack {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  align-items: stretch;
  min-height: 0;
}
.cache-stack > .panel { min-height: 0; }

.st-embed > .page { width: 100%; }

.model-test {  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  font-size: 12.5px;
  line-height: 1.75;
  color: var(--text-dim);
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
