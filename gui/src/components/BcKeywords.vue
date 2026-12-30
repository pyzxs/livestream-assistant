<template>
  <div class="panel" id="bc-keyword">
    <span class="panel-title">
      关键词回复
      <span class="actions">
        <span class="hint">{{ rules.length }} 个关键词</span>
        <button class="btn small icon-only" title="刷新关键词列表" aria-label="刷新" @click="refresh">
          <UiIcon name="refresh" /><span class="sr-only">刷新</span>
        </button>
        <button class="btn small primary" @click="addRule">新增关键词</button>
      </span>
    </span>
    <div class="row" style="margin-top: 8px">
      <span class="hint">同一用户关键字冷却（秒）</span>
      <NumInput
        :model-value="userCooldown"
        :step="1"
        :min="0"
        integer
        style="width: 84px"
        @update:model-value="setUserCooldown($event)"
      />
      <!-- 2026-12-25 用户：「关键词也要像礼品增加一个全局开关，礼品插队，就会快速切换，
           要不走正常的队列」——和礼物管理的「礼物插队」同一个语义。 -->
      <span class="hint" style="margin-left: 14px">关键词插队</span>
      <label class="switch" :title="keywordJump ? '打开：关键词回复 / 动作来了就抢占当前正在播的内容，马上切换' : '关闭：关键词回复 / 动作按正常队列顺序播，不打断当前内容'">
        <input type="checkbox" :checked="keywordJump" @change="setKeywordJump($event.target.checked)" /><span class="track"></span>
      </label>
    </div>
    <div class="table-wrap" style="max-height: 260px; margin-top: 10px">
      <div v-if="!rules.length" class="empty">
        <div class="t">还没有关键词</div>
        <div class="s">点右上角「新增关键词」创建第一条回复规则</div>
      </div>
      <table v-else class="grid">
        <thead>
          <tr>
            <th>关键词</th>
            <th style="width:230px">动作</th>
            <th style="width:230px">连续动作</th>
            <th style="width:100px">匹配模式</th>
            <th class="center" style="width:80px">回复数量</th>
            <th class="center" style="width:110px">冷却时间(秒)</th>
            <th class="center" style="width:130px">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="rule in rules" :key="rule.keyword + '|' + rule.mode">
            <td :title="rule.audio ? '素材：' + rule.audio : ''">{{ rule.keyword }}</td>
            <td>
              <button class="btn small kw-action" :title="actionTitle(rule)" @click="openAction(rule)">{{ actionSummary(rule) }}</button>
            </td>
            <td>
              <button class="btn small kw-cont" :class="{ 'kw-cont-ok': !!contOf(rule) }" :title="contTitle(rule)" @click="openContAction(rule)">{{ contSummary(rule) }}</button>
            </td>
            <td>{{ modeLabel(rule.mode) }}</td>
            <td class="center">{{ rule.count }}</td>
            <td class="center">{{ cooldownOf(rule) }}</td>
            <td class="center">
              <div class="row" style="gap: 6px; justify-content: center">
                <button class="btn small" @click="editRule(rule)">编辑</button>
                <button class="btn small danger" @click="deleteRule(rule)">删除</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <BcKeywordDialog
      :open="dialogOpen"
      :title="dialogTitle"
      :initial="dialogInitial"
      :initial-section="dialogInitialSection"
      :saving="dialogSaving"
      @close="closeRuleDialog"
      @save="onRuleDialogSave"
    />
  </div>
</template>

<script setup>
/* 关键词回复：GET/PUT/DELETE /keywords，冷却时间写 cfg.keyword_rules。
 * 2026-12 整块并进「播报设置」页；2026-11-27 起又按用户要求拆回独立子页签（播报回复页第 2 个）。
 * **模板里不要放根级注释**：注释 + div 会变成多根节点，外面用 v-show 切页签时直接失效。
 * 2026-12 弹窗里加了「类型」单选（文本 / 语音 / 视频）：文本走 TTS，语音直接播上传的音频，
 * 视频放画面；素材当场在弹窗里上传（POST /media/upload），播报设置页那张「素材库」表已经下线。
 * 类型不单独存：后端只有 audio 一个素材字段，靠后缀判断（见 typeOf）。
 * 对应旧前端 app.js 的 loadKeywords / editKeyword / 新增 / 删除。
 * 2026-11 按用户要求：删除挪到表格「操作」列（编辑后面），冷却时间挪进新增/编辑弹窗。 */
import { computed, nextTick, onActivated, onMounted, ref } from 'vue';
import { api } from '../lib/http.js';
import UiIcon from './UiIcon.vue';
import NumInput from './NumInput.vue';
import BcKeywordDialog from './BcKeywordDialog.vue';
import { flushSave, modal, reloadConfigQuiet, state, toast } from '../lib/store.js';
import { clampNum } from '../lib/util.js';
import { normalizeVideoFrame, normalizeVideoTrans } from '../lib/videoLook.js';

const DEFAULT_MODES = { contains: '包含', exact: '全匹配', regex: '正则表达式' };
const DEFAULT_COOLDOWN = 5;

const rules = ref([]);

/* 分节设置弹窗（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）：
 * 表格里的「动作 / 连续动作 / 编辑」都开同一张弹窗，只是打开时落在对应分节；
 * 弹窗里改的是本地草稿，点「保存」才走 saveRule 落盘，取消 / × / Esc 都不写。 */
const dialogOpen = ref(false);
const dialogRule = ref(null);
const dialogInitial = ref(null);
const dialogInitialSection = ref('basic');
const dialogTitle = ref('');
const dialogSaving = ref(false);

/* 同一用户关键字冷却：整份配置里只有这一个值（cfg.keyword_user_cooldown），改完自动保存。
 * 0 = 不限制；和每条规则自己的「冷却时间」叠加生效。 */
const userCooldown = computed(() => {
  const v = state.cfg && state.cfg.keyword_user_cooldown;
  return v === undefined || v === null ? 0 : v;
});

function setUserCooldown(raw) {
  const value = Math.max(0, Math.round(Number(raw) || 0));
  if (state.cfg) state.cfg.keyword_user_cooldown = value;
}

/* 关键词插队（cfg.keyword_options.jump_queue）：和礼物的「礼物插队」同一套语义。
 * 打开后关键词命中时优先播 / 抢占当前正在播的内容；关闭就按正常队列排队。 */
const keywordJump = computed(() => {
  const opts = state.cfg && state.cfg.keyword_options;
  return !!(opts && opts.jump_queue === true);
});

function setKeywordJump(on) {
  if (!state.cfg) return;
  if (!state.cfg.keyword_options || typeof state.cfg.keyword_options !== 'object') state.cfg.keyword_options = {};
  state.cfg.keyword_options.jump_queue = !!on;
}

function modes() {
  return (state.meta && state.meta.keywordModes) || DEFAULT_MODES;
}

function modeLabel(mode) {
  const m = modes();
  return m[mode] || mode || '包含';
}

/* 冷却 / 启用都存在配置里（cfg.keyword_rules），文件里没有，所以按 keyword+mode 反查 */
function metaOf(rule) {
  const list = (state.cfg && state.cfg.keyword_rules) || [];
  return list.find((r) => r.keyword === rule.keyword && (r.mode || 'contains') === (rule.mode || 'contains')) || {};
}
function cooldownOf(rule) {
  const hit = metaOf(rule);
  return hit.cooldown !== undefined && hit.cooldown !== null ? hit.cooldown : 0;
}

/* ── 动作 / 连续动作（2026-11-28 用户要求：和礼物管理里的礼物列表一样）──
 * 动作 = 现在这套（文本 / 音频 / 视频），存在关键词库里（文本 reply + 一个素材 audio 字段）；
 * 连续动作 = 同一观众 30 秒内又在刷同一个关键词时改播的那套，只存在配置（cfg.keyword_rules），
 * 因为关键词库只有「文本 + 素材」两列，不想为它再改一次表结构。后端窗口是 KEYWORD_COMBO_WINDOW = 30s。 */
/* 关键词动作只有三种：文本 / 语音 / 视频。
 * 2026-12 用户「回复中把场景切换去掉」：原来的「场景」类型（audio 存 'scene:<场景id>'，命中切画面）
 * 整块下线，礼物管理里的「场景」动作保留。老数据由后端 library_service._keyword_audio() 读成空素材。 */
const TYPE_LABEL = { text: '文本', audio: '音频', video: '视频', ai: 'AI 即兴' };

function clip(text, n) {
  const s = String(text || '').replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n) + '…' : s;
}

function actionSummary(rule) {
  const t = typeOf(rule);
  if (t === 'ai') return 'AI 即兴 · ' + (clip(String(rule.text || '').split('\n')[0], 14) || '（现场生成）');
  if (t === 'text') return '文本 · ' + (clip(String(rule.text || '').split('\n')[0], 14) || '（空）');
  return (t === 'video' ? '视频 · ' : '音频 · ') + materialName(rule.audio);
}

function actionTitle(rule) {
  return '点一下改这条关键词的动作（文本 / 音频 / 视频 / AI 即兴），和礼物管理的「动作」一样';
}

function contOf(rule) {
  const m = metaOf(rule);
  const kind = String(m.cont_type || '');
  if (kind === 'ai') return { type: 'ai', text: m.cont_text || '', media: '' };
  if (kind === 'text') return m.cont_text ? { type: 'text', text: m.cont_text, media: '' } : null;
  if ((kind === 'audio' || kind === 'video') && m.cont_media) {
    return { type: kind, text: m.cont_text || '', media: m.cont_media };
  }
  return null;
}

function contSummary(rule) {
  const c = contOf(rule);
  if (!c) return '未设置';
  if (c.type === 'ai') return 'AI 即兴 · ' + (clip(c.text, 14) || '（现场生成）');
  if (c.type === 'text') return '文本 · ' + (clip(c.text, 14) || '（空）');
  return TYPE_LABEL[c.type] + ' · ' + materialName(c.media);
}

function contTitle(rule) {
  return contOf(rule)
    ? '点一下改「连续动作」：连着几条弹幕都是这个关键词时，第 2 条起用它'
    : '点一下配「连续动作」：连着几条弹幕都是这个关键词时改播它';
}

async function loadKeywords() {
  try {
    const r = await api('GET', '/keywords');
    rules.value = r.rules || [];
  } catch (err) {
    rules.value = [];
    toast('读取关键词失败：' + err.message, 'err');
  }
}

async function refresh() {
  await loadKeywords();
  toast('关键词配置已刷新', 'ok');
}

/* 规则只有一个 audio 字段（素材路径，相对 data）；「类型」是它的派生值：
 * 没挂素材 = 文本，挂了音频 = 语音，挂了视频 = 视频。这样后端和配置文件不用跟着改。 */
const VIDEO_RE = /\.(mp4|mov|mkv|avi|webm|flv)$/i;

function typeOf(rule) {
  /* 配置里显式声明的动作类型优先：ai（AI 即兴）没有素材，光看 audio 后缀只能派生成文本 */
  const declared = String(metaOf(rule).action_type || '').toLowerCase();
  if (declared === 'ai') return 'ai';
  if (declared === 'audio') return 'voice';
  if (declared === 'video') return 'video';
  if (declared === 'text') return 'text';
  const material = String((rule && rule.audio) || '');
  if (!material) return 'text';
  return VIDEO_RE.test(material) ? 'video' : 'voice';
}


function materialName(material) {
  const s = String(material || '');
  const parts = s.split('/');
  return parts[parts.length - 1] || s;
}

/* 弹窗取值 → {kind, text, media}：不设置时三项全清（后端按「三项都空 = 没有连续动作」判断） */
function contFromPayload(payload) {
  const kind = ['text', 'audio', 'video', 'ai'].includes(payload.cont_kind) ? payload.cont_kind : '';
  return {
    kind,
    text: (kind === 'text' || kind === 'ai') ? String(payload.cont_text || '').trim() : '',
    media: kind === 'audio' || kind === 'video' ? String(payload['cont_' + kind] || '') : '',
  };
}

/* 连续动作的校验：不设置随便过；选了类型就得填内容，缺什么提示什么 */
function checkCont(cont) {
  if (cont.kind === 'ai') return true;
  if (cont.kind === 'text' && !cont.text) {
    toast('连续动作选了「文本」，就把要说的话写上', 'warn');
    return false;
  }
  if ((cont.kind === 'audio' || cont.kind === 'video') && !cont.media) {
    toast(cont.kind === 'video' ? '连续动作是视频，请先选一个视频，或点「上传视频」' : '连续动作是音频，请先选一段音频，或点「上传音频」', 'warn');
    return false;
  }
  return true;
}

/* 把「冷却 / 启用」写进 cfg.keyword_rules（文件里没有这些字段）：
 * 即使冷却 = 0 也保留这一条，否则关掉的规则会丢。 */
function writeRuleMeta(keyword, mode, meta, rule) {
  const list = ((state.cfg && state.cfg.keyword_rules) || []).slice();
  const key = (v) => (v || 'contains');
  let hit = list.find((r) => r.keyword === keyword && key(r.mode) === key(mode));
  if (!hit) {
    const lines = (rule && rule.lines) || [];
    hit = {
      keyword,
      mode: key(mode),
      reply: lines[0] || '',
      replies: lines,
      cooldown: 0,
    };
    list.push(hit);
  }
  hit.cooldown = Math.max(0, Number(meta.cooldown) || 0);
  hit.enabled = meta.enabled !== false;
  /* meta.cont 有值才写：只改「动作」的那条路径不带连续动作，别把它顺手清掉 */
  if (meta.cont) {
    hit.cont_type = meta.cont.kind;
    hit.cont_text = meta.cont.text;
    hit.cont_media = meta.cont.media;
  }
  if (Object.prototype.hasOwnProperty.call(meta, 'action_type')) {
    hit.action_type = String(meta.action_type || '');
  }
  /* 视频动作的显示方式 / 入场转场（2026-12-26）：空串 = 跟随全局；转场 none = 直接切 */
  hit.video_frame = normalizeVideoFrame(meta.video_frame);
  hit.video_trans = normalizeVideoTrans(meta.video_trans);
  hit.cont_video_frame = normalizeVideoFrame(meta.cont_video_frame);
  hit.cont_video_trans = normalizeVideoTrans(meta.cont_video_trans);
  state.cfg.keyword_rules = list;
}

/* old = 编辑前的那条 {keyword, mode}：改了关键词/模式时一起发，后端才能把旧那条改名而不是另插一条 */
async function saveRule(payload, old) {
  const keyword = String(payload.keyword || '').trim();
  const mode = payload.mode || 'contains';
  const type = ['voice', 'video', 'ai'].includes(payload.type) ? payload.type : 'text';
  /* 文本永远原样带上：切成语音/视频时那句回退文本还留着，以后想换回文本不用重打 */
  const text = String(payload.text || '');
  const audio = type === 'voice'
    ? String(payload.voice || '')
    : type === 'video'
      ? String(payload.video || '')
      : '';
  const cooldown = Math.max(0, Math.round(clampNum(payload.cooldown, 0)));
  /* 弹窗里带了「连续动作」才写它（表格那颗「动作」按钮不带，保持原值不动） */
  const hasCont = Object.prototype.hasOwnProperty.call(payload, 'cont_kind');
  const cont = hasCont ? contFromPayload(payload) : null;
  if (!keyword) {
    toast('关键词不能为空', 'warn');
    return false;
  }
  if (type === 'text' && !text.trim()) {
    toast('文本回复不能为空（想播素材就把类型改成语音或视频）', 'warn');
    return false;
  }
  if ((type === 'voice' || type === 'video') && !audio) {
    toast(type === 'video' ? '请先选一个视频，或点「上传视频」' : '请先选一段语音，或点「上传语音」', 'warn');
    return false;
  }
  /* 连续动作在写库之前校验：不然关键词存进去了、连续动作却被拦下，看起来就是「保存了一半」 */
  if (hasCont && !checkCont(cont)) return false;
  const actionType = type === 'ai' ? 'ai' : (type === 'voice' ? 'audio' : type);
  const body = { keyword, mode, text, audio, action_type: actionType };
  if (old && old.keyword && (old.keyword !== keyword || (old.mode || 'contains') !== mode)) {
    body.old_keyword = old.keyword;
    body.old_mode = old.mode || 'contains';
  }
  try {
    await api('PUT', '/keywords', body);
    /* 先拉一次配置，避免把别的窗口刚改的 keyword_rules 覆盖掉；再写本条的冷却时间 */
    await reloadConfigQuiet();
    await loadKeywords();
    const saved = rules.value.find((x) => x.keyword === keyword && (x.mode || 'contains') === mode);
    writeRuleMeta(keyword, mode, {
      cooldown,
      enabled: payload.enabled !== false,
      cont,
      action_type: actionType,
      video_frame: normalizeVideoFrame(payload.video_frame),
      video_trans: normalizeVideoTrans(payload.video_trans),
      cont_video_frame: normalizeVideoFrame(payload.cont_video_frame),
      cont_video_trans: normalizeVideoTrans(payload.cont_video_trans),
    }, saved);
    await nextTick(); // 让 deep watch 先把 pendingDirty 标上，flushSave 才会真的发请求
    await flushSave();
    return true;
  } catch (err) {
    toast('保存失败：' + err.message, 'err');
    return false;
  }
}

/* 打开时把一条规则收敛成弹窗草稿：动作类型 / 素材 / 连续动作都从真实配置里读，
 * 这样无论从「动作」「连续动作」还是「编辑」进来，保存时都是整条规则（不会把别的字段写成默认值）。 */
function keywordDraft(rule) {
  const draft = {
    keyword: '',
    mode: 'contains',
    cooldown: DEFAULT_COOLDOWN,
    enabled: true,
    type: 'text',
    text: '',
    voice: '',
    video: '',
    video_frame: '',
    video_trans: 'none',
    cont_kind: '',
    cont_text: '',
    cont_audio: '',
    cont_video: '',
    cont_video_frame: '',
    cont_video_trans: 'none',
  };
  if (!rule) return draft;
  const type = typeOf(rule);
  const cont = contOf(rule);
  const meta = metaOf(rule);
  return {
    ...draft,
    keyword: rule.keyword || '',
    mode: rule.mode || 'contains',
    cooldown: cooldownOf(rule),
    enabled: meta.enabled !== false,
    type,
    text: rule.text || '',
    voice: type === 'voice' ? rule.audio || '' : '',
    video: type === 'video' ? rule.audio || '' : '',
    /* 视频动作的显示方式 / 入场转场只在配置里（和冷却 / 连续动作一起由后端在重载时接回来） */
    video_frame: normalizeVideoFrame(meta.video_frame),
    video_trans: normalizeVideoTrans(meta.video_trans),
    cont_kind: cont ? cont.type : '',
    cont_text: cont ? cont.text || '' : '',
    cont_audio: cont && cont.type === 'audio' ? cont.media || '' : '',
    cont_video: cont && cont.type === 'video' ? cont.media || '' : '',
    cont_video_frame: normalizeVideoFrame(meta.cont_video_frame),
    cont_video_trans: normalizeVideoTrans(meta.cont_video_trans),
  };
}

function openRuleDialog(rule, section) {
  dialogRule.value = rule || null;
  dialogInitial.value = keywordDraft(rule);
  dialogInitialSection.value = section || 'basic';
  dialogTitle.value = rule ? '关键词设置 - ' + rule.keyword : '新增关键词';
  dialogOpen.value = true;
}
function closeRuleDialog() {
  if (dialogSaving.value) return;
  dialogOpen.value = false;
}
async function onRuleDialogSave(payload) {
  if (dialogSaving.value) return;
  const editing = dialogRule.value;
  dialogSaving.value = true;
  try {
    const ok = await saveRule(payload, editing);
    if (!ok) return;
    const keyword = String(payload.keyword || '').trim();
    const mode = payload.mode || 'contains';
    if (editing && keyword !== (editing.keyword || '')) {
      toast('已保存：关键词「' + (editing.keyword || '') + '」改成了「' + keyword + '」', 'ok');
    } else if (editing && mode !== (editing.mode || 'contains')) {
      toast('关键词已保存（匹配模式已更新）', 'ok');
    } else {
      toast(editing ? '关键词已保存' : '已新增关键词', 'ok');
    }
    dialogOpen.value = false;
  } finally {
    dialogSaving.value = false;
  }
}

/* 表格里的入口只决定打开弹窗落在哪个分节；字段全在弹窗里改。 */
function addRule() { openRuleDialog(null, 'basic'); }
function editRule(rule) { openRuleDialog(rule, 'basic'); }
function openAction(rule) { openRuleDialog(rule, 'action'); }
function openContAction(rule) { openRuleDialog(rule, 'cont'); }

/* 删除挪到表格行内：只删这一条，不再需要先选中 */
async function deleteRule(rule) {
  const r = await modal({ title: '删除关键词', text: '确定删除「' + rule.keyword + '」吗？', okText: '删除' });
  if (!r) return;
  try {
    const res = await api(
      'DELETE',
      '/keywords?keyword=' + encodeURIComponent(rule.keyword) + '&mode=' + encodeURIComponent(rule.mode || 'contains')
    );
    await reloadConfigQuiet();
    const key = (v) => (v || 'contains');
    const list = ((state.cfg && state.cfg.keyword_rules) || []).filter(
      (x) => !(x.keyword === rule.keyword && key(x.mode) === key(rule.mode))
    );
    state.cfg.keyword_rules = list;
    await nextTick();
    await flushSave();
    await loadKeywords();
    toast(res && res.ok === false ? '没找到「' + rule.keyword + '」，列表已刷新' : '已删除', res && res.ok === false ? 'warn' : 'ok');
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

onMounted(() => {
  loadKeywords();
});

onActivated(() => {
  loadKeywords();
});
</script>