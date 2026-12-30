<template>
  <Teleport to="body">
    <div class="msd-mask">
      <div class="msd" role="dialog" aria-modal="true">
        <div class="msd-head">
          <b>{{ title }}</b>
          <template v-if="showMeta">
            <span class="msd-name-lbl">名称</span>
            <input v-model="form.name" class="msd-name" type="text" placeholder="例如：主力 DeepSeek" />
          </template>
          <span class="grow"></span>
          <button class="msd-close" type="button" title="关闭" @click="emit('close')">×</button>
        </div>

        <div class="msd-body">
          <div class="panel msd-panel">
            <span class="panel-title">
              模型服务
              <span class="actions">
                <button class="btn small" type="button" :disabled="refreshing" @click="refreshProviders">
                  {{ refreshing ? '刷新中…' : '刷新服务' }}
                </button>
              </span>
            </span>
            <div class="panel-hint">AI 回复、实时话术、话术生成 / 改写共用这一份配置；填错会导致所有 AI 能力一起失效。</div>

            <div class="msd-top">
              <div class="field">
                <span class="lbl">服务</span>
                <select v-model="form.provider" @change="onProviderChange">
                  <option v-for="k in providerKeys" :key="k" :value="k">{{ providerLabel(k) }}</option>
                </select>
              </div>
              <div class="field">
                <span class="lbl">模型</span>
                <select v-model="form.modelChoice" @change="onModelChoice">
                  <option v-if="!modelOptions.length" value="">未选择</option>
                  <option v-for="m in modelOptions" :key="m" :value="m">{{ m }}</option>
                  <option value="__custom__">自定义…</option>
                </select>
                <input
                  v-if="form.modelChoice === '__custom__'"
                  v-model="form.model"
                  type="text"
                  class="mono"
                  placeholder="模型 ID，例如 deepseek-chat"
                  style="margin-top: 6px"
                />
              </div>
            </div>

            <div class="field" style="margin-top: 10px">
              <span class="lbl">API Key</span>
              <div class="row tight">
                <input
                  v-model="form.api_key"
                  class="grow mono"
                  :type="showKey ? 'text' : 'password'"
                  placeholder="sk-…"
                  autocomplete="off"
                  spellcheck="false"
                />
                <button class="btn small" type="button" @click="showKey = !showKey">{{ showKey ? '隐藏' : '显示' }}</button>
              </div>
              <span class="sub">密钥按真实值回填：本机（127.0.0.1）界面直接下发明文，点「隐藏」可临时遮住。</span>
            </div>

            <div class="field" style="margin-top: 10px">
              <span class="lbl">Base URL</span>
              <input v-model="form.base_url" class="mono" placeholder="留空使用服务商默认地址" spellcheck="false" />
            </div>

            <div class="msd-params">
              <div class="field">
                <span class="lbl">temperature</span>
                <input v-model="form.temperature" type="number" min="0" max="2" step="0.1" />
              </div>
              <div class="field">
                <span class="lbl">max_tokens</span>
                <input v-model="form.max_tokens" type="number" min="1" step="10" />
              </div>
              <div class="field">
                <span class="lbl">超时（秒）</span>
                <input v-model="form.timeout" type="number" min="1" step="5" />
              </div>
            </div>

            <div v-if="showMeta" class="msd-meta">
              <label class="switch"><input v-model="form.enabled" type="checkbox" /><span class="track"></span>启用这条模型</label>
              <label class="check"><input v-model="form.primary" type="checkbox" />设为主通道（优先用，失败再轮询）</label>
              <span class="sep"></span>
              <span class="hint">思考过程</span>
              <select v-model="form.thinking">
                <option value="inherit">跟随全局</option>
                <option value="off">关闭（推荐，出声快）</option>
                <option value="on">开启（保留思路）</option>
              </select>
            </div>

            <div class="msd-test">
              <button v-if="onTest" class="btn primary" type="button" :disabled="testing" @click="runTest">
                {{ testing ? '测试中…' : '测试连接' }}
              </button>
              <span class="hint">直接测试当前表单（不保存）；只发一次「你好」，验证连通性。</span>
              <span class="grow"></span>
            </div>
            <div v-if="testOut" class="model-test">{{ testOut }}</div>
          </div>
        </div>

        <div class="msd-foot">
          <span class="hint">{{ showMeta ? '保存后立即生效；主通道优先，其余按轮询使用。' : '默认模型只在「多模型轮询」关闭时使用。' }}</span>
          <span class="grow"></span>
          <button class="btn" type="button" @click="emit('close')">取消</button>
          <button class="btn primary" type="button" @click="submit">保存</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
/* 模型服务弹窗：按旧版「模型服务」表单的 2 列布局重排（服务 / 模型并排、API Key / Base URL 通栏、
 * 三个参数一行），用于模型列表的新增 / 编辑，也支持默认模型（showMeta=false）。
 * 测试按钮由父组件提供 onTest：父组件负责临时落盘 / 调 /ai/test / 返回文字结果。 */
import { computed, reactive, ref } from 'vue';
import { api } from '../lib/http';
import { state, toast } from '../lib/store';

const props = defineProps({
  title: { type: String, default: '模型服务' },
  entry: { type: Object, default: null },
  showMeta: { type: Boolean, default: true },
  providers: { type: Object, default: () => ({}) },
  defaultProvider: { type: String, default: '' },
  defaultName: { type: String, default: '' },
  onTest: { type: Function, default: null },
  onRefresh: { type: Function, default: null },
});
const emit = defineEmits(['save', 'close']);

const providerKeys = computed(() => {
  const keys = Object.keys(props.providers || {});
  if (keys.length) return keys;
  const seen = new Set();
  const out = [];
  [props.entry && props.entry.provider, props.defaultProvider].forEach((k) => {
    if (k && !seen.has(k)) { seen.add(k); out.push(k); }
  });
  return out.length ? out : ['deepseek'];
});

function providerLabel(key) {
  const p = (props.providers || {})[key] || {};
  return p.label || key || '未选择';
}

const initialProvider = (props.entry && props.entry.provider) || props.defaultProvider || providerKeys.value[0] || 'deepseek';
const form = reactive({
  name: (props.entry && props.entry.name) || props.defaultName || '',
  provider: initialProvider,
  model: (props.entry && props.entry.model) || '',
  modelChoice: '',
  api_key: (props.entry && props.entry.api_key) || '',
  base_url: (props.entry && props.entry.base_url) || '',
  temperature: props.entry && props.entry.temperature !== undefined ? props.entry.temperature : 0.7,
  max_tokens: props.entry && props.entry.max_tokens !== undefined ? props.entry.max_tokens : 200,
  timeout: props.entry && props.entry.timeout !== undefined ? props.entry.timeout : 30,
  enabled: props.entry ? props.entry.enabled !== false : true,
  primary: !!(props.entry && props.entry.primary),
  thinking: props.entry
    ? (props.entry.disable_thinking === true ? 'off' : (props.entry.disable_thinking === false ? 'on' : 'inherit'))
    : 'inherit',
});

const preset = computed(() => (props.providers || {})[form.provider] || {});

/* 新弹窗 / 服务商没填 Base URL 时，直接把该服务商的默认地址填进输入框；
 * 用户仍可改成自己的代理地址，保存后按输入框的值落配置。 */
if (!form.base_url) form.base_url = preset.value.base_url || '';

const modelOptions = computed(() => {
  const list = (preset.value.models || []).slice();
  if (form.model && list.indexOf(form.model) < 0) list.unshift(form.model);
  return list;
});

/* 初始模型选中：在候选里就用候选，不在就进「自定义」 */
const firstModel = (props.entry && props.entry.model) || (preset.value.models || [])[0] || '';
if (firstModel) {
  if ((preset.value.models || []).indexOf(firstModel) >= 0) form.modelChoice = firstModel;
  else form.modelChoice = '__custom__';
}
const showKey = ref(true);
const testing = ref(false);
const refreshing = ref(false);
const testOut = ref('');

function onProviderChange() {
  const presetModels = preset.value.models || [];
  form.model = '';
  form.modelChoice = presetModels[0] || '__custom__';
  // 选择服务后把该服务的默认 Base URL 直接填进输入框（不再是只显示在下面一行）
  form.base_url = preset.value.base_url || '';
}

function onModelChoice() {
  if (form.modelChoice !== '__custom__') form.model = form.modelChoice;
}

function payload() {
  return {
    name: String(form.name || '').trim(),
    provider: form.provider,
    model: form.modelChoice === '__custom__' ? String(form.model || '').trim() : String(form.modelChoice || '').trim(),
    api_key: String(form.api_key || '').trim(),
    base_url: String(form.base_url || '').trim(),
    temperature: form.temperature,
    max_tokens: form.max_tokens,
    timeout: form.timeout,
    enabled: !!form.enabled,
    primary: !!form.primary,
    thinking: form.thinking,
  };
}

function submit() {
  const p = payload();
  if (props.showMeta && !p.name) p.name = p.model || '未命名模型';
  emit('save', p);
}

async function refreshProviders() {
  refreshing.value = true;
  try {
    if (props.onRefresh) await props.onRefresh();
    else {
      state.providers = await api('GET', '/providers');
      toast('服务商列表已刷新', 'ok');
    }
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    refreshing.value = false;
  }
}

async function runTest() {
  if (!props.onTest) return;
  testing.value = true;
  testOut.value = '正在请求模型…';
  try {
    testOut.value = await props.onTest(payload());
  } catch (err) {
    testOut.value = '失败：' + err.message;
  } finally {
    testing.value = false;
  }
}
</script>

<style scoped>
.msd-mask {
  position: fixed; inset: 0; z-index: 90;
  display: flex; align-items: center; justify-content: center;
  padding: 2vh 2vw; background: rgba(15, 17, 26, .5);
}
.msd {
  width: min(780px, 94vw); max-height: 90vh;
  display: flex; flex-direction: column; overflow: hidden;
  background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius-lg);
  box-shadow: var(--shadow-2);
}
.msd-head {
  flex: none; display: flex; align-items: center; gap: 8px;
  padding: 9px 14px; background: var(--surface); border-bottom: 1px solid var(--border);
}
.msd-head b { font-size: 14px; flex: none; }
.msd-name-lbl { font-size: 11.5px; color: var(--muted); flex: none; margin-left: 8px; }
.msd-name { width: 220px; height: 28px; }
.msd-close {
  width: 26px; height: 26px; border: 0; border-radius: 6px; background: transparent;
  color: var(--muted); cursor: pointer; font-size: 18px; line-height: 1; display: grid; place-items: center;
}
.msd-close:hover { background: var(--surface-3); color: var(--text); }
.msd-body { flex: 1; min-height: 0; overflow: auto; padding: 12px 14px; }
.msd-panel { padding: 14px 18px 16px; }
.msd-top { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 14px; }
.msd-params { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px 14px; margin-top: 10px; }
.msd-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; margin-top: 12px; }
.msd-meta select { width: auto; min-width: 130px; height: 28px; }
.msd-test { display: flex; align-items: center; gap: 10px; margin-top: 12px; }
.msd-foot {
  flex: none; display: flex; align-items: center; gap: 10px;
  padding: 9px 14px; background: var(--surface); border-top: 1px solid var(--border);
}
@media (max-width: 700px) {
  .msd-top, .msd-params { grid-template-columns: 1fr; }
  .msd-name-lbl { display: none; }
  .msd-name { width: 150px; }
}
</style>
