<template>
  <div class="panel filter-panel card-filter">
    <span class="panel-title">
      过滤规则
      <span class="actions">
        <span v-if="allErrors.length" class="fr-warn" :title="errorDetail">有 {{ allErrors.length }} 条正则写错</span>
        <!-- 过滤总开关：接替标题栏原来那句说明文案（2026-12 用户要求改成开关） -->
        <label class="switch fr-switch" :title="filterEnabled ? '过滤总开关：当前开着。关掉后所有过滤规则一起停用，弹幕照常显示、照常回复' : '过滤总开关：当前关着。下面的规则都不生效，弹幕照常显示、照常回复；点一下重新打开'">
          <input v-model="filterEnabled" type="checkbox" aria-label="启用过滤规则" />
          <span class="track"></span>是否启动过滤
        </label>
        <button class="btn small" type="button" @click="openAdd">＋ 添加规则</button>
        <button class="btn small icon-only fr-fold" type="button" :title="folded ? '展开过滤规则' : '收起过滤规则'" :aria-label="folded ? '展开过滤规则' : '收起过滤规则'" @click="folded = !folded">
          <UiIcon :name="folded ? 'chevron-down' : 'chevron-up'" />
        </button>
      </span>
    </span>

    <!-- 合并列表：第一列类型，后面是规则 / 例子 / 匹配方式 / 删除 -->
    <div v-show="!folded" class="fr-body">
    <div v-if="rows.length" class="fr-table">
      <div class="fr-tr fr-th">
        <span>类型</span>
        <span>状态</span>
        <span>规则</span>
        <span>例子 / 原始规则</span>
        <span>匹配方式</span>
        <span></span>
      </div>
      <div class="fr-rows">
        <div v-for="row in rows" :key="row.filterKind + ':' + row.line" class="fr-tr" :class="{ bad: badKey(row), off: row.disabled }">
          <span class="fr-type" :class="row.filterKind" :title="kindLabel(row.filterKind)" :aria-label="kindLabel(row.filterKind)">
            <UiIcon :name="row.filterKind === 'content' ? 'message' : (row.filterKind === 'output' ? 'send' : 'user')" />
          </span>
          <label class="fr-mini" :title="row.disabled ? '已关闭：这条规则不生效，点一下开启' : '已启用：点一下关闭'">
            <input type="checkbox" :checked="!row.disabled" @change="toggleRow(row)" />
            <span class="fr-mini-track"></span>
          </label>
          <span class="fr-name" :title="row.raw">{{ labelOf(row) }}</span>
          <span class="fr-example" :class="{ raw: !isPreset(row) }" :title="sampleOf(row) || row.raw">{{ sampleOf(row) }}</span>
          <span class="fr-kind" :class="{ bad: badKey(row) }">{{ kindOf(row) }}</span>
          <button class="fr-x" type="button" title="删除这条规则" @click="removeRow(row)">×</button>
        </div>
      </div>
    </div>
    <div v-else class="fr-empty">
      <span class="hint">还没有规则：所有弹幕都会回复</span>
      <button class="btn small" type="button" @click="addRecommended">加上常用规则</button>
    </div>
    </div>

    <!-- 添加规则改为弹窗（2026-12 用户：「添加规则使用弹窗」） -->
    <div v-if="addOpen" class="modal-mask" @click.self="closeAdd">
      <div class="modal fr-dlg" role="dialog" aria-modal="true" aria-label="添加过滤规则">
        <div class="modal-head">
          添加过滤规则
          <button class="close" type="button" title="关闭" @click="closeAdd">×</button>
        </div>
        <div class="modal-body">
          <div class="fr-sec-title">添加到</div>
          <div class="fr-type-tabs">
            <button type="button" class="fr-type-tab" :class="{ active: addingKind === 'content' }" @click="pickAddingKind('content')">
              <span class="fr-type content"><UiIcon name="message" /></span>
              <span class="fr-tab-text"><b>内容过滤</b><small>拦弹幕内容</small></span>
            </button>
            <button type="button" class="fr-type-tab" :class="{ active: addingKind === 'username' }" @click="pickAddingKind('username')">
              <span class="fr-type username"><UiIcon name="user" /></span>
              <span class="fr-tab-text"><b>用户名过滤</b><small>拦观众昵称</small></span>
            </button>
            <button type="button" class="fr-type-tab" :class="{ active: addingKind === 'output' }" @click="pickAddingKind('output')">
              <span class="fr-type output"><UiIcon name="send" /></span>
              <span class="fr-tab-text"><b>输出过滤</b><small>拦 AI 回复里的导流 / 联系方式</small></span>
            </button>
          </div>
          <div class="fr-sec-title">常用规则<span class="hint">点一下直接添加</span></div>
          <div class="fr-presets">
            <button
              v-for="p in presetsOfAdding"
              :key="p.id"
              type="button"
              class="fr-preset"
              :class="{ on: isAdded(p, addingKind) }"
              :disabled="isAdded(p, addingKind)"
              :title="p.name + '：' + p.sample"
              @click="addPreset(p)"
            >
              <span class="pn">{{ p.name }}</span>
              <span class="ps">{{ p.sample }}</span>
              <span v-if="isAdded(p, addingKind)" class="pchk">✓ 已添加</span>
            </button>
          </div>
          <div class="fr-sec-title">自己写一条<span class="hint">不用懂正则</span></div>
          <div class="fr-custom">
            <div class="fr-custom-row">
              <select v-model="mode" class="fr-mode" title="选择怎么匹配">
                <option v-for="m in MODES" :key="m.id" :value="m.id">{{ m.label }}</option>
              </select>
              <input v-model="draft" class="fr-input" type="text" :placeholder="modePlaceholder" @keyup.enter="addCustom" />
              <button class="btn small primary" type="button" :disabled="!canAdd" @click="addCustom">添加</button>
            </div>
            <div v-if="draft.trim()" class="hint fr-preview">
              将添加：{{ previewLabel }}
              <span v-if="draftError" class="err-text">（{{ draftError }}）</span>
            </div>
          </div>
        </div>
        <div class="modal-foot">
          <button class="btn primary" type="button" @click="closeAdd">完成</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 过滤规则（2026-12-08 用户：「很多客户不会写正则」；随后要求两栏合一、第一列显示类型）。
 *
 * 一张表装两类规则：类型列写「内容过滤 / 用户名过滤」，后面是规则名、例子、匹配方式、删除。
 * 两类仍各有一份配置（content_filter_rules / username_filter_rules）和各自的开关，
 * 列表只是把它们并排展示，删改时写回各自那份文本。
 *
 * 存储没有变：一行一条的文本（# 注释、空行原样保留），老配置 / 规则包都能继续用。
 * 「哪行正则写错」仍问后端 /api/ai/filter/check：前端 JS 的 \w / \W 不认中文，
 * 自己判会和 Python 版对不上；试一句 / 高级文本 2026-12 已按用户要求整块去掉。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { state, toast } from '../lib/store.js';
import UiIcon from './UiIcon.vue';
import {
  appendRule,
  buildRule,
  describeBuilder,
  describeRule,
  findPresetFor,
  hasRule,
  parseRuleLines,
  removeRuleAt,
  ruleKindLabel,
  setRuleDisabled,
} from '../lib/filterRules.js';
import { presetsFor } from '../lib/filterPresets.js';

const KINDS = [
  { id: 'content', label: '内容过滤' },
  { id: 'username', label: '用户名过滤' },
  { id: 'output', label: '输出过滤' },
];
const MODES = [
  { id: 'contains', label: '包含这个词' },
  { id: 'starts', label: '以这个词开头' },
  { id: 'regex', label: '写正则（高级）' },
];

const aiReply = computed(() => (state.cfg && state.cfg.ai_reply) || null);

/* 过滤总开关：写 cfg.ai_reply.filter_enabled，后端 filters 三层（显示 / 回复 / 输出）共用。
 * 老配置 / 鸭子对象没有这个字段时按开着处理；它与三类的 *_filter_enabled（由逐行开关推导）
 * 相互独立，关掉再打开不会丢任何一行的启停状态。 */
const filterEnabled = computed({
  get: () => (aiReply.value ? aiReply.value.filter_enabled !== false : true),
  set: (value) => {
    if (aiReply.value) aiReply.value.filter_enabled = !!value;
  },
});

function rulesText(kind) {
  return String((aiReply.value && aiReply.value[kind + '_filter_rules']) || '');
}

function setRulesText(kind, value) {
  if (aiReply.value) aiReply.value[kind + '_filter_rules'] = String(value == null ? '' : value);
}

function isEnabled(kind) {
  return !!(aiReply.value && aiReply.value[kind + '_filter_enabled']);
}

function setEnabled(kind, value) {
  if (aiReply.value) aiReply.value[kind + '_filter_enabled'] = !!value;
}

const contentText = computed({
  get: () => rulesText('content'),
  set: (value) => setRulesText('content', value),
});
const usernameText = computed({
  get: () => rulesText('username'),
  set: (value) => setRulesText('username', value),
});
const contentRules = computed(() => parseRuleLines(contentText.value));
const usernameRules = computed(() => parseRuleLines(usernameText.value));
const outputRules = computed(() => parseRuleLines(rulesText('output')));
const rows = computed(() => [
  ...contentRules.value.map((rule) => ({ ...rule, filterKind: 'content' })),
  ...usernameRules.value.map((rule) => ({ ...rule, filterKind: 'username' })),
  ...outputRules.value.map((rule) => ({ ...rule, filterKind: 'output' })),
]);

const addOpen = ref(false);
/* 卡片折叠（2026-12 用户：标题栏图标能收起 / 展开）；记在 localStorage，刷新后保持 */
function readFold() {
  try { return localStorage.getItem('livestream.filterFolded') === '1'; } catch (err) { return false; }
}
const folded = ref(readFold());
watch(folded, (value) => {
  try { localStorage.setItem('livestream.filterFolded', value ? '1' : '0'); } catch (err) { /* 隐私模式忽略 */ }
});
const addingKind = ref('content');
const lastKind = ref('content');
const mode = ref('contains');
const draft = ref('');

const presetsOfAdding = computed(() => (addingKind.value ? presetsFor(addingKind.value) : []));

/* 后端自检结果：errors = 哪几行正则编译不过（行上标「写错」，标题栏汇总） */
const checks = reactive({
  content: { errors: [] },
  username: { errors: [] },
  output: { errors: [] },
});
const FILTER_KINDS = ['content', 'username', 'output'];
const badKeys = computed(() => {
  const keys = new Set();
  for (const kind of FILTER_KINDS) {
    for (const item of checks[kind].errors) keys.add(kind + ':' + Number(item.line));
  }
  return keys;
});
const allErrors = computed(() => FILTER_KINDS.flatMap((kind) =>
  checks[kind].errors.map((item) => ({ ...item, kind }))));
const errorDetail = computed(() => allErrors.value
  .map((item) => kindLabel(item.kind) + ' 第 ' + item.line + ' 行 ' + item.raw + '：' + item.error)
  .join('\n'));

const draftError = computed(() => {
  const text = draft.value.trim();
  if (!text || mode.value !== 'regex') return '';
  try {
    new RegExp(text);
    return '';
  } catch (err) {
    return '正则写错了：' + (err && err.message ? err.message : '语法不正确');
  }
});
const previewLine = computed(() => buildRule(mode.value, draft.value));
const previewLabel = computed(() => describeBuilder(mode.value, draft.value));
const canAdd = computed(() => !!draft.value.trim() && !draftError.value);
const modePlaceholder = computed(() => {
  if (mode.value === 'starts') return '输入开头，例如：粉丝';
  if (mode.value === 'regex') return '输入正则，例如：^用户\\d+$';
  return '输入一个词，例如：加微信';
});

function kindLabel(kind) {
  const hit = KINDS.find((item) => item.id === kind);
  return hit ? hit.label : '内容过滤';
}

function keyOf(row) {
  return row.filterKind + ':' + row.line;
}

function badKey(row) {
  return badKeys.value.has(keyOf(row));
}

function labelOf(row) {
  return describeRule(row, presetsFor(row.filterKind)).label;
}

function isPreset(row) {
  return !!findPresetFor(row.raw, presetsFor(row.filterKind));
}

function sampleOf(row) {
  const preset = findPresetFor(row.raw, presetsFor(row.filterKind));
  if (preset) return preset.sample || '';
  /* 认不出的正则：例子列直接显示原文，至少知道它长什么样 */
  return row.kind === 'regex' ? row.raw : '';
}

function kindOf(row) {
  return ruleKindLabel(row, badKey(row));
}

function openAdd() {
  addingKind.value = lastKind.value;
  draft.value = '';
  addOpen.value = true;
}

function closeAdd() {
  addOpen.value = false;
  draft.value = '';
}

function pickAddingKind(kind) {
  if (addingKind.value === kind) return;
  addingKind.value = kind;
  lastKind.value = kind;
  draft.value = '';
}

function isAdded(preset, kind) {
  const text = rulesText(kind);
  if (hasRule(text, preset.rule)) return true;
  return (preset.aliases || []).some((alias) => hasRule(text, alias));
}

function addPreset(preset) {
  if (!addingKind.value || isAdded(preset, addingKind.value)) return;
  lastKind.value = addingKind.value;
  setRulesText(addingKind.value, appendRule(rulesText(addingKind.value), preset.rule));
}

function addRecommended() {
  let added = 0;
  for (const kind of ['content', 'username']) {
    let next = rulesText(kind);
    for (const preset of presetsFor(kind)) {
      if (!preset.recommended) continue;
      if (hasRule(next, preset.rule)) continue;
      if ((preset.aliases || []).some((alias) => hasRule(next, alias))) continue;
      next = appendRule(next, preset.rule);
      added += 1;
    }
    if (next !== rulesText(kind)) setRulesText(kind, next);
  }
  if (!added) {
    toast('常用规则都已经在了');
    return;
  }
  toast('已加上 ' + added + ' 条常用规则');
}

function addCustom() {
  if (!addingKind.value || !canAdd.value) return;
  const line = previewLine.value;
  if (hasRule(rulesText(addingKind.value), line)) {
    toast('这条规则已经有了', 'warn');
    return;
  }
  lastKind.value = addingKind.value;
  setRulesText(addingKind.value, appendRule(rulesText(addingKind.value), line));
  draft.value = '';
}

function removeRow(row) {
  setRulesText(row.filterKind, removeRuleAt(rulesText(row.filterKind), row.index));
}

/** 每条规则自己的启停：写成「#! 规则」，后端当注释跳过，不用改过滤引擎。 */
function toggleRow(row) {
  setRulesText(row.filterKind, setRuleDisabled(rulesText(row.filterKind), row.index, !row.disabled));
}

/** 老配置里整类开关是 false 的：把该类所有规则写成 #!（保留「全关」意图），
 *  再让 syncEnabled 把开关维持成 false。 */
function disableAllRules(kind) {
  let changed = false;
  const lines = rulesText(kind).split(/\r?\n/).map((line) => {
    const text = line.trim();
    if (!text || text.charAt(0) === '#') return line;
    changed = true;
    return '#! ' + text;
  });
  if (changed) setRulesText(kind, lines.join('\n'));
}

/** 总开关不再暴露给界面，但后端仍按它整类跳过：由「有没有一条启用中的规则」推导，
 *  全部关掉 = 整类过滤（含兜底）关掉；开任意一条 = 整类生效。 */
function syncEnabled(kind) {
  const hasOn = parseRuleLines(rulesText(kind)).some((rule) => !rule.disabled);
  if (isEnabled(kind) !== hasOn) setEnabled(kind, hasOn);
}

/* ── 后端自检（防抖）──────────────────────────────────────────────
 * 只用来标「哪行正则写错」：不在前端判，JS 的 \w / \W 和 Python 对不上。 */
let checkTimer = 0;
let checkSeq = 0;

function scheduleCheck(delay) {
  if (checkTimer) clearTimeout(checkTimer);
  checkTimer = setTimeout(() => {
    checkTimer = 0;
    runChecks();
  }, delay);
}

async function runChecks() {
  const mine = ++checkSeq;
  await Promise.all(FILTER_KINDS.map(async (kind) => {
    try {
      const res = await api('POST', '/ai/filter/check', {
        kind,
        rules: rulesText(kind),
        enabled: isEnabled(kind),
        text: '',
      });
      if (mine !== checkSeq) return;
      checks[kind].errors = Array.isArray(res.errors) ? res.errors : [];
    } catch (err) {
      if (mine !== checkSeq) return;
      checks[kind].errors = [];
    }
  }));
}

watch([contentText, usernameText, outputRules], () => {
  syncEnabled('content');
  syncEnabled('username');
  syncEnabled('output');
  scheduleCheck(450);
});

function onKeydown(event) {
  if (event.key === 'Escape' && addOpen.value) {
    event.preventDefault();
    event.stopPropagation();
    closeAdd();
  }
}

onMounted(() => {
  /* 2026-12 用户去掉两个总开关：行内状态是唯一控制。老配置里整类开关是 false 的，
     先把该类的规则全部写成 #!（保留「全关」意图），再由 syncEnabled 维持开关。 */
  if (!isEnabled('content')) disableAllRules('content');
  if (!isEnabled('username')) disableAllRules('username');
  if (!isEnabled('output')) disableAllRules('output');
  syncEnabled('content');
  syncEnabled('username');
  syncEnabled('output');
  document.addEventListener('keydown', onKeydown, true);
  scheduleCheck(0);
});
onBeforeUnmount(() => {
  checkSeq += 1;
  if (checkTimer) clearTimeout(checkTimer);
  document.removeEventListener('keydown', onKeydown, true);
});
</script>

<style scoped src="./AiFilterRules.css"></style>
