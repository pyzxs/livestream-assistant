<template>
  <div class="page active">
    <!-- 配置未加载完成时的占位，避免绑定空对象 -->
    <div v-if="!ready" class="panel">
      <span class="panel-title">AI 回复</span>
      <div class="hint">正在加载配置……</div>
    </div>

    <template v-else>
      <div class="cols reply-cols">
        <!-- ───────────── 左列：策略 ───────────── -->
        <div class="col" style="width: 300px; flex: none">
          <div class="panel card-strategy">
            <span class="panel-title">
              回复策略
              <span class="actions">
                <span class="badge" :class="cfg.ai_reply.enabled ? 'ok' : 'mute'">{{ cfg.ai_reply.enabled ? '已启用' : '已关闭' }}</span>
                <button class="btn small" title="让模型忘掉这一场已经聊过的内容（商品设置、关键词回复都不受影响）。换品、连播第二场、发现它在翻旧话时点一下" @click="clearMemory">清空记忆</button>
              </span>
            </span>
            <div class="row">
              <label class="switch" title="关闭后弹幕照常展示，只是不再调用模型；关键词、欢迎等播报不受影响。"><input v-model="cfg.ai_reply.enabled" type="checkbox" /><span class="track"></span>启用 AI 自动回复</label>
            </div>
            <div class="field" style="margin-top: 10px; max-width: 200px">
              <span class="lbl">回复带用户名（%）</span>
              <input
                type="number"
                min="0"
                max="100"
                step="10"
                :value="cfg.ai_reply.mention_user_probability"
                @change="updInt(cfg.ai_reply, 'mention_user_probability', $event, 100)"
              />
              <span class="sub">按比例决定是否把观众昵称带进提示词；0 = 都不带，100 = 每条都带</span>
            </div>
            <div class="panel-section">
              <div class="sec-title">节奏与长度</div>
              <div class="form-grid" style="grid-template-columns: 1fr 1fr">
                <div class="field">
                  <span class="lbl">回复冷却（秒）</span>
                  <input
                    type="number"
                    min="0"
                    step="1"
                    :value="cfg.ai_reply.cooldown"
                    @change="updNum(cfg.ai_reply, 'cooldown', $event, 2)"
                  />
                  <span class="sub">0 = 不限制间隔</span>
                </div>
                <div class="field">
                  <span class="lbl">同条弹幕最多回</span>
                  <input
                    type="number"
                    min="0"
                    step="1"
                    :value="cfg.ai_reply.max_reply_per_message"
                    @change="updInt(cfg.ai_reply, 'max_reply_per_message', $event, 1)"
                  />
                  <span class="sub">0 = 不限制次数</span>
                </div>
              </div>
              <div class="form-grid" style="grid-template-columns: 1fr 1fr; margin-top: 10px">
                <div class="field">
                  <span class="lbl">回复字数上限</span>
                  <input
                    type="number"
                    min="10"
                    max="400"
                    step="10"
                    :value="cfg.ai_reply.max_chars"
                    @change="updInt(cfg.ai_reply, 'max_chars', $event, 40)"
                  />
                  <span class="sub">写进提示词，超长按句 / 逗号收口</span>
                </div>
                <div class="field">
                  <span class="lbl">待播上限（条）</span>
                  <input
                    type="number"
                    min="0"
                    step="1"
                    :value="cfg.ai_reply.max_pending"
                    @change="updInt(cfg.ai_reply, 'max_pending', $event, 3)"
                  />
                  <span class="sub">0 = 不限制</span>
                </div>
                <div class="field">
                  <span class="lbl">回复预算（秒）</span>
                  <input
                    type="number"
                    min="0"
                    step="1"
                    :value="cfg.ai_reply.max_age"
                    @change="updNum(cfg.ai_reply, 'max_age', $event, 8)"
                  />
                  <span class="sub">从弹幕到达算起，超过预算的回复作废不播；0 = 用播报老化上限</span>
                </div>
              </div>
            </div>

            <div class="panel-section">
              <div class="sec-title">弹幕去重</div>
              <div class="row">
                <label class="switch"><input v-model="cfg.ai_reply.dedupe.enabled" type="checkbox" /><span class="track"></span>启用去重</label>
              </div>
              <div class="field" style="margin-top: 10px; max-width: 180px">
                <span class="lbl">去重窗口（秒）</span>
                <input
                  type="number"
                  min="0"
                  step="5"
                  :value="cfg.ai_reply.dedupe.window"
                  @change="updInt(cfg.ai_reply.dedupe, 'window', $event, 60)"
                />
              </div>
              <div class="hint" style="margin-top: 8px">窗口内同一个人的同一句话只回一次；只影响 AI 回复，不影响弹幕展示。</div>
            </div>

            <div class="panel-section">
              <div class="sec-title">批量回复</div>
              <div class="row">
                <label class="switch"><input v-model="cfg.ai_reply.batch.enabled" type="checkbox" /><span class="track"></span>启用批量回复</label>
              </div>
              <div class="form-grid" style="grid-template-columns: 1fr 1fr; margin-top: 10px">
                <div class="field">
                  <span class="lbl">间隔（秒）</span>
                  <input
                    type="number"
                    min="1"
                    step="1"
                    :value="cfg.ai_reply.batch.interval"
                    @change="updNum(cfg.ai_reply.batch, 'interval', $event, 3)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">每批条数</span>
                  <input
                    type="number"
                    min="1"
                    step="1"
                    :value="cfg.ai_reply.batch.batch_size"
                    @change="updInt(cfg.ai_reply.batch, 'batch_size', $event, 3)"
                  />
                </div>
              </div>
              <div class="hint" style="margin-top: 8px">{{ batchHint }}</div>
            </div>

            <div class="panel-section">
              <div class="sec-title">选哪条说</div>
              <div class="row">
                <label class="switch" title="给每条弹幕打分：问句 / 粉丝 / 付费观众加分，「最近刚回过」扣分；低于门槛的不调用模型">
                  <input v-model="cfg.ai_reply.score_enabled" type="checkbox" /><span class="track"></span>启用评分门槛
                </label>
              </div>
              <div class="form-grid" style="grid-template-columns: 1fr 1fr 1fr; margin-top: 10px">
                <div class="field">
                  <span class="lbl">门槛分数</span>
                  <input
                    type="number"
                    min="0"
                    step="0.5"
                    :value="cfg.ai_reply.score_threshold"
                    @change="updNum(cfg.ai_reply, 'score_threshold', $event, 1)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">问句加分</span>
                  <input
                    type="number"
                    step="0.5"
                    :value="cfg.ai_reply.score_question"
                    @change="updNum(cfg.ai_reply, 'score_question', $event, 2)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">粉丝加分</span>
                  <input
                    type="number"
                    step="0.5"
                    :value="cfg.ai_reply.score_fan"
                    @change="updNum(cfg.ai_reply, 'score_fan', $event, 1.5)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">付费观众加分</span>
                  <input
                    type="number"
                    step="0.5"
                    :value="cfg.ai_reply.score_paid"
                    @change="updNum(cfg.ai_reply, 'score_paid', $event, 1.5)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">最近回过扣分</span>
                  <input
                    type="number"
                    step="0.5"
                    :value="cfg.ai_reply.score_recent"
                    @change="updNum(cfg.ai_reply, 'score_recent', $event, -2)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">最近窗口（秒）</span>
                  <input
                    type="number"
                    min="1"
                    step="10"
                    :value="cfg.ai_reply.score_recent_window"
                    @change="updNum(cfg.ai_reply, 'score_recent_window', $event, 120)"
                  />
                </div>
              </div>
              <div class="hint" style="margin-top: 8px">总分低于门槛的弹幕直接跳过（不调用模型、不占队列）；门槛设 0 = 每条都回。</div>
            </div>

            <div class="panel-section">
              <div class="sec-title">安全与增强</div>
              <div class="row">
                <label class="switch" title="把当前观众的粉丝档案（昵称 / 标签 / 主播备注 / 累计互动）带进提示词，AI 回复更懂老观众">
                  <input v-model="cfg.ai_reply.fan_profile_enabled" type="checkbox" /><span class="track"></span>参考观众档案
                </label>
              </div>
              <div class="row">
                <label class="switch" title="回复前先在话术库里按关键词 / 相近度找几条可用话术和知识，一起交给模型参考">
                  <input v-model="cfg.ai_reply.knowledge_enabled" type="checkbox" /><span class="track"></span>知识库 / 话术召回
                </label>
              </div>
              <div class="form-grid" style="grid-template-columns: 1fr 1fr; margin-top: 10px">
                <div class="field">
                  <span class="lbl">召回条数</span>
                  <input
                    type="number"
                    min="1"
                    max="10"
                    step="1"
                    :value="cfg.ai_reply.knowledge_top"
                    @change="updInt(cfg.ai_reply, 'knowledge_top', $event, 3)"
                  />
                </div>
                <div class="field">
                  <span class="lbl">召回字数上限</span>
                  <input
                    type="number"
                    min="200"
                    max="4000"
                    step="100"
                    :value="cfg.ai_reply.knowledge_max_chars"
                    @change="updInt(cfg.ai_reply, 'knowledge_max_chars', $event, 800)"
                  />
                </div>
              </div>
            </div>
          </div>

        </div>


      </div>
    </template>
  </div>
</template>

<script setup>
/* 回复设置：左列（回复策略）+ 右列（过滤规则）；「叫弹幕」卡片 2026-11-27 按用户要求删除。
 * 2026-12 用户要求：右栏的「规则测试」和「测试回复」两块整块去掉（页面上不再做演练）。
 * 现在作为「开播准备 › 回复设置」子页签嵌入（views/LiveSetupView.vue），不再单独占侧栏。
 * 「人设与提示词」「示例对话」在「开播准备 › 主播设置」（views/LiveSetupView.vue）：2026-12 用户要求
 * 这一页不再放「去开播准备」的指路面板，回复设置只留怎么回复（策略 / 过滤）；
 * 模型服务（API Key / Base URL / 模型 / 参数）在「系统设置」页，见 views/SettingsView.vue；
 * 「话术生成 / 改写」在「实时话术」页（views/RealtimeView.vue 的合并工作台），生成结果直接进话术库。
 *
 * 约定：
 * - 配置全部直接绑 state.cfg，App.vue 里 installAutoSave 的 deep watch 会自动防抖落盘（700ms），
 *   所以页面里不再给每块放「保存」按钮；保存状态统一在底栏右侧（store.js 的 saveState），这里只留「立即保存 / 刷新状态」。
 * - 需要「已保存再执行」的动作（测试连接）仍先 await saveNow()，
 *   否则后端读到的还是上一版配置。
 * - 过滤规则按后端真实实现镜像（src/app/chat/services/filters.py 的
 *   parse_rules/match、src/core/utils.py 的 render_template），保证预览与真实一致。
 * - 2026-12 用户要求「去掉圈起来的场景，统一一种设置」：回复策略卡里原来「按直播间情况选」
 *   的四张场景卡（聊天互动 / 带货问价 / 高频弹幕 / 冷场·新人，点一下套一组参数）整块删除，
 *   参数只在「回复节奏与长度 / 弹幕去重 / 批量回复」里直接改，默认值就是原来聊天互动那一套。
 * - 紧接着用户又圈掉开关下面那一整块（.hint 说明 / .strategy-summary 摘要行 / details 里的
 *   「回复参数：…」标题）：卡片里开关之后直接就是三个 .panel-section，不再有折叠壳、
 *   不再有摘要行。那句「关闭后弹幕照常展示…」挪进开关的 title 提示，别再渲染成可见段落。 */
import { computed, nextTick } from 'vue';
import { flushSave, modal, saveState, state, toast } from '../lib/store';
import { api } from '../lib/http';
import { clampInt, clampNum } from '../lib/util';

const cfg = computed(() => state.cfg || {});

/* 2026-12 用户要求：去掉「按直播间情况选」那四张场景卡，回复参数只留一种，
 * 全部在下面的「回复节奏与长度 / 弹幕去重 / 批量回复」里直接调。
 * 原来的 SCENES 预设表（聊天互动 / 带货问价 / 高频弹幕 / 冷场·新人）连同 applyScene 一起删除，
 * 默认值就是原「聊天互动」那一套：冷却 2 秒 / 40 字 / 待播 3 条 / 开去重 / 逐条回。 */
const ready = computed(() => !!(state.cfg && state.cfg.ai && state.cfg.ai_reply && state.cfg.realtime_script));

/* 清空 AI 记忆：原来挂在「开播准备 › 商品设置 › 开新一场」上，那个按钮已经去掉，
   现在放在这——它影响的是 AI 怎么回话，跟商品怎么进提示词没关系。
   只清对话记忆，不动商品清单、不影响关键词回复和播报队列。 */
async function clearMemory() {
  const r = await modal({
    title: '清空 AI 记忆',
    text: '模型会忘掉这一场已经聊过的内容（商品设置、关键词回复都不受影响）。确定清空吗？',
    okText: '清空',
  });
  if (!r) return;
  try {
    await api('POST', '/ai/memory/clear');
    toast('AI 记忆已清空', 'ok');
  } catch (err) {
    toast('清空失败：' + err.message, 'err');
  }
}

const batchHint = computed(() => {
  const b = (cfg.value.ai_reply && cfg.value.ai_reply.batch) || {};
  if (!b.enabled) return '关闭时每条弹幕各自触发一次模型调用。';
  const size = Number(b.batch_size) || 3;
  const interval = Number(b.interval) || 3;
  return '每 ' + interval + ' 秒把最多 ' + size + ' 条弹幕合并成一次模型调用、逐条回复，约 ' + ((size / interval) * 60).toFixed(1) + ' 条/分钟；只对未命中关键词回复的弹幕生效。';
});

/* ───────────── 过滤规则（镜像 src/app/chat/services/filters.py） ───────────── */



/* ───────────── 小工具 ───────────── */
/* 先等一次 tick 让 deep watch 标记脏数据，再落盘（否则 flushSave 会认为无改动） */
async function saveNow(announce) {
  await nextTick();
  await flushSave();
  if (!announce) return;
  if (saveState.dirty) {
    /* 刚 save 完的 0ms suppress 窗口里可能被挡过一次，稍等再补一次 */
    await new Promise((resolve) => setTimeout(resolve, 220));
    await flushSave();
  }
  if (saveState.dirty) {
    toast('保存失败，请稍后重试', 'err');
  } else toast('配置已保存', 'ok');
}

/* 数字输入统一走 :value + @change，传入的是事件对象本身：
 * - 空值/非法值回落到默认值，避免整份配置校验失败；
 * - 回落后的值直接写回输入框，否则「清空后再离开」会留下空框而与真实配置不一致。 */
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
/* 2026-11-27 用户先要求「每行 3 个卡片」，随后又要求去掉「叫弹幕」；
   现在只剩两张卡（回复策略 / 过滤规则），两栏铺开。
   原来的两个 .col 只是分组壳子，display:contents 让里面的 .panel 直接成为网格项。 */
.reply-cols {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px 12px;
  align-items: start;
}
.reply-cols > .col { display: contents; }
.reply-cols > .col > .panel { min-width: 0; }


/* 过滤规则卡：三列之后宽度变窄，内部两张规则仍并排；文本框高度封顶。 */
.save-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 12px 0 0;
  padding: 0 2px;
}
.fld-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}
.fld-head .cnt {
  flex: none;
  font-size: 10.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.preview {
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.75;
  color: var(--text-dim);
  white-space: pre-wrap;
  word-break: break-word;
}
.preview .dim {
  margin-bottom: 4px;
  font-family: inherit;
  color: var(--muted);
}
</style>
