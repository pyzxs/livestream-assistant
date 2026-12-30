<template>
  <div class="subpage page active gift-page" id="bc-gift">
    <!-- 左：直播源列表（2026-12 用户要求：第一个圈是直播源列表，右侧显示该源的礼物） -->
    <aside class="gift-sources panel">
      <span class="panel-title">直播源</span>
      <button
        v-for="p in LIVE_SOURCES"
        :key="p.key"
        class="gift-source"
        :class="{ active: source === p.key }"
        :title="p.label + ' · ' + countOf(p.key) + ' 个礼物'"
        @click="source = p.key"
      >
        <span class="gift-source-logo" :style="{ background: p.color }">{{ p.initial }}</span>
        <span class="gift-source-name">{{ p.label }}</span>
        <span v-if="isCurrent(p.key)" class="gift-source-dot" title="当前直播源"></span>
        <span class="gift-source-count">{{ countOf(p.key) }}</span>
      </button>
    </aside>

    <!-- 右：该直播源的礼物映射 -->
    <section class="gift-main panel">
      <div class="gift-head">
        <span class="gift-title">礼物映射</span>
        <span class="badge mute">{{ sourceLabel }} · 已启用 {{ enabledCount }} / 共 {{ rows.length }} 条</span>
        <!-- 总开关关着时表头也标一下，滚到长列表中间也知道现在不播 -->
        <span v-if="!giftReplyOn" class="badge warn">礼物回复已关闭</span>
        <span class="grow"></span>
        <button class="btn small" @click="pickUpload">上传素材</button>
        <button class="btn small primary" @click="openRuleSettings(null, 'basic', true)">＋ 新增映射</button>
        <input ref="uploadEl" type="file" accept="audio/*,video/*" hidden @change="onUpload" />
      </div>

      <!-- 2026-12 用户：「设置放到顶部，并还有一个开关是否启用礼物回复」——
           礼物设置从左侧「直播源」上面搬到页头下面横排一条（礼物插队 / 合并连击 / 播报间隔），
           并新增总开关「启用礼物回复」：关掉后整页礼物都不播报，映射原样保留。 -->
      <div class="gift-options-bar" :class="{ 'master-off': !giftReplyOn }">
        <div class="go-item">
          <span class="go-label">启用礼物回复</span>
          <label class="switch" :title="giftReplyOn ? '关掉后收到礼物不播报（映射保留）' : '打开后按下面的映射播报礼物'">
            <input type="checkbox" :checked="giftReplyOn" @change="setGiftOption('enabled', $event.target.checked)" /><span class="track"></span>
          </label>
        </div>
        <span class="go-sep"></span>
        <div class="go-item">
          <span class="go-label">礼物插队</span>
          <label class="switch" :title="'打开后礼物优先播'">
            <input type="checkbox" :checked="jumpQueue" @change="setGiftOption('jump_queue', $event.target.checked)" /><span class="track"></span>
          </label>
        </div>
        <div class="go-item">
          <span class="go-label">合并连击</span>
          <label class="switch" :title="'打开后连击合并播报'">
            <input type="checkbox" :checked="mergeCombo" @change="setGiftOption('merge_combo', $event.target.checked)" /><span class="track"></span>
          </label>
        </div>
        <span class="go-sep"></span>
        <!-- 2026-11-29 用户：礼物播报间隔从「回复设置」搬到礼物管理，礼物相关的东西放一页 -->
        <div class="go-item go-interval">
          <span class="go-label">礼物播报间隔</span>
          <NumInput class="gift-interval-num" :model-value="giftGap('min_interval')" :step="1" :min="0" integer title="最小间隔（秒）" @update:model-value="setGiftInterval('min_interval', $event)" />
          <span class="hint">至</span>
          <NumInput class="gift-interval-num" :model-value="giftGap('max_interval')" :step="1" :min="0" integer title="最大间隔（秒）" @update:model-value="setGiftInterval('max_interval', $event)" />
          <span class="hint">秒</span>
        </div>
      </div>
      <div class="gift-toolbar">
        <input v-model="search" class="gift-search" type="text" placeholder="搜礼物名 / 动作 / 素材" />
        <span class="hint">共 {{ rows.length }} 条 · 当前源 {{ sourceLabel }}（默认不启动，逐条打开）</span>
      </div>

      <div class="table-wrap gift-table">
        <div v-if="!rows.length" class="empty" style="padding: 28px 10px">
          <div class="t">这个直播源还没有礼物映射</div>
          <div class="s">点右上「＋ 新增映射」添加一条；没配的礼物走下面的兜底动作</div>
        </div>
        <table v-else class="grid">
          <thead>
            <tr>
              <th class="center" style="width: 56px">图标</th>
              <th style="width: 190px">名称</th>
              <th class="center" style="width: 76px">钻值</th>
              <th class="center" style="width: 84px">冷却(秒)</th>
              <th class="center" style="width: 78px">是否启用</th>
              <th style="width: 190px">动作（文本 / 音频 / 视频 / 场景 / AI 即兴）</th>
              <th style="width: 190px">连续动作（文本 / 音频 / 视频 / 场景 / AI 即兴）</th>
              <th style="width: 180px">后续动作（文本 / 音频 / 视频 / AI 即兴）</th>
              <th class="center" style="width: 178px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in pagedRows" :key="row.key" :class="{ off: !isOn(row) }">
              <td class="center">
                <img v-if="row.icon" class="gift-avatar gift-icon" :src="row.icon" :alt="row.name" :title="row.name" />
                <span v-else class="gift-avatar" :style="{ background: row.color }" :title="row.name">{{ row.initial }}</span>
              </td>
              <td>
                <div class="gift-name">
                  <span class="gift-name-text">{{ row.name || '未命名' }}</span>
                </div>
              </td>
              <td class="center">{{ row.value || 0 }}</td>
              <td class="center" :title="row.rule ? '冷却时间：' + cooldownOf(row.rule) + ' 秒（0 = 不限制）' : '还没有映射'">{{ row.rule ? cooldownOf(row.rule) : '—' }}</td>
              <td class="center">
                <label class="switch small" :title="isOn(row) ? '停用这个礼物' : '启用这个礼物'">
                  <input type="checkbox" :checked="isOn(row)" @change="toggleRow(row, $event.target.checked)" /><span class="track"></span>
                </label>
              </td>
              <td>
                <button class="btn small gift-act" :title="actionTitle(row.rule)" @click="openRuleSettings(row, 'action')">{{ actionSummary(row.rule) }}</button>
              </td>
              <td>
                <button class="btn small gift-act" :title="'连击（数量 > 1）时用什么动作'" @click="openRuleSettings(row, 'cont')">{{ contSummary(row.rule) }}</button>
              </td>
              <td>
                <!-- 后续动作（2026-12 用户）：接在动作 / 连续动作后面那一小段；
                     同类型会和动作合成一个文件，不同类型就先播动作再播它。 -->
                <button class="btn small gift-act" :title="'在动作（连击时是连续动作）后面紧接着播的一小段'" @click="openRuleSettings(row, 'follow')">{{ followSummary(row.rule) }}</button>
              </td>
              <td class="center">
                <!-- 编辑 / 删除两个图标必须排一行：全局 .icon-btn 是 display:grid（块级），不套 .icon-acts 会竖着堆两行。
                     2026-12 用户先说「礼物管理去掉删除」，现在又说「增加删除」——按最新要求加回删除（二次确认后真删）。 -->
                <span v-if="row.rule" class="icon-acts">
                  <button class="icon-btn" title="编辑" aria-label="编辑" @click="openRuleSettings(row, 'basic')"><UiIcon name="edit" /><span class="icon-label">编辑</span></button>
                  <!-- 2026-12 用户：「编辑按钮后，增加合成按钮，预先合成」——把动作 + 后续动作
                       提前拼好（后端 ffmpeg），第一次送礼就不用等转码。 -->
                  <button
                    class="icon-btn"
                    :title="'预先合成「动作 + 后续动作」' + (maxRepeatOf(row.rule) > 1 ? '（连击最多按 ' + maxRepeatOf(row.rule) + ' 次拼）' : '')"
                    aria-label="合成"
                    :disabled="!!prepping && prepping === ruleKey(row.rule)"
                    @click="preCompose(row)"
                  ><UiIcon :name="prepping === ruleKey(row.rule) ? 'refresh' : 'wand'" :class="{ spin: prepping === ruleKey(row.rule) }" /><span class="icon-label">{{ prepping === ruleKey(row.rule) ? '合成中' : '合成' }}</span></button>
                  <button class="icon-btn danger" title="删除" aria-label="删除" @click="removeRule(row.rule)"><UiIcon name="trash" /><span class="icon-label">删除</span></button>
                </span>
                <span v-else class="hint">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 分页：116 条这种长列表不能一次铺满，底部固定分页条 -->
      <div v-if="rows.length" class="gift-pager">
        <span class="hint">共 {{ rows.length }} 条 · 第 {{ page }} / {{ totalPages }} 页</span>
        <label class="gift-page-size">
          每页
          <select :value="pageSize" @change="changePageSize($event.target.value)">
            <option :value="10">10</option>
            <option :value="20">20</option>
            <option :value="50">50</option>
            <option :value="100">100</option>
          </select>
          条
        </label>
        <span class="grow"></span>
        <button class="btn small" :disabled="page <= 1" @click="page = 1">首页</button>
        <button class="btn small" :disabled="page <= 1" @click="page -= 1">上一页</button>
        <button
          v-for="n in pageNumbers"
          :key="n"
          class="btn small gift-page-num"
          :class="{ primary: n === page }"
          @click="page = n"
        >{{ n }}</button>
        <button class="btn small" :disabled="page >= totalPages" @click="page += 1">下一页</button>
        <button class="btn small" :disabled="page >= totalPages" @click="page = totalPages">末页</button>
      </div>

    </section>

    <BcGiftDialog
      :open="dialogOpen"
      :title="dialogTitle"
      :initial="dialogInitial"
      :initial-section="dialogInitialSection"
      :allow-name="dialogNameEditable"
      :gift="dialogRow"
      :scenes="sceneOptions()"
      :saving="dialogSaving"
      @close="closeRuleDialog"
      @save="onGiftDialogSave"
    />
  </div>
</template>

<script setup>
/* 礼物管理：左侧直播源列表 + 右侧该源的礼物映射。
 *
 * 配置存 cfg.gift_rules：
 *   {name, source, value, match, every, cooldown, action_type: text|audio|video|scene, text, media,
 *    cont_type|cont_text|cont_media, follow_type|follow_text|follow_media, enabled}
 * cooldown = 冷却时间（秒；0 = 不限制），2026-12 用户「礼物中也要像回复中一样增加冷却时间」：
 * 这条映射播过一次后 N 秒内再收到同一个礼物就静默跳过（后端 TaskEngine._dispatch_gift 里判）。
 * follow_* = 后续动作（2026-12 用户）：接在动作（连击时是连续动作）后面那一小段，
 * 只有 text|audio|video 三档；和动作同类型时后端用 ffmpeg 合成一个文件再播
 * （见 src/utils/media/compose.py 与 TaskEngine._run_gift_combined）。
 * 未匹配礼物存 cfg.gift_unmatched：{type: none|text|audio|video|scene, text, media}。
 * 「场景」动作（2026-12 用户：「在关键词回复或礼物动作中除了文本，音频、视频外增加上场景类型」）：
 * 场景不是素材文件，media 里存的是 'scene:<场景id>'，命中就把直播画面切到那一场（不播声音）。
 * 音频 / 视频素材走「素材库」/api/media/files，上传走 /api/media/upload；素材 rel 是相对 data 的路径。
 * 命中与「每 N 个」计数由 TaskEngine._on_gift 执行：音频/text 进播报队列（连续礼物会顺序播），
 * 视频交给绿幕播放器。
 */
import { computed, onMounted, ref, watch } from 'vue';
import UiIcon from './UiIcon.vue';
import NumInput from './NumInput.vue';
import BcGiftDialog from './BcGiftDialog.vue';
import { api } from '../lib/http.js';
import { flushSave, modal, saveNow, state, toast } from '../lib/store.js';
import { normalizeVideoFrame, normalizeVideoTrans } from '../lib/videoLook.js';

const LIVE_SOURCES = [
  { key: 'douyin', label: '抖音', initial: '抖', color: '#111827' },
  { key: 'shipinhao', label: '视频号', initial: '视', color: '#22c55e' },
  { key: 'bilibili', label: 'B站', initial: 'B', color: '#38bdf8' },
  { key: 'taobao', label: '淘宝', initial: '淘', color: '#f97316' },
  { key: 'meituan', label: '美团', initial: '美', color: '#facc15' },
  { key: 'kuaishou', label: '快手', initial: '快', color: '#ef4444' },
  { key: 'xiaohongshu', label: '小红书', initial: '红', color: '#ff2442' },
  { key: 'jd', label: '京东', initial: '京', color: '#e1251b' },
  { key: 'push', label: '外部推送', initial: '推', color: '#6366f1' },
  { key: 'mock', label: '演示数据', initial: '演', color: '#a855f7' },
];
const SOURCE_ALIAS = { douyin_web: 'douyin', kspdd: 'kuaishou' };
function canonSource(name) {
  const key = String(name || '').trim().toLowerCase();
  return SOURCE_ALIAS[key] || key;
}
const currentSource = computed(() => canonSource(getPath('sources.current') || 'douyin'));
/* 2026-12 用户：「点击礼物管理，直播源默认选中第一个」——进来固定落在抖音，
 * 不再跟着「当前直播源」跳（当前源只用一个绿点标一下，切源靠左栏手点）。 */
const source = ref(LIVE_SOURCES.some((p) => p.key === state.giftSource) ? state.giftSource : LIVE_SOURCES[0].key);
const search = ref('');
const uploadEl = ref(null);
/* 正在预合成的那条（ruleKey()，空串 = 没在合成）：按钮显示「合成中」并禁用 */
const prepping = ref('');
const wallCounts = ref({});

/* 分节设置弹窗（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）：
 * 表格里的「动作 / 连续动作 / 后续动作 / 编辑」都开同一张 BcGiftDialog，只是打开时落在对应分节；
 * 弹窗里改的是本地草稿，点「保存」才走 onGiftDialogSave() 落盘，取消 / × / Esc 都不写。 */
const dialogOpen = ref(false);
const dialogRule = ref(null);
const dialogRow = ref(null);
const dialogInitial = ref(null);
const dialogInitialSection = ref('basic');
const dialogTitle = ref('');
const dialogNameEditable = ref(false);
const dialogSaving = ref(false);

function getPath(path) {
  return path.split('.').reduce((obj, key) => (obj && obj[key] !== undefined ? obj[key] : undefined), state.cfg || {});
}

const rules = computed(() => {
  if (!state.cfg) return [];
  if (!Array.isArray(state.cfg.gift_rules)) state.cfg.gift_rules = [];
  return state.cfg.gift_rules;
});
const sourceLabel = computed(() => (LIVE_SOURCES.find((p) => p.key === source.value) || {}).label || source.value);

/* 礼物页顶部设置条（存 cfg.gift_options，跟其他配置一起自动落盘）：
 *   enabled      「启用礼物回复」总开关（2026-12 用户要求）——缺省按开处理，老配置没这个字段时行为不变；
 *                关掉后 TaskEngine._on_gift 直接返回，整页礼物都不播（映射原样保留）。
 *   jump_queue   礼物动作插队到关键词回复前面
 *   merge_combo  同一人连送同一礼物合并成一条 */
const giftOptions = computed(() => (state.cfg && state.cfg.gift_options) || {});
const giftReplyOn = computed(() => giftOptions.value.enabled !== false);
const jumpQueue = computed(() => giftOptions.value.jump_queue === true);
const mergeCombo = computed(() => giftOptions.value.merge_combo === true);
function setGiftOption(key, on) {
  if (!state.cfg) return;
  if (!state.cfg.gift_options || typeof state.cfg.gift_options !== 'object') state.cfg.gift_options = {};
  state.cfg.gift_options[key] = !!on;
}

/* 礼物播报间隔（原来在「回复设置 › 其它播报设置」，2026-11-29 搬到礼物管理）：
 * 存 cfg.broadcast.gift.min_interval / max_interval，和别的配置一起自动落盘。 */
function giftGap(field) {
  const v = getPath('broadcast.gift.' + field);
  return v === undefined || v === null ? '' : v;
}
function setGiftInterval(field, ev) {
  const raw = ev && ev.target ? ev.target.value : ev;
  if (raw === '' || raw === null || raw === undefined) return;
  if (!state.cfg) return;
  if (!state.cfg.broadcast || typeof state.cfg.broadcast !== 'object') state.cfg.broadcast = {};
  if (!state.cfg.broadcast.gift || typeof state.cfg.broadcast.gift !== 'object') {
    state.cfg.broadcast.gift = { min_interval: 5, max_interval: 30 };
  }
  state.cfg.broadcast.gift[field] = Math.max(0, Number(raw) || 0);
  flushSave();
}

/* ── 礼物墙（2026-12）：整张表默认填好，开关逐条打开，默认不启动 ─────────────────
 * 数据来自 GET /gift/wall?source=douyin（后端 config/gift_catalog.py 的 116 个礼物 + 钻值），
 * 和 cfg.gift_rules 里已有的映射合并成一张表；没有图标的礼物用名字首字色块顶一下。 */
const wall = ref([]);
const GIFT_COLORS = ['#f97316', '#ef4444', '#a855f7', '#38bdf8', '#22c55e', '#eab308', '#ec4899', '#6366f1'];
function giftKey(name) {
  return String(name || '').trim().toLowerCase();
}
function giftColor(name) {
  let h = 0;
  for (const ch of String(name || '')) h = ((h * 31) + (ch.codePointAt(0) || 0)) >>> 0;
  return GIFT_COLORS[h % GIFT_COLORS.length];
}
function giftInitial(name) {
  const s = String(name || '').trim();
  return s ? s.slice(0, 1) : '礼';
}
async function loadWall() {
  try {
    const r = await api('GET', '/gift/wall?source=' + encodeURIComponent(source.value));
    wall.value = Array.isArray(r.items) ? r.items : [];
  } catch (err) {
    wall.value = [];
  }
}
/* 合并「礼物墙 + 已配规则」成一张表 —— 这一步跟搜索框无关，只跟礼物墙/规则/来源有关。
 * 老写法把合并、过滤、排序全塞进一个 computed：搜索框每敲一个字都要把整表重建一遍，
 * 而且 ruleFor() 是内层 find，等于「礼物墙条数 × 规则条数」次匹配。
 * 现在规则先按名字建索引（O(n+m)），搜索只在这张已排好序的表上过滤。 */
const giftRows = computed(() => {
  const out = [];
  const seen = new Set();
  const push = (name, value, rule, icon = '') => {
    const key = giftKey(name);
    if (!key || seen.has(key)) return;
    seen.add(key);
    // 规则自己上传的图标优先；没有才用礼物墙的图标；都没有则表格按名称首字画色块
    const iconUrl = (rule && rule.icon) || icon || '';
    out.push({
      key: 'g:' + key, name, value: Number(value) || 0, rule: rule || null,
      initial: giftInitial(name), color: giftColor(name), icon: String(iconUrl),
    });
  };
  const wallIcons = new Map(wall.value.map((g) => [giftKey(g.name), g.icon || '']));
  /* 名字 → 该来源下第一条规则（同名只留第一条，与老 ruleFor 的 find 语义一致） */
  const ruleByKey = new Map();
  rules.value.forEach((rule) => {
    const src = canonSource(rule.source || '');
    if (src && src !== source.value) return;
    const key = giftKey(rule.name);
    if (!key || ruleByKey.has(key)) return;
    ruleByKey.set(key, rule);
  });
  wall.value.forEach((g) => push(g.name, g.value, ruleByKey.get(giftKey(g.name)) || null, g.icon));
  ruleByKey.forEach((rule, key) => push(rule.name, rule.value, rule, wallIcons.get(key) || ''));
  /* 2026-12 用户：「钻值的小的在前面」——按钻值升序，1 钻的礼物排最前 */
  return out.sort((a, b) => (a.value || 0) - (b.value || 0) || String(a.name).localeCompare(String(b.name)));
});
const rows = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return giftRows.value;
  return giftRows.value.filter((row) => {
    const rule = row.rule || {};
    return [row.name, rule.text, rule.reply, rule.media,
      rule.cont_text, rule.cont_media,
      rule.follow_text, rule.follow_media,
      actionSummary(row.rule), contSummary(row.rule), followSummary(row.rule),
    ].join(' ').toLowerCase().includes(q);
  });
});
const enabledCount = computed(() => rows.value.filter((row) => isOn(row)).length);

/* 分页：默认每页 20 条；切换来源 / 搜索 / 每页条数都回到第 1 页。 */
const page = ref(1);
const pageSize = ref(20);
const totalPages = computed(() => Math.max(1, Math.ceil(rows.value.length / pageSize.value)));
const pagedRows = computed(() => {
  const start = (page.value - 1) * pageSize.value;
  return rows.value.slice(start, start + pageSize.value);
});
const pageNumbers = computed(() => {
  const total = totalPages.value;
  let start = Math.max(1, page.value - 2);
  let end = Math.min(total, start + 4);
  start = Math.max(1, end - 4);
  const out = [];
  for (let n = start; n <= end; n += 1) out.push(n);
  return out;
});
function changePageSize(raw) {
  const n = Number(raw);
  pageSize.value = [10, 20, 50, 100].includes(n) ? n : 20;
  page.value = 1;
}
watch([source, search, pageSize], () => { page.value = 1; });
watch(totalPages, (n) => { if (page.value > n) page.value = n; });
function isOn(row) {
  return !!(row.rule && row.rule.enabled !== false);
}
/* 冷却时间（秒；0 = 不限制）：和关键词规则同一个口径，没有映射的行显示「—」 */
function cooldownOf(rule) {
  return rule ? Math.max(0, Number(rule.cooldown) || 0) : 0;
}
/* 配置回包会整份替换 state.cfg（后端返回的是新对象），弹窗打开期间拿到的 rule 可能已经是
 * 被换掉的旧副本：改它不会触发自动保存，用户点了「保存」却什么都没落盘。保存前按
 * (来源, 礼物名, 匹配方式) 找回当前表里的那条；真被删了才退回旧对象。 */
function ruleKey(rule) {
  if (!rule) return '';
  return [canonSource(rule.source || ''), String(rule.name || '').trim(), String(rule.match || 'exact')].join('\u0000');
}
function currentRule(rule) {
  if (!rule) return null;
  return rules.value.find((r) => r === rule || ruleKey(r) === ruleKey(rule)) || rule;
}
/* 最大连击上限（2026-12 用户要求可配，默认 20）：存 cfg.gift_rules[].max_repeat */
function maxRepeatOf(rule) {
  const n = parseInt(rule && rule.max_repeat, 10);
  return Number.isFinite(n) && n > 0 ? Math.min(50, n) : 20;
}
function ensureRule(row) {
  if (row.rule) return row.rule;
  const rule = {
    name: row.name, source: source.value, value: row.value || 0, match: 'exact', every: 1,
    cooldown: 0, max_repeat: 20,
    action_type: 'text', text: '', media: '',
    cont_type: '', cont_text: '', cont_media: '',
    follow_type: '', follow_text: '', follow_media: '',
    icon: '', enabled: false, reply: '',
  };
  rules.value.push(rule);
  row.rule = rule;
  return rule;
}
function toggleRow(row, on) {
  const rule = ensureRule(row);
  rule.enabled = !!on;
  flushSave();
}
function countOf(key) {
  const rulesCount = rules.value.filter((rule) => {
    const ruleSource = canonSource(rule.source || '');
    return !ruleSource || ruleSource === key;
  }).length;
  // 左栏显示「这个源有多少礼物」：礼物墙数量为准；只有规则没有墙的源才退回规则数
  const wallCount = Number(wallCounts.value[key] || 0);
  return wallCount ? Math.max(wallCount, rulesCount) : rulesCount;
}
async function loadWallCounts() {
  try {
    const r = await api('GET', '/gift/walls');
    wallCounts.value = (r && r.counts) || {};
  } catch (err) {
    wallCounts.value = {};
  }
}
function isCurrent(key) {
  return currentSource.value === key;
}
function actionType(rule) {
  return String(rule.action_type || 'text').toLowerCase();
}

/* 「场景」动作的引用前缀（和 task_engine / BcKeywords 同一套约定，改一处要改两处）：
 * 场景没有素材文件，media 里存 'scene:<场景id>'。 */
const SCENE_PREFIX = 'scene:';
function isSceneRef(ref) {
  return String(ref || '').toLowerCase().startsWith(SCENE_PREFIX);
}
/* 场景下拉：直接读配置里的场景表（lib/scenes.js 写的 canvas_layout.scenes），值就是 'scene:<id>' */
function sceneOptions() {
  const doc = state.cfg && state.cfg.video_sync && state.cfg.video_sync.canvas_layout;
  const scenes = (doc && Array.isArray(doc.scenes) ? doc.scenes : []).filter((s) => s && s.id);
  const options = [{ value: '', label: scenes.length ? '（还没选场景）' : '（直播间里还没有场景，先去「直播间」建一个）' }];
  scenes.forEach((s) => options.push({ value: SCENE_PREFIX + s.id, label: '场景 · ' + (s.name || s.id) }));
  return options;
}
function sceneNameOf(ref) {
  const id = String(ref || '').slice(SCENE_PREFIX.length);
  const doc = state.cfg && state.cfg.video_sync && state.cfg.video_sync.canvas_layout;
  const scenes = (doc && Array.isArray(doc.scenes) ? doc.scenes : []);
  const hit = scenes.find((s) => s && String(s.id) === id);
  return (hit && hit.name) || id || '（已删除的场景）';
}
function mediaName(rel) {
  return String(rel || '').split(/[\\/]/).pop() || '';
}
function actionLabel(rule) {
  const type = actionType(rule);
  if (type === 'audio') return '音频 · ' + (mediaName(rule.media) || '未选素材');
  if (type === 'video') return '视频 · ' + (mediaName(rule.media) || '未选素材');
  if (type === 'scene') return '场景 · ' + sceneNameOf(rule.media);
  if (type === 'ai') {
    const note = String(rule.text || '').trim();
    return 'AI 即兴 · ' + (note || '现场生成');
  }
  const text = String(rule.text || rule.reply || '').trim();
  return text ? '文本 · ' + text : '文本（未填）';
}
/* 表格里「动作」/「连续动作」两列的摘要：没配就写「未设置」，点按钮去配 */
function actionSummary(rule) {
  if (!rule) return '未设置';
  const type = actionType(rule);
  if (type === 'ai') return actionLabel(rule);
  if (type === 'text' && !String(rule.text || rule.reply || '').trim()) return '未设置';
  if (type !== 'text' && !String(rule.media || '').trim()) return '未设置';
  return actionLabel(rule);
}
function contSummary(rule) {
  if (!rule || !rule.cont_type) return '未设置';
  const type = String(rule.cont_type).toLowerCase();
  if (type === 'audio') return rule.cont_media ? '音频 · ' + mediaName(rule.cont_media) : '音频（未选素材）';
  if (type === 'video') return rule.cont_media ? '视频 · ' + mediaName(rule.cont_media) : '视频（未选素材）';
  if (type === 'scene') return rule.cont_media ? '场景 · ' + sceneNameOf(rule.cont_media) : '场景（未选场景）';
  if (type === 'ai') return String(rule.cont_text || '').trim() ? 'AI 即兴 · ' + String(rule.cont_text || '').trim() : 'AI 即兴';
  const text = String(rule.cont_text || '').trim();
  return text ? '文本 · ' + text : '文本（未填）';
}
/* 「后续动作」列的摘要（2026-12 用户）：接在动作 / 连续动作后面那一小段 */
function followSummary(rule) {
  if (!rule || !rule.follow_type) return '未设置';
  const type = String(rule.follow_type).toLowerCase();
  if (type === 'audio') return rule.follow_media ? '音频 · ' + mediaName(rule.follow_media) : '音频（未选素材）';
  if (type === 'video') return rule.follow_media ? '视频 · ' + mediaName(rule.follow_media) : '视频（未选素材）';
  if (type === 'ai') return String(rule.follow_text || '').trim() ? 'AI 即兴 · ' + String(rule.follow_text || '').trim() : 'AI 即兴';
  const text = String(rule.follow_text || '').trim();
  return text ? '文本 · ' + text : '文本（未填）';
}
function actionTitle(rule) {
  return rule ? actionSummary(rule) : '点一下设置这个礼物的动作';
}

/* 素材 rel 是音频还是视频：按后缀判断（媒体库返回的 rel 带扩展名） */
function mediaKindOfRel(rel) {
  const s = String(rel || '');
  if (/\.(mp3|wav|m4a|flac|ogg|aac|wma)$/i.test(s)) return 'audio';
  if (/\.(mp4|mov|mkv|avi|webm|flv)$/i.test(s)) return 'video';
  return '';
}
/* 「合成」按钮（2026-12 用户：「编辑按钮后，增加合成按钮，预先合成」）：
 * 把这条映射的「动作 + 后续动作」提前在后端拼好，第一次收到这个礼物就不用等转码。
 * 没配后续动作 / 类型不同 / 是文本时后端会回一句中文原因，直接 toast 出来。 */
async function preCompose(row) {
  const rule = row.rule ? currentRule(row.rule) : null;
  if (!rule || prepping.value) return;
  const key = ruleKey(rule);
  prepping.value = key;
  try {
    const r = await api('POST', '/gift/prepare', {
      source: canonSource(rule.source || source.value),
      name: rule.name,
      match: rule.match || 'exact',
    });
    toast((r && r.message) || '已预合成', 'ok');
  } catch (err) {
    toast('预合成失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    prepping.value = '';
  }
}

/* ── 分节设置弹窗（2026-12 用户：「关键词和礼物设置，界面也要像素材弹窗一样」）──
 * 表格里的「动作 / 连续动作 / 后续动作 / 编辑」都开同一张 BcGiftDialog，只是打开时落在对应分节；
 * 弹窗里改的是本地草稿，点「保存」才走 onGiftDialogSave() 落盘，取消 / × / Esc 都不写。 */
function emptyGiftDraft() {
  return {
    name: '',
    value: '0',
    match: 'exact',
    every: '1',
    cooldown: '0',
    enabled: false,
    action_type: 'text',
    action_text: '',
    action_audio: '',
    action_video: '',
    action_scene: '',
    video_frame: '',
    video_trans: 'none',
    cont_type: '',
    cont_text: '',
    cont_audio: '',
    cont_video: '',
    cont_scene: '',
    cont_video_frame: '',
    cont_video_trans: 'none',
    max_repeat: '20',
    follow_type: '',
    follow_text: '',
    follow_audio: '',
    follow_video: '',
    follow_video_frame: '',
    follow_video_trans: 'none',
    orig_action_media: '',
    orig_cont_media: '',
    orig_follow_media: '',
  };
}
function giftDraft(rule, row) {
  const d = emptyGiftDraft();
  if (row) {
    d.name = row.name || '';
    d.value = String(row.value || 0);
  }
  if (!rule) return d;
  d.name = rule.name || '';
  d.value = String(rule.value || 0);
  d.match = rule.match === 'fuzzy' ? 'fuzzy' : 'exact';
  d.every = String(rule.every || 1);
  d.cooldown = String(cooldownOf(rule));
  d.enabled = rule.enabled !== false;
  d.action_type = actionType(rule);
  d.action_text = rule.text || rule.reply || '';
  const media = String(rule.media || '');
  const mk = mediaKindOfRel(media);
  if (mk === 'audio') d.action_audio = media;
  else if (mk === 'video') d.action_video = media;
  else if (isSceneRef(media)) d.action_scene = media;
  d.orig_action_media = media;
  // 视频动作自己的显示方式 / 入场转场（空串 = 跟随全局；trans 默认 none = 直接切）
  d.video_frame = normalizeVideoFrame(rule.video_frame);
  d.video_trans = normalizeVideoTrans(rule.video_trans);
  const contType = String(rule.cont_type || '');
  d.cont_type = ['text', 'audio', 'video', 'scene', 'ai'].includes(contType) ? contType : '';
  d.cont_text = rule.cont_text || '';
  const cm = String(rule.cont_media || '');
  const cmk = mediaKindOfRel(cm);
  if (cmk === 'audio') d.cont_audio = cm;
  else if (cmk === 'video') d.cont_video = cm;
  else if (isSceneRef(cm)) d.cont_scene = cm;
  d.orig_cont_media = cm;
  d.cont_video_frame = normalizeVideoFrame(rule.cont_video_frame);
  d.cont_video_trans = normalizeVideoTrans(rule.cont_video_trans);
  d.max_repeat = String(maxRepeatOf(rule));
  const followType = String(rule.follow_type || '');
  d.follow_type = ['text', 'audio', 'video', 'ai'].includes(followType) ? followType : '';
  d.follow_text = rule.follow_text || '';
  const fm = String(rule.follow_media || '');
  const fmk = mediaKindOfRel(fm);
  if (fmk === 'audio') d.follow_audio = fm;
  else if (fmk === 'video') d.follow_video = fm;
  d.orig_follow_media = fm;
  d.follow_video_frame = normalizeVideoFrame(rule.follow_video_frame);
  d.follow_video_trans = normalizeVideoTrans(rule.follow_video_trans);
  return d;
}
function openRuleSettings(row, section, nameEditable = false) {
  const rule = row && row.rule ? currentRule(row.rule) : null;
  dialogRow.value = row || null;
  dialogRule.value = rule;
  dialogInitial.value = giftDraft(rule, row);
  dialogInitialSection.value = section || 'basic';
  dialogNameEditable.value = !!nameEditable && !rule;
  dialogTitle.value = row ? ('礼物设置 - ' + (row.name || '未命名')) : '新增礼物映射';
  dialogOpen.value = true;
}
function closeRuleDialog() {
  if (dialogSaving.value) return;
  dialogOpen.value = false;
}
async function onGiftDialogSave(payload) {
  if (dialogSaving.value) return;
  const editing = dialogRule.value;
  dialogSaving.value = true;
  try {
    const target = editing ? rules.value.find((r) => ruleKey(r) === ruleKey(editing)) : null;
    if (editing && !target) {
      toast('这条礼物映射已被删除，请关闭后重新打开', 'warn');
      return;
    }
    const name = String(payload.name || '').trim()
      || (target ? String(target.name || '').trim() : '')
      || (dialogRow.value ? String(dialogRow.value.name || '').trim() : '');
    if (!name) { toast('礼物名不能为空', 'warn'); return; }
    if (!dialogNameEditable.value && target && name !== String(target.name || '').trim()) {
      toast('礼物名不能改：要换礼物请新增一条映射', 'warn');
      return;
    }
    if (!dialogNameEditable.value && !target && dialogRow.value && name !== String(dialogRow.value.name || '').trim()) {
      toast('礼物名不能改：要换礼物请新增一条映射', 'warn');
      return;
    }
    const match = payload.match === 'fuzzy' ? 'fuzzy' : 'exact';
    const value = Math.max(0, parseInt(payload.value, 10) || 0);
    const every = Math.max(1, parseInt(payload.every, 10) || 1);
    const cooldown = Math.max(0, Number(payload.cooldown) || 0);
    const maxRepeat = Math.max(1, Math.min(50, parseInt(payload.max_repeat, 10) || 20));
    const action = ['text', 'audio', 'video', 'scene', 'ai'].includes(String(payload.action_type))
      ? String(payload.action_type) : 'text';
    const contType = ['', 'text', 'audio', 'video', 'scene', 'ai'].includes(String(payload.cont_type))
      ? String(payload.cont_type) : '';
    const followType = ['', 'text', 'audio', 'video', 'ai'].includes(String(payload.follow_type))
      ? String(payload.follow_type) : '';
    const videoFrame = normalizeVideoFrame(payload.video_frame);
    const videoTrans = normalizeVideoTrans(payload.video_trans);
    const contVideoFrame = normalizeVideoFrame(payload.cont_video_frame);
    const contVideoTrans = normalizeVideoTrans(payload.cont_video_trans);
    const followVideoFrame = normalizeVideoFrame(payload.follow_video_frame);
    const followVideoTrans = normalizeVideoTrans(payload.follow_video_trans);
    const sourceKey = canonSource(target ? (target.source || source.value) : source.value);
    const duplicate = rules.value.find((r) => r !== target
      && canonSource(r.source || '') === sourceKey
      && String(r.name || '').trim() === name
      && String(r.match || 'exact') === match);
    if (duplicate) { toast('这个来源已经有同名礼物映射了，直接编辑那一条', 'warn'); return; }
    if (target) {
      target.name = name;
      target.source = sourceKey;
      target.value = value;
      target.match = match;
      target.every = every;
      target.cooldown = cooldown;
      target.enabled = !!payload.enabled;
      target.action_type = action;
      target.text = String(payload.action_text || '');
      target.media = String(payload.action_media || '');
      target.video_frame = videoFrame;
      target.video_trans = videoTrans;
      target.cont_type = contType;
      target.cont_text = String(payload.cont_text || '');
      target.cont_media = String(payload.cont_media || '');
      target.cont_video_frame = contVideoFrame;
      target.cont_video_trans = contVideoTrans;
      target.max_repeat = maxRepeat;
      target.follow_type = followType;
      target.follow_text = String(payload.follow_text || '');
      target.follow_media = String(payload.follow_media || '');
      target.follow_video_frame = followVideoFrame;
      target.follow_video_trans = followVideoTrans;
    } else {
      rules.value.push({
        name,
        source: sourceKey,
        value,
        match,
        every,
        cooldown,
        icon: '',
        max_repeat: maxRepeat,
        action_type: action,
        text: String(payload.action_text || ''),
        media: String(payload.action_media || ''),
        video_frame: videoFrame,
        video_trans: videoTrans,
        cont_type: contType,
        cont_text: String(payload.cont_text || ''),
        cont_media: String(payload.cont_media || ''),
        cont_video_frame: contVideoFrame,
        cont_video_trans: contVideoTrans,
        follow_type: followType,
        follow_text: String(payload.follow_text || ''),
        follow_media: String(payload.follow_media || ''),
        follow_video_frame: followVideoFrame,
        follow_video_trans: followVideoTrans,
        enabled: !!payload.enabled,
        reply: '',
      });
    }
    await saveNow();
    toast(editing ? '礼物设置已保存' : '已新增礼物映射', 'ok');
    dialogOpen.value = false;
  } catch (err) {
    toast('保存失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    dialogSaving.value = false;
  }
}
/* ── 素材库（顶部「上传素材」按钮；弹窗里的上传由 BcGiftDialog 自己处理并刷新下拉）── */
function pickUpload() {
  if (uploadEl.value) uploadEl.value.click();
}
async function onUpload(ev) {
  const input = ev && ev.target;
  const file = input && input.files && input.files[0];
  if (input) input.value = '';
  if (!file) return;
  try {
    const res = await fetch('/api/media/upload?name=' + encodeURIComponent(file.name), {
      method: 'POST', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file,
    });
    let data = null;
    try { data = await res.json(); } catch (err) { data = null; }
    if (!res.ok) throw new Error((data && (data.detail || data.error)) || ('HTTP ' + res.status));
    toast('素材已上传：' + file.name, 'ok');
  } catch (err) {
    toast('上传素材失败：' + (err && err.message ? err.message : err), 'err');
  }
}

/* 删掉一条礼物映射（2026-12 用户：「增加删除」）。
 * 删的是 cfg.gift_rules 里的这一条：删完这个礼物回到「未设置」，走未匹配动作；
 * 礼物墙里本来就有这个礼物时，表格里那一行还在（只是没映射了），自己加的礼物则整行消失。
 * 二次确认用的是全局 modal；删完必须 flushSave()，否则只改了内存里的配置。 */
async function removeRule(rule) {
  if (!rule) return;
  const target = currentRule(rule);
  const name = String(rule.name || '').trim() || '未命名';
  const ok = await modal({
    title: '删除礼物映射',
    text: '确定删除「' + name + '」吗？删除后这个礼物会走「未匹配礼物」动作。\n'
      + '如果只是暂时不想播，把这一行的「是否启用」关掉就行。',
    okText: '删除',
  });
  if (!ok) return;
  const i = rules.value.indexOf(target);
  if (i < 0) return;
  rules.value.splice(i, 1);
  toast('已删除「' + name + '」的礼物映射', 'ok');
  flushSave();
}

/* ── 通用关注 / 点赞 / 礼物话术 ── */

/* 不跟随 cfg.sources.current 自动切源（2026-12 用户要求默认选中第一个）；
 * 只在手动切源时刷新礼物墙。 */
watch(source, () => {
  state.giftSource = source.value;
  loadWall();
});

onMounted(() => {
  state.giftSource = source.value;
  loadWall();
  loadWallCounts();
});
</script>

<style scoped>
/* 必须带上 .page.active：全局 styles.css 里的 `.page.active { display:flex }`
 * 和这里同为 0,2,0 且打包顺序在组件 CSS 之后，会把这页压成竖排（直播源在上、礼物映射挤在左栏）。
 * 提高一级选择器，保证礼物页始终是「左源列表 + 右映射」的网格。 */
.gift-page.page.active {
  display: grid;
  grid-template-columns: 200px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.gift-sources {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px;
}
.gift-source {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--text);
  border-radius: 8px;
  padding: 7px 8px;
  cursor: pointer;
  text-align: left;
}
.gift-source:hover { background: var(--surface-2); }
.gift-source.active { background: var(--accent-weak, rgba(99, 102, 241, .12)); color: var(--accent); font-weight: 600; }
.gift-source-logo {
  width: 24px; height: 24px; border-radius: 50%; color: #fff;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 12px; flex: none;
}
.gift-source-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.gift-source-dot { width: 6px; height: 6px; border-radius: 50%; background: #22c55e; flex: none; }
.gift-source-count { font-size: 11px; color: var(--muted); }
.gift-main { min-width: 0; }
.gift-head { display: flex; align-items: center; gap: 8px; }
.gift-title { font-weight: 700; color: var(--text); font-size: 14px; }
.gift-toolbar { display: flex; align-items: center; gap: 10px; margin: 10px 0; }
/* 礼物设置条（2026-12 用户：「设置放到顶部，并还有一个开关是否启用礼物回复」）：
 * 原来挤在左侧「直播源」上面的三块（礼物插队 / 合并连击 / 播报间隔）搬到页头下面横排，
 * 前面新增「启用礼物回复」总开关；主开关关掉时其余几项压暗，一眼看出整页不播。 */
.gift-options-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin-top: 10px;
  padding: 8px 12px;
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 10px;
}
.gift-options-bar .go-item { display: inline-flex; align-items: center; gap: 8px; }
.gift-options-bar .go-label { font-size: 12px; font-weight: 600; color: var(--text); white-space: nowrap; }
.gift-options-bar .switch { flex: none; }
.gift-options-bar .go-sep { width: 1px; height: 18px; background: var(--border); }
.gift-options-bar.master-off .go-item:not(:first-child) { opacity: .5; }
.gift-interval-num { width: 56px; flex: none; text-align: center; height: 32px; }
.gift-options-bar .go-interval .hint { font-size: 11.5px; }
.gift-search { width: 260px; max-width: 48vw; }
.gift-table { max-height: 460px; overflow: auto; }
.gift-pager {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border);
}
.gift-page-size { display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); }
.gift-page-size select { height: 26px; padding: 0 6px; }
.gift-page-num { min-width: 30px; }
.gift-page-num.primary {
  color: #fff;
  background: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
  box-shadow: 0 8px 18px -10px rgba(254, 44, 85, .95);
}
.gift-name { display: flex; align-items: center; gap: 8px; min-width: 0; }
.gift-avatar { width: 28px; height: 28px; border-radius: 8px; background: var(--surface-2); display: inline-flex; align-items: center; justify-content: center; flex: none; }
.gift-icon { object-fit: contain; background: var(--surface-3); padding: 2px; border: 1px solid var(--border); border-radius: 6px; }
.gift-name-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
