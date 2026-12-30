<template>
  <div v-if="ready" class="model-page">
    <!-- 左：模型平台列表（搜索 + ON 徽标），右：选中平台的密钥 / 地址 / 模型 -->
    <aside class="mps-side panel">
      <div class="mps-side-head">
        <input v-model="search" class="mps-search" type="text" placeholder="搜索模型平台" />
        <!-- 刷新平台列表：跟搜索框同一行、紧跟其后（原来贴在列表底部，滚下去才看得见） -->
        <button
          class="mps-refresh"
          :class="{ busy: refreshing }"
          type="button"
          :disabled="refreshing"
          :title="refreshing ? '刷新中…' : '刷新平台列表'"
          @click="refreshProviders"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 12a8.5 8.5 0 1 1-2.49-6.01"/><path d="M20.5 3.5V9h-5.5"/></svg>
        </button>
      </div>
      <div class="mps-list">
        <button
          v-for="p in shownProviders"
          :key="p.key"
          class="mps-item"
          :class="{ active: p.key === sel }"
          type="button"
          @click="pick(p.key)"
        >
          <span class="mps-logo" :style="{ background: p.color }">{{ p.initial }}</span>
          <span class="mps-name">{{ p.label }}</span>
          <span class="mps-on" :class="{ on: isOn(p.key) }">{{ isOn(p.key) ? 'ON' : 'OFF' }}</span>
        </button>
        <div v-if="!shownProviders.length" class="empty">没有匹配的平台</div>
      </div>
      <div class="mps-side-foot">
        <!-- 自建平台入口：整行描边按钮、图标与文字整体居中（对齐同类直播助手列表底部的「+ 添加」），
             原来那个贴边的小紫色块太容易被当成「刷新」的一部分 -->
        <button class="btn mps-add" type="button" @click="openAddPlatform">
          <span class="plus" aria-hidden="true">＋</span>
          <span>添加</span>
        </button>
      </div>
    </aside>

    <section class="mps-main panel">
      <div class="mps-head">
        <span class="mps-logo big" :style="{ background: cur.color }">{{ cur.initial }}</span>
        <b class="mps-title">{{ cur.label }}</b>
        <span class="badge mute">{{ providerEntries.length }} 条模型</span>
        <button v-if="isCustom" class="icon-btn danger" type="button" title="删除平台" @click="removePlatform">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M5 7h14"/><path d="M9 7V5h6v2"/><path d="M7 7l1 13h8l1-13"/></svg>
        </button>
        <span class="grow"></span>
        <span class="mps-lbl">关闭思考过程</span>
        <label class="switch small"><input v-model="disableThinking" type="checkbox" /><span class="track"></span></label>
        <span class="mps-lbl">启用平台</span>
        <label class="switch"><input :checked="isOn(sel)" type="checkbox" @change="toggleProvider(($event.target).checked)" /><span class="track"></span></label>
      </div>

      <div class="mps-field">
        <div class="mps-field-head">
          <span class="lbl">API 密钥</span>
          <span class="grow"></span>
          <button class="icon-btn" type="button" :title="showKey ? '隐藏' : '显示'" @click="showKey = !showKey">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/></svg>
          </button>
        </div>
        <input
          :value="keyValue"
          class="mps-input mono"
          :type="showKey ? 'text' : 'password'"
          placeholder="sk-…"
          autocomplete="off"
          @input="setKey(($event.target).value)"
        />
        <a v-if="preset.doc" class="mps-link" :href="preset.doc" target="_blank" rel="noreferrer">点击这里获取密钥</a>
      </div>

      <div class="mps-field">
        <div class="mps-field-head">
          <span class="lbl">API 地址</span>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="恢复默认地址" @click="setBase('')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/></svg>
          </button>
        </div>
        <input
          :value="baseValue"
          class="mps-input mono"
          type="text"
          :placeholder="preset.base_url || 'https://api.example.com/v1'"
          @input="setBase(($event.target).value)"
        />
        <span class="mps-hint">预览: <span class="mono">{{ previewUrl }}</span></span>
        <span v-if="!baseValue && preset.base_url" class="mps-hint">留空就用官方默认：<span class="mono">{{ preset.base_url }}</span></span>
        <span v-if="addrOwner" class="mps-hint warn">这条其实是「{{ labelOf(addrOwner) }}」的地址（{{ state.providers[addrOwner].base_url }}），调用会打到别家去；点右上角 ↺ 恢复 {{ cur.label }} 的官方地址。</span>
      </div>

      <div class="mps-models">
        <div class="mps-field-head">
          <span class="lbl">模型</span>
        </div>

        <!-- 模型 / 通道：折叠分组——组头是模型系列，组里每行一个模型。
             行内只留两样：测试这条（⚡）+ 启停开关。
             类型徽标、通道/主通道徽标、组头计数都按用户要求去掉了，别再塞回来。
             「+」只在组头上（2026-11 用户要求：模型区右上那个「+ 添加」去掉，
             组头的「+」= 添加一个该组下的模型，点了弹「添加模型」窗口，分组已默认选好）。 -->
        <div class="mps-groups">
          <div v-for="g in modelGroups" :key="g.name" class="mps-group">
            <div class="mps-group-head" :class="{ closed: isCollapsed(g.name) }" @click="toggleGroup(g.name)">
              <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
              <b class="mps-group-name">{{ g.name }}</b>
              <span class="grow"></span>
              <button
                class="icon-btn"
                type="button"
                :title="'往「' + g.name + '」这一组加一个模型'"
                @click.stop="openAddModel(g.name)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 5v14"/><path d="M5 12h14"/></svg>
              </button>
            </div>
            <div v-if="!isCollapsed(g.name)" class="mps-rows">
              <div v-for="m in g.models" :key="m.key" class="mps-row" :class="{ off: m.entry && m.entry.enabled === false }">
                <span class="mps-logo small" :style="{ background: cur.color }">{{ cur.initial }}</span>
                <span
                  class="mps-row-model mono"
                  :class="{ link: !!m.entry }"
                  :title="m.entry ? '点这里调整这条通道的高级参数（temperature / max_tokens / 超时）' : (m.id || '未填模型 ID')"
                  @click="m.entry && openAdvanced(m.entry)"
                >{{ m.id || '(未填模型 ID)' }}<span v-if="m.entry && m.entry.display_name" class="mps-row-name"> · {{ m.entry.display_name }}</span></span>
                <span v-if="m.entry && m.entry.enabled === false" class="badge mute no-dot">已停用</span>
                <span class="grow"></span>
                <button v-if="m.entry" class="icon-btn" type="button" title="编辑这条模型（模型 ID / 名称 / 分组）" @click="openEditModel(m.entry)">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 20h4l10-10a2.5 2.5 0 0 0-3.5-3.5L4.5 16.5z"/><path d="M13.5 6.5L17.5 10.5"/></svg>
                </button>
                <button class="icon-btn" type="button" :title="m.entry ? '测试这条' : '还没加成通道，先打开右边的开关'" :disabled="!m.entry || !!testingRow" @click="m.entry && testRow(m.entry)">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M13 2L4.5 13.5H11l-1 8.5 9-11.5h-6.5z"/></svg>
                </button>
                <label class="switch small" :title="!m.entry ? '打开就用这个模型（加进通道）' : (m.entry.enabled === false ? '启用这条' : '停用这条')">
                  <input type="checkbox" :checked="!!m.entry && m.entry.enabled !== false" @change="rowSwitch(m, ($event.target).checked)" /><span class="track"></span>
                </label>
              </div>
            </div>
          </div>
          <div v-if="!modelGroups.length" class="empty">
            还没有模型：点下面这个「+」加一个（模型 ID 必填，分组可选）。
            <button class="btn small primary" type="button" style="margin-top: 8px" @click="openAddModel('')">+ 添加模型</button>
          </div>
        </div>
      </div>

      <div v-if="testOut" class="mps-test" :class="{ bad: testBad }">{{ testOut }}</div>
      <div class="mps-foot">
        <span class="mps-hint" :title="statusTip">{{ statusText }}</span>
        <span class="grow"></span>
        <button class="btn small" type="button" @click="loadStatus">{{ loadingStatus ? '刷新中…' : '刷新状态' }}</button>
      </div>
    </section>

    <ModelServiceDialog
      v-if="dialogOpen"
      :key="dialogKey"
      title="模型服务 · 高级参数"
      :entry="dialogEntry"
      :providers="state.providers || {}"
      :default-provider="sel"
      :default-name="cur.label"
      :show-meta="false"
      :on-test="testDialogForm"
      :on-refresh="refreshProviders"
      @save="saveAdvanced"
      @close="dialogOpen = false"
    />

    <!-- 添加模型平台：左栏那些平台是后端 PROVIDERS 的预设（国内 / 国外 / 本机 Ollama 都有），
         预设里没有的 OpenAI 兼容服务在这里自建一条（地址 + 模型 + Key 都能后补） -->
    <div v-if="addOpen" class="mps-add-mask">
      <div class="mps-add-dialog panel">
        <div class="mps-add-head">
          <b>添加模型平台</b>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="关闭" @click="addOpen = false">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
          </button>
        </div>
        <div class="field">
          <span class="lbl">平台名称</span>
          <input v-model="addForm.name" class="mps-input" type="text" placeholder="例如 月之暗面 / OpenRouter" />
        </div>
        <div class="field">
          <span class="lbl">API 地址</span>
          <input v-model="addForm.base_url" class="mps-input mono" type="text" placeholder="https://api.moonshot.cn/v1" />
        </div>
        <div class="field">
          <span class="lbl">模型 ID（可稍后填）</span>
          <input v-model="addForm.model" class="mps-input mono" type="text" placeholder="moonshot-v1-8k" />
        </div>
        <div class="field">
          <span class="lbl">API 密钥（可稍后填）</span>
          <input v-model="addForm.api_key" class="mps-input mono" type="text" placeholder="sk-…" />
        </div>
        <span class="mps-hint">平台标识按名称自动生成（中文可以用），地址是 OpenAI 兼容的 base_url；添加后在左侧点它就改密钥、加模型。左栏已有的平台不用再加，填个 Key 就能用。</span>
        <div class="mps-add-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" @click="addOpen = false">取消</button>
          <button class="btn small primary" type="button" @click="confirmAddPlatform">确定添加</button>
        </div>
      </div>
    </div>

    <!-- 添加模型：组头的「+」打开这里（模型区右上那个「+ 添加」按用户要求去掉了）。
         分组名称是普通文本输入框（2026-11 用户先要下拉、看到截图后又点名「这是文本输入框」，别再改回 select），
         默认已经填好点进来的那一组，也可以直接敲一个新组名；模型 ID 必填，模型名称只是给人看的。 -->
    <div v-if="addModelOpen" class="mps-add-mask">
      <div class="mps-add-dialog panel">
        <div class="mps-add-head">
          <b>{{ editEntry ? '编辑模型' : '添加模型' }}</b>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="关闭" @click="closeModelDialog">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
          </button>
        </div>
        <div class="field row">
          <span class="lbl"><b class="req">*</b> 模型 ID</span>
          <input v-model="addModelId" class="mps-input mono" type="text" placeholder="必填 例如 gpt-3.5-turbo" @keyup.enter="saveModelDialog" />
        </div>
        <div class="field row">
          <span class="lbl">模型名称</span>
          <input v-model="addModelName" class="mps-input" type="text" placeholder="例如 GPT-4" />
        </div>
        <div class="field row">
          <span class="lbl">分组名称</span>
          <input v-model="addModelGroup" class="mps-input" type="text" placeholder="例如 ChatGPT（留空 = 按模型 ID 自动分组）" @keyup.enter="saveModelDialog" />
        </div>
        <span class="mps-hint">{{ editEntry ? '改完这会直接写进「' + cur.label + '」的通道里；密钥与地址仍跟随平台设置。' : '加到「' + cur.label + '」这个平台下，密钥与地址跟随平台设置。' }}</span>
        <div class="mps-add-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" @click="closeModelDialog">取消</button>
          <button class="btn small primary" type="button" @click="saveModelDialog">{{ editEntry ? '保存' : '添加模型' }}</button>
        </div>
      </div>
    </div>
  </div>

  <div v-else class="panel">
    <span class="panel-title">模型设置</span>
    <div class="hint">正在加载配置……</div>
  </div>
</template>

<script setup>
/* 模型设置：左「模型平台」列表 + 右详情（API 密钥 / API 地址 / 模型列表）。
 *
 * 数据映射（别改乱）：
 *  - 平台级 api_key / base_url 存 ai.models[provider]（ai.current_model 记当前选中的平台），
 *    编辑时无条件同步写进该平台下所有通道——ai.pool 非空时真正发请求用的是条目里的值；
 *  - 模型行就是 ai.pool.entries 里 provider === 当前平台 的条目（列表条数即模式：非空就走轮播，
 *    主通道优先、失败换下一条，见 ai.pool 轮询逻辑）；
 *  - 平台「ON」= 该平台至少有一条 enabled 的条目；OFF = 全部停用（不删条目，便于再打开）。
 * 「获取模型列表」走 POST /ai/models（OpenAI 兼容 GET {base_url}/models），只探测不落盘。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { api } from '../lib/http';
import { flushSave, state, toast, modal } from '../lib/store';
import { clampInt, clampNum, clockOf } from '../lib/util';
import ModelServiceDialog from '../components/ModelServiceDialog.vue';

const ready = computed(() => !!(state.cfg && state.cfg.ai));

const PALETTE = ['#4f6ef7', '#e5533d', '#7b5cf5', '#2f9e8f', '#111827', '#0ea5e9', '#f59e0b'];

function presetOf(key) {
  return (state.providers || {})[key] || {};
}

/* 平台已下线的模型 ID（后端 PROVIDERS 的 retired，随 /api/config 的 meta.providers 下发）：
 * 界面不列、不算「平台已启用」；后端 pool_entries() 会跳过它们，_migrate 把条目删干净。 */
function retiredOf(key) {
  return (presetOf(key).retired || []).map((m) => String(m));
}

function labelOf(key) {
  return presetOf(key).label || key || '未选择';
}

function initialOf(key) {
  const s = String(labelOf(key) || '?').trim();
  return (s[0] || '?').toUpperCase();
}

function colorOf(key) {
  let h = 0;
  for (const ch of String(key || '')) h = (h * 31 + ch.charCodeAt(0)) % 997;
  return PALETTE[h % PALETTE.length];
}

const providerKeys = computed(() => {
  const keys = Object.keys(state.providers || {});
  const ai = (state.cfg && state.cfg.ai) || {};
  const models = ai.models || {};
  const entries = (ai.pool && Array.isArray(ai.pool.entries)) ? ai.pool.entries : [];
  const extra = Object.keys(models).filter((k) => {
    if (keys.indexOf(k) >= 0) return false;
    const box = models[k] || {};
    const filled = [box.api_key, box.base_url, box.model].some((v) => String(v || '').trim());
    /* 老版本「新增模型」把模型 ID 当成服务商键写进了 ai.models（api_key / base_url / model 全空，
       比如 deepseek-chat），这种键永远发不出请求，却会在左栏冒充一个平台，所以不列；
       真平台要么填过东西，要么有通道条目在用。 */ 
    return filled || entries.some((e) => (e.provider || '') === k);
  });
  return keys.concat(extra);
});

const sel = ref('');
const search = ref('');
const showKey = ref(false);

function pick(key) {
  sel.value = key;
  showKey.value = false;
  remoteModels.value = [];
  testOut.value = '';
  ensureModel(key);
  if (state.cfg.ai) state.cfg.ai.current_model = key;
  loadStatus();
}

/* 平台级配置（ai.models[key]） */
function ensureModel(key) {
  if (!key) return null;
  if (!state.cfg.ai) state.cfg.ai = { current_model: key, models: {}, pool: { entries: [] }, prompt_settings: {} };
  if (!state.cfg.ai.models) state.cfg.ai.models = {};
  let box = state.cfg.ai.models[key];
  if (!box) {
    const preset = presetOf(key);
    box = {
      api_key: '',
      base_url: '',
      model: preset.model || (preset.models || [])[0] || '',
      temperature: 0.7,
      max_tokens: 200,
      timeout: 30,
    };
    state.cfg.ai.models[key] = box;
  }
  return box;
}

const conf = computed(() => (ready.value ? ensureModel(sel.value) : null));
const preset = computed(() => presetOf(sel.value));
const cur = computed(() => ({ key: sel.value, label: labelOf(sel.value), initial: initialOf(sel.value), color: colorOf(sel.value) }));
const keyValue = computed(() => (conf.value ? conf.value.api_key || '' : ''));
const baseValue = computed(() => (conf.value ? conf.value.base_url || '' : ''));
/* 地址串台提醒：这个平台里填的地址正好是别家平台的官方地址（最典型是把硅基流动的地址粘到
 * 百炼 / 月之暗面 / 智谱），就提示一句，别让人以为「换平台地址会跟着变」。 */
const normUrl = (url) => String(url || '').trim().replace(/\/+$/, '').toLowerCase();
const addrOwner = computed(() => {
  const url = normUrl(baseValue.value);
  if (!url) return '';
  const providers = state.providers || {};
  const hit = Object.keys(providers).find((k) => normUrl((providers[k] || {}).base_url) === url);
  return hit && hit !== sel.value ? hit : '';
});

const previewUrl = computed(() => {
  const base = String((conf.value && conf.value.base_url) || preset.value.base_url || '').trim().replace(/\/+$/, '');
  return base ? base + '/chat/completions' : '(未设置 API 地址)';
});

const shownProviders = computed(() => {
  const q = search.value.trim().toLowerCase();
  return providerKeys.value
    .map((key) => ({ key, label: labelOf(key), initial: initialOf(key), color: colorOf(key) }))
    .filter((p) => !q || p.label.toLowerCase().indexOf(q) >= 0 || p.key.toLowerCase().indexOf(q) >= 0);
});

/* 模型通道（ai.pool.entries） */
function ensurePool() {
  const ai = state.cfg && state.cfg.ai;
  if (!ai) return null;
  if (!ai.pool || typeof ai.pool !== 'object') ai.pool = { enabled: true, failover: true, entries: [] };
  if (!Array.isArray(ai.pool.entries)) ai.pool.entries = [];
  return ai.pool;
}

const allEntries = computed(() => {
  const pool = (state.cfg && state.cfg.ai && state.cfg.ai.pool) || null;
  return pool && Array.isArray(pool.entries) ? pool.entries : [];
});

const providerEntries = computed(() => allEntries.value.filter((e) => (e.provider || '') === sel.value
  && retiredOf(e.provider).indexOf(String(e.model || '').trim()) < 0));

/* 「添加模型」弹窗：模型区的搜索框、组头计数、「+ 添加」按钮都按用户要求去掉了，
 * 加模型的唯一入口是组头的「+」（外加空列表里那个「+ 添加模型」）。
 * 三个字段：模型 ID（必填）/ 模型名称（显示用）/ 分组名称（文本框，默认填点进来的那一组，也可以自己敲新组名）。 */
const addModelOpen = ref(false);
const addModelId = ref('');
const addModelName = ref('');
const addModelGroup = ref('');
/* 同一个弹窗干两件事：editEntry 为空 = 添加模型，指向某条通道 = 编辑它。
 * （2026-11 用户要求行里再加一个编辑小图标：模型 ID / 名称 / 分组都能改） */
const editEntry = ref(null);

function isOn(key) {
  const retired = retiredOf(key);
  return allEntries.value.some((e) => (e.provider || '') === key && e.enabled !== false
    && retired.indexOf(String(e.model || '').trim()) < 0);
}

function newId() {
  return 'm' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}

function makeEntry(model, primary) {
  const box = ensureModel(sel.value);
  return {
    id: newId(),
    name: labelOf(sel.value) + (model ? ' · ' + model : ''),
    provider: sel.value,
    model: model || (box && box.model) || presetOf(sel.value).model || '',
    api_key: (box && box.api_key) || '',
    base_url: (box && box.base_url) || '',
    temperature: (box && box.temperature) || 0.7,
    max_tokens: (box && box.max_tokens) || 200,
    timeout: (box && box.timeout) || 30,
    enabled: true,
    primary: !!primary,
    disable_thinking: null,
    group: '',
    display_name: '',
  };
}

function addModel(model) {
  const id = String(model || '').trim();
  if (!id) return toast('请先填模型 ID', 'warn');
  const pool = ensurePool();
  if (!pool) return;
  if (pool.entries.some((e) => (e.provider || '') === sel.value && e.model === id)) {
    return toast('这个模型已经加过了', 'warn');
  }
  pool.entries.push(makeEntry(id, !providerEntries.value.length));
  pool.enabled = true;
  toast('已添加模型 ' + id, 'ok');
}

/* 行内开关 = 「这个模型当通道用吗」：本来没有条目就建一条并启用，有条目就走启停。
 * 行里不再放「+」图标（用户要求去掉），所以开/关就是唯一的添加入口，批量加仍在组头的「+」。 */
function rowSwitch(row, on) {
  if (!on) {
    if (row.entry) toggleEntry(row.entry, false);
    return;
  }
  if (!row.entry) addModel(row.id);
  const entry = providerEntries.value.find((e) => e.model === row.id);
  if (entry) toggleEntry(entry, true);
}

function closeModelDialog() {
  addModelOpen.value = false;
  editEntry.value = null;
}

function openAddModel(group) {
  editEntry.value = null;
  addModelId.value = '';
  addModelName.value = '';
  addModelGroup.value = String(group || groupNames.value[0] || '');
  addModelOpen.value = true;
}

/* 行里的铅笔：把这条通道现在的模型 ID / 名称 / 分组读进同一个弹窗。 */
function openEditModel(entry) {
  if (!entry) return;
  editEntry.value = entry;
  addModelId.value = String(entry.model || '');
  addModelName.value = String(entry.display_name || '');
  addModelGroup.value = String(entry.group || '').trim() || familyOf(entry.model);
  addModelOpen.value = true;
}

/* 弹窗的确定按钮，两种模式：
 * 添加 = 建一条通道（这张表里「模型」和「通道」就是一行），分组名 / 显示名写进条目，
 *   所以刷新、重启之后还按用户选的分组显示；
 * 编辑 = 就地改这条通道的模型 ID / 名称 / 分组（行里的铅笔打开），换 ID 会连带改掉真正发请求的模型名。 */
function saveModelDialog() {
  const id = addModelId.value.trim();
  if (!id) return toast('模型 ID 是必填的', 'warn');
  const group = addModelGroup.value.trim();
  const shown = addModelName.value.trim();

  if (editEntry.value) {
    const entry = editEntry.value;
    if (providerEntries.value.some((e) => e !== entry && String(e.model || '').trim() === id)) {
      return toast('这个模型已经加过了', 'warn');
    }
    entry.model = id;
    entry.display_name = shown;
    entry.group = group;
    entry.name = labelOf(sel.value) + (id ? ' · ' + id : '');
    addModelOpen.value = false;
    editEntry.value = null;
    if (group) collapsedGroups.value = { ...collapsedGroups.value, [group]: false };
    return toast('已保存 ' + id, 'ok');
  }

  if (providerEntries.value.some((e) => String(e.model || '').trim() === id)) {
    return toast('这个模型已经加过了', 'warn');
  }
  const pool = ensurePool();
  if (!pool) return;
  const entry = makeEntry(id, !providerEntries.value.length);
  entry.group = group;
  entry.display_name = shown;
  pool.entries.push(entry);
  pool.enabled = true;
  if (group) collapsedGroups.value = { ...collapsedGroups.value, [group]: false };
  addModelOpen.value = false;
  toast('已添加模型 ' + id, 'ok');
}



/* ── 自定义平台（后端 PROVIDERS 里没预设的 OpenAI 兼容服务）──
 * 预设清单在 src/config/settings.py 的 PROVIDERS（左栏顺序就是它的键顺序），
 * 预设里没有的（某个中转站、公司内网网关…）走这里：往 ai.models 里加一个键，
 * 左侧列表因为 providerKeys = PROVIDERS ∪ ai.models 会自动多出行来。
 * 平台标识就是配置里的键：后端 resolved() / pool_entries() 只按这个键去 ai.models 取值，
 * 不认识的键不会报错（PROVIDERS.get(key, {}) 兜底），所以自建平台能正常发请求。 */
const addOpen = ref(false);
const addForm = ref({ name: '', base_url: '', model: '', api_key: '' });

const isCustom = computed(() => !!sel.value && !presetOf(sel.value).label);

function openAddPlatform() {
  addForm.value = { name: '', base_url: '', model: '', api_key: '' };
  addOpen.value = true;
}

function providerKeyOf(name) {
  /* 名称 → 配置键：原样保留大小写和中文（左列表直接拿键当显示名，改成小写就看不出来是自建平台了），
     只把空格压成 '-'、去掉引号反斜杠这类会弄脏 JSON 的字符；
     已有平台（含大小写不同的写法，比如 deepseek / DeepSeek）直接复用它的键，避免建出重复平台。 */
  const raw = String(name || '').trim().replace(/\s+/g, '-').replace(/["'\\]/g, '');
  if (!raw) return '';
  const hit = providerKeys.value.find((k) => k.toLowerCase() === raw.toLowerCase());
  return hit || raw;
}

async function confirmAddPlatform() {
  const name = String(addForm.value.name || '').trim();
  const base = String(addForm.value.base_url || '').trim();
  if (!name) return toast('请先填平台名称', 'warn');
  if (!base) return toast('请先填 API 地址', 'warn');
  const key = providerKeyOf(name) || 'custom' + Date.now().toString(36);
  if (providerKeys.value.indexOf(key) >= 0) {
    addOpen.value = false;
    pick(key);
    return toast('平台「' + labelOf(key) + '」已经存在，已切过去', 'warn');
  }
  if (!state.cfg.ai.models) state.cfg.ai.models = {};
  state.cfg.ai.models[key] = {
    api_key: String(addForm.value.api_key || '').trim(),
    base_url: base.replace(/\/+$/, ''),
    model: String(addForm.value.model || '').trim(),
    temperature: 0.7,
    max_tokens: 200,
    timeout: 30,
  };
  addOpen.value = false;
  pick(key);
  await saveNow();
  toast('已添加平台 ' + name, 'ok');
}

async function removePlatform() {
  if (!isCustom.value) return;
  const name = cur.value.label;
  const ok = await modal({
    title: '删除平台',
    text: '确定删除平台「' + name + '」吗？它的模型条目也会一起删掉。',
    okText: '删除',
  });
  if (!ok) return;
  const ai = state.cfg.ai;
  delete ai.models[sel.value];
  const pool = ensurePool();
  if (pool) pool.entries = pool.entries.filter((e) => (e.provider || '') !== sel.value);
  const rest = providerKeys.value;
  sel.value = rest.indexOf('deepseek') >= 0 ? 'deepseek' : (rest[0] || 'deepseek');
  ensureModel(sel.value);
  ai.current_model = sel.value;
  await saveNow();
  toast('已删除平台 ' + name, 'ok');
}

function toggleEntry(entry, on) {
  entry.enabled = !!on;
}


/* 平台开关：ON = 至少一条启用（没有条目就按预设模型建一条），OFF = 全停用 */
function toggleProvider(on) {
  const pool = ensurePool();
  if (!pool) return;
  const rows = providerEntries.value;
  if (on) {
    if (!rows.length) {
      const fallback = String((conf.value && conf.value.model) || '').trim()
        || (presetOf(sel.value).models || [])[0] || '';
      if (!fallback) return toast('这个平台还没有模型：先点组头的「+」加一个', 'warn');
      pool.entries.push(makeEntry(fallback, true));
    } else rows.forEach((e) => { e.enabled = true; });
    pool.enabled = true;
    if (state.cfg.ai) state.cfg.ai.current_model = sel.value;
    toast('已启用 ' + cur.value.label, 'ok');
  } else {
    rows.forEach((e) => { e.enabled = false; });
    toast('已停用 ' + cur.value.label, 'ok');
  }
}

/* 平台级密钥 / 地址就是该平台所有通道的值：改了必须同步下去。
 * 为什么无条件覆盖：ai.pool 非空时真正发请求的是条目里的 api_key / base_url，
 * 只改 ai.models[key] 会让「界面显示新 Key、实际仍用旧 Key 调用」。 */
function syncEntries(patch) {
  providerEntries.value.forEach((e) => Object.assign(e, patch));
}

function setKey(v) {
  const box = conf.value;
  if (!box) return;
  box.api_key = v;
  syncEntries({ api_key: v });
}

function setBase(v) {
  const box = conf.value;
  if (!box) return;
  box.base_url = v;
  syncEntries({ base_url: v });
}

/* 「获取模型列表」（POST /ai/models）：界面入口已按用户要求去掉（模型区只剩「+ 添加」），
 * 函数与 remoteModels 留着，重新挂回去就是加个按钮的事。 */
const remoteModels = ref([]);


/* ── 模型 / 通道：折叠分组 ──
   列表 = 平台预设的 models + 已经加过的通道条目 + 「获取模型列表」拉回来的模型，三份去重后
   按模型系列分组（组头 = 系列名，行 = 模型）。已经是通道的行直接带整排按钮，避免用户
   再跑去另一个「通道」列表里找同一条。 */
const MODEL_KINDS = [
  { kind: 'rerank', text: '重排', re: /rerank/i },
  { kind: 'embed', text: '嵌入', re: /embed|bge|gte-|m3e|voyage/i },
  { kind: 'voice', text: '语音', re: /tts|voice|speech|audio|sovits|cosyvoice|whisper/i },
  { kind: 'image', text: '图像', re: /image|dall-e|flux|midjourney|stable-diffusion/i },
  { kind: 'vision', text: '视觉', re: /vision|-vl-|vl-max/i },
];

function modelKindOf(id) {
  const s = String(id || '');
  const hit = MODEL_KINDS.find((k) => k.re.test(s));
  return hit ? { kind: hit.kind, text: hit.text } : { kind: 'chat', text: '对话' };
}

/* 系列名：取最后一段（去掉 vendor/ 前缀），先在第一个 -_. 空格处截断。
   deepseek-chat → deepseek、qwen-plus → qwen、doubao-seed-2-1-pro-260915 → doubao、
   gpt-4o-mini → gpt、glm-4.6 → glm、DeepSeek-V4.1-Flash → DeepSeek；
   没有分隔符的再按版本号截（qwen3:8b → qwen）。 */
function familyOf(id) {
  const raw = String(id || '').trim();
  if (!raw) return '未填模型 ID';
  const last = raw.split('/').pop();
  const head = last.split(/[-_.\s]/)[0];
  if (head !== last && head.length >= 3) return head;
  const at = last.search(/\d/);
  let base = at > 1 ? last.slice(0, at) : last;
  base = base.replace(/[-_.\s]+$/, '');
  return base.length >= 2 ? base : last;
}

const modelRows = computed(() => {
  const seen = new Map();
  const add = (rawId, entry) => {
    const id = String(rawId || '').trim();
    // 没有模型 ID 的条目永远发不出请求（pool_entries 也会跳过它）：不往界面上摆
    if (!id) return;
    const key = id;
    const row = seen.get(key);
    if (row) {
      if (entry && !row.entry) row.entry = entry;
      return;
    }
    seen.set(key, { key, id, entry: entry || null, ...modelKindOf(id) });
  };
  const retired = retiredOf(sel.value);
  (preset.value.models || []).filter((m) => retired.indexOf(String(m).trim()) < 0).forEach((m) => add(m));
  remoteModels.value.forEach((m) => add(m));
  providerEntries.value.forEach((e) => add(e.model, e));
  return Array.from(seen.values());
});


/* 分组名：条目里存了 group 就用它（用户在「添加模型」弹窗里选的），否则按模型 ID 推断系列 */
function groupOf(row) {
  const own = String((row.entry && row.entry.group) || '').trim();
  return own || familyOf(row.id);
}

const modelGroups = computed(() => {
  const order = [];
  const index = new Map();
  modelRows.value.forEach((row) => {
    const name = groupOf(row);
    let g = index.get(name);
    if (!g) {
      g = { name, models: [] };
      index.set(name, g);
      order.push(g);
    }
    g.models.push(row);
  });
  return order;
});

const collapsedGroups = ref({});

function isCollapsed(name) {
  return !!collapsedGroups.value[name];
}

function toggleGroup(name) {
  collapsedGroups.value = { ...collapsedGroups.value, [name]: !collapsedGroups.value[name] };
}

/* 默认只展开第一组、其余折叠（用户要求）；换平台时按默认重新折一次，
 * 之后用户在页面上手动折叠 / 展开的状态不会被自动覆盖。 */
let groupDefaultDone = false;
function resetGroupCollapse() {
  const next = {};
  modelGroups.value.forEach((g, i) => { if (i > 0) next[g.name] = true; });
  collapsedGroups.value = next;
}
watch(sel, () => {
  resetGroupCollapse();
  groupDefaultDone = modelGroups.value.length > 0;
}, { immediate: true });
watch(() => modelGroups.value.map((g) => g.name).join('\u0000'), () => {
  if (groupDefaultDone || !modelGroups.value.length) return;
  groupDefaultDone = true;
  resetGroupCollapse();
});

/* 分组下拉的选项：当前平台已经出现的组（点组头的「+」进来的那一组一定在里面） */
const groupNames = computed(() => Array.from(new Set(modelGroups.value.map((g) => g.name).filter(Boolean))));

/* 单条模型测试 */
const testingRow = ref('');
const testOut = ref('');
const testBad = ref(false);

async function saveNow() {
  await nextTick();
  await flushSave();
}

function showTest(ok, text) {
  testBad.value = !ok;
  testOut.value = text;
}

async function testRow(entry) {
  if (testingRow.value) return;
  testingRow.value = entry.id || entry.model || 'row';
  showTest(true, '正在测试 ' + (entry.model || '这条通道') + '…');
  try {
    await saveNow();
    const r = await api('POST', '/ai/test', { text: '你好，请用一句话介绍你自己', entry: entry.id || '' });
    showTest(!!(r && r.ok), r && r.ok
      ? (entry.model || '通道') + ' 正常（耗时 ' + r.elapsed + 's）：' + (r.reply || '连接正常')
      : (entry.model || '通道') + ' 失败：' + ((r && r.error) || '未知错误'));
  } catch (err) {
    showTest(false, '测试失败：' + err.message);
  } finally {
    testingRow.value = '';
  }
}

/* 高级参数：复用「模型服务」宽弹窗，只改 temperature / max_tokens / timeout / 思考过程 */
const dialogOpen = ref(false);
const dialogKey = ref(0);
const dialogEntry = ref(null);
const dialogTarget = ref(null);

function openAdvanced(entry) {
  dialogTarget.value = entry;
  dialogEntry.value = { ...entry };
  dialogKey.value += 1;
  dialogOpen.value = true;
}

function patchOf(p) {
  return {
    name: String(p.name || '').trim(),
    provider: String(p.provider || sel.value).trim() || sel.value,
    model: String(p.model || '').trim(),
    api_key: String(p.api_key || '').trim(),
    base_url: String(p.base_url || '').trim(),
    temperature: Math.min(2, Math.max(0, clampNum(p.temperature, 0.7))),
    max_tokens: Math.round(Math.min(8000, Math.max(1, clampInt(p.max_tokens, 200)))),
    timeout: Math.min(300, Math.max(1, clampNum(p.timeout, 30))),
    enabled: p.enabled !== false,
    primary: !!p.primary,
    disable_thinking: p.thinking === 'off' ? true : (p.thinking === 'on' ? false : null),
  };
}

async function saveAdvanced(p) {
  const target = dialogTarget.value;
  if (target) Object.assign(target, patchOf(p));
  dialogOpen.value = false;
  await saveNow();
  toast('已保存高级参数', 'ok');
}

async function testDialogForm(p) {
  await saveNow();
  const patch = patchOf(p);
  const r = await api('POST', '/ai/test', { text: '你好，请用一句话介绍你自己', entry: { ...patch, id: 'dialog' } });
  return r && r.ok ? (r.reply || '连接正常') + '（' + r.elapsed + 's）' : '失败：' + ((r && r.error) || '未知错误');
}

/* 顶部状态（保存状态统一在底栏右侧显示，这里不再放徽标） */
const disableThinking = computed({
  get: () => !!(state.cfg.ai && state.cfg.ai.disable_thinking !== false),
  set: (v) => {
    if (state.cfg.ai) state.cfg.ai.disable_thinking = !!v;
  },
});

const status = ref({});
const loadingStatus = ref(false);

/* 底栏状态只描述「当前选中的这个平台」：/api/ai/status 的 provider/model 是全局最近一次
 * 实际调用（池子里可能混着好几家），以前不管在哪个平台页面都写「当前生效：豆包 / …」，
 * 站在 deepseek 的页面上看到豆包的模型会让人以为配错了。现在按 sel 分三种说法。 */
const statusProvider = computed(() => String((status.value && status.value.provider) || ''));
const statusModel = computed(() => String((status.value && status.value.model) || ''));
const hereActive = computed(() => !!statusProvider.value && statusProvider.value === sel.value);
const hereEnabled = computed(() => providerEntries.value.filter((e) => e.enabled !== false));
const hereLastError = computed(() => {
  const e = status.value && status.value.last_error;
  return e && String(e.provider || '') === sel.value ? e : null;
});

/* 底栏这行永远以「当前选中的这个平台」开头，先讲本平台的模型情况，再补一句
 * 调用现在落在谁身上——站在哪家页面就先说哪家，别让人以为配错了。 */
const statusText = computed(() => {
  if (!status.value || !Object.keys(status.value).length) return cur.value.label + ' · 还没有拿到模型状态';
  const name = cur.value.label;
  const own = providerEntries.value.length
    ? (hereEnabled.value.length
      ? providerEntries.value.length + ' 条模型 · ' + hereEnabled.value.length + ' 条在用'
      : providerEntries.value.length + ' 条模型都已停用')
    : '本平台还没有模型';
  if (hereActive.value) {
    const eff = name + ' · 生效中：' + (statusModel.value || '-');
    const e = hereLastError.value;
    if (!e) return eff + ' · 没有失败记录';
    return eff + ' · 上次失败 ' + clockOf(e.ts) + ' · ' + String(e.message || '');
  }
  const other = statusProvider.value
    ? (labelOf(statusProvider.value) || statusProvider.value) + ' / ' + (statusModel.value || '-')
    : '';
  return name + ' · ' + own + ' · ' + (other ? '本平台未生效，当前调用走 ' + other : '本平台未生效，当前没有平台在生效');
});

/* 怎么把调用切回来：放 tooltip，底栏那行只留状态，不再在正文里塞长句说明 */
const statusTip = computed(() => {
  if (hereActive.value) return '这个平台就是最近一次真正调用的平台。';
  if (!providerEntries.value.length) return '这个平台还没有模型，先在下面加模型，右上「启用平台」才有意义。';
  if (!hereEnabled.value.length) return '这个平台的模型都是停用状态，打开某条模型的开关它才会参与调用。';
  return '右上「启用平台」控制这家是否参与调用；具体走哪家由最近一次实际调用决定，点右侧「刷新状态」看最新结果。';
});

async function loadStatus() {
  loadingStatus.value = true;
  try {
    status.value = (await api('GET', '/ai/status')) || {};
  } catch (err) {
    status.value = {};
  } finally {
    loadingStatus.value = false;
  }
}

const refreshing = ref(false);

async function refreshProviders() {
  refreshing.value = true;
  try {
    state.providers = await api('GET', '/providers');
    ensureModel(sel.value);
    toast('服务商列表已刷新', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    refreshing.value = false;
  }
}

/* 选中平台跟着 ai.current_model 走（外部切换后左侧高亮要跟上） */
watch(
  () => state.cfg && state.cfg.ai && state.cfg.ai.current_model,
  (v) => {
    if (v && v !== sel.value && providerKeys.value.indexOf(v) >= 0) sel.value = v;
  }
);

onMounted(() => {
  /* current_model 可能指向已经被过滤掉的垃圾键（老版本的模型 ID），落到真实平台列表的第一个 */
  const cur0 = (state.cfg.ai && state.cfg.ai.current_model) || '';
  const keys = providerKeys.value;
  const first = keys.indexOf(cur0) >= 0 ? cur0 : (keys[0] || 'deepseek');
  sel.value = first;
  ensureModel(first);
  ensurePool();
  loadStatus();
});
</script>

<style scoped src="./ModelSettingsView.css"></style>
