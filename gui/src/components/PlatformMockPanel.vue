<template>
          <div class="panel-section mock-box" style="margin-top: 12px">
            <div class="sec-title">启动行为</div>
            <!-- 2026-12 用户：「启动时自动连接」整个开关去掉；这里只剩演示数据的自动生成 / 手动发模拟事件 -->
            <div class="startup-grid">
              <div class="startup-cell">
                <label class="check" title="演示数据自动生成模拟事件（弹幕 / 礼物 / 点赞…）">
                  <input v-model="mockAutoEmit" type="checkbox" />
                  自动生成模拟事件
                </label>
                <div class="row" style="margin-top: 8px">
                  <select v-model="mockKind" style="width: 96px">
                    <option value="chat">弹幕</option>
                    <option value="gift">礼物</option>
                    <option value="like">点赞</option>
                    <option value="member">进场</option>
                    <option value="social">关注</option>
                    <option value="fansclub">粉丝团</option>
                  </select>
                  <input v-model="mockUser" placeholder="观众名（空=随机）" title="留空就随机生成一个观众名" style="width: 130px" />
                  <input v-model="mockText" class="grow" :placeholder="mockTextPlaceholder" />
                  <!-- 2026-12 用户（截图指着礼物名输入框）：礼物名后面直接给一个数量框，
                       不用再靠下面写死的「小心心 ×10」才知道能填数量 -->
                  <input
                    v-if="mockKind === 'gift'"
                    v-model="mockGiftCount"
                    class="mock-count"
                    type="number"
                    min="1"
                    max="9999"
                    step="1"
                    placeholder="数量"
                    title="礼物数量：默认 1，填 10 就是一次送 10 个（连击）"
                    @change="normalizeMockCount"
                  />
                  <button class="btn small primary" @click="sendMockEvent">发送模拟事件</button>
                </div>
                <!-- 2026-12 用户：演示数据里加「快捷连发」，一点就能造出连击 / 大礼物 / 进场+点赞 -->
                <div class="row mock-burst" style="margin-top: 8px; flex-wrap: wrap; gap: 6px">
                  <span class="hint" style="flex: none">快捷连发</span>
                  <button class="btn small" :disabled="mockBurstBusy" @click="mockBurst('chat', { count: 10, text: '888' })">连发 10 条 888</button>
                  <button class="btn small" :disabled="mockBurstBusy" @click="mockBurst('gift', { name: '小心心', count: 10 })">小心心 ×10</button>
                  <button class="btn small" :disabled="mockBurstBusy" @click="mockBurst('gift', { name: '跑车', count: 1 })">送一辆跑车</button>
                  <button class="btn small" :disabled="mockBurstBusy" @click="mockBurst('gift', { name: '嘉年华', count: 1 })">送嘉年华</button>
                  <button class="btn small" :disabled="mockBurstBusy" @click="mockBurst('member')">进场 + 点赞</button>
                  <!-- 2026-12-16 用户：「生成间隔」输入框挪到「进场 + 点赞」按钮后面；
                       演示消息流的快慢就在这里调，改完立即生效（正在跑的演示源下一轮就换间隔） -->
                  <span class="mock-interval">
                    <span class="hint" style="flex: none">生成间隔</span>
                    <input
                      :value="mockInterval"
                      class="mock-interval-input"
                      type="number"
                      min="0.3"
                      max="60"
                      step="0.1"
                      title="演示数据每隔多少秒造一条实时消息（弹幕 / 礼物 / 点赞 / 进场…），范围 0.3~60 秒，改完立即生效"
                      @change="onMockIntervalChange"
                    />
                    <span class="hint" style="flex: none">秒</span>
                    <span class="hint">0.3~60 秒，改完立即生效</span>
                  </span>
                </div>
              </div>
            </div>
          </div>
</template>

<script setup>
/* 演示数据面板（从 PlatformView.vue 拆出；2026-12）：自动生成开关 / 生成间隔 / 手动发模拟事件 / 快捷连发。
 * 配置写 state.cfg.sources.mock（深监听自动落盘），间隔与 auto 另打 /sources/mock/* 即时生效。 */
import { computed, ref } from 'vue';
import { api } from '../lib/http.js';
import { state, toast } from '../lib/store.js';
import { getPath, setPath } from '../lib/util.js';

/* 演示数据：是否自动造事件 + 手动发送一条模拟事件 */
const mockAutoEmit = computed({
  get: () => getPath(state.cfg, 'sources.mock.auto_emit') !== false,
  set: (v) => {
    if (!state.cfg.sources.mock) state.cfg.sources.mock = {};
    state.cfg.sources.mock.auto_emit = !!v;
    api('POST', '/sources/mock/auto', { enabled: !!v }).catch(() => {});
  },
});
/* 演示数据：自动生成模拟事件的时间间隔（秒，sources.mock.interval；2026-12 用户要求）。
 * 和 auto_emit 一样——深监听 state.cfg 会防抖落盘（PUT /api/config），这里再打一发
 * /sources/mock/interval 让正在跑的演示源下一轮就按新间隔睡，不用重连。
 * 0.3~60 秒是后端 clamp_mock_interval 的护栏，前端先按同一个口径纠正输入框里的脏值。 */
const MOCK_INTERVAL_DEFAULT = 2.5;
const MOCK_INTERVAL_MIN = 0.3;
const MOCK_INTERVAL_MAX = 60;
function mockIntervalSeconds(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return MOCK_INTERVAL_DEFAULT;
  return Math.min(MOCK_INTERVAL_MAX, Math.max(MOCK_INTERVAL_MIN, Math.round(n * 10) / 10));
}
const mockInterval = computed({
  get: () => mockIntervalSeconds(getPath(state.cfg, 'sources.mock.interval')),
  set: (v) => {
    const seconds = mockIntervalSeconds(v);
    if (!state.cfg.sources.mock) state.cfg.sources.mock = {};
    state.cfg.sources.mock.interval = seconds;
    api('POST', '/sources/mock/interval', { seconds }).catch(() => {});
  },
});
/* 输入框是 :value + @change（不是 v-model）：填 999 / 0 / 空时要把框里的脏值当场纠正成
 * 真正会生效的秒数，只靠 computed 的话「值没变」不会回写 DOM。 */
function onMockIntervalChange(e) {
  const seconds = mockIntervalSeconds(e && e.target ? e.target.value : mockInterval.value);
  if (e && e.target) e.target.value = seconds;
  mockInterval.value = seconds;
}
const mockKind = ref('chat');
/* 观众名默认不填（用户 2026-12 要求）：空着就随机生成一个真观众味的名字，
   池子和后端演示源同一批，别再一律叫「测试观众」。 */
const mockUser = ref('');
const MOCK_USERS = ['小可爱', '阿May', '追风少年', '李三斤', '爱染发的丫丫', '橘子汽水', '老王同学', '莉莉安'];
let mockUserSeq = 0;
/* 填了就用填的；空着就随机抽一个（连发时每条各抽一个，看着像多人在刷） */
function mockUserName() {
  const typed = String(mockUser.value || '').trim();
  if (typed) return typed;
  mockUserSeq += 1;
  const start = Math.floor(Math.random() * MOCK_USERS.length);
  return MOCK_USERS[(start + mockUserSeq) % MOCK_USERS.length];
}
const mockText = ref('');
/* 礼物数量：礼物名后面那个输入框（2026-12 用户要求）。
   只有「礼物」这一类才显示；空 / 0 / 负数 / 小数都按 1 发，别让主播填半天发不出去。 */
const mockGiftCount = ref(1);
function mockGiftCountValue() {
  const n = Math.floor(Number(mockGiftCount.value));
  if (!Number.isFinite(n) || n < 1) return 1;
  return Math.min(n, 9999);
}
/* 失焦时把框里的值纠正成真正会发出去的数字：填了 0 / 空 / 10000 也能一眼看到会发几个 */
function normalizeMockCount() {
  mockGiftCount.value = mockGiftCountValue();
}
const mockTextPlaceholder = computed(() => {
  if (mockKind.value === 'gift') return '礼物名（可空，默认小心心）';
  if (mockKind.value === 'chat') return '弹幕内容';
  return '内容（可空）';
});

async function sendMockEvent() {
  const kind = mockKind.value;
  const user = mockUserName();
  const text = String(mockText.value || '').trim();
  if (kind === 'chat' && !text) {
    toast('弹幕内容不能为空', 'warn');
    return;
  }
  const body = { kind, user, source: 'mock', content: kind === 'chat' ? text : '' };
  const giftCount = mockGiftCountValue();
  if (kind === 'gift') {
    body.gift_name = text || '小心心';
    body.gift_count = giftCount;
  }
  try {
    await api('POST', '/live/push', body);
    toast(kind === 'gift' && giftCount > 1 ? '已发送模拟礼物 ×' + giftCount : '已发送模拟事件', 'ok');
    mockText.value = '';
  } catch (err) {
    toast('发送失败：' + err.message, 'err');
  }
}

/* 演示数据的「快捷连发」：chat 用 events 批量推，gift 走 gift_count，进场+点赞推两条 */
const mockBurstBusy = ref(false);
async function mockBurst(kind, opts = {}) {
  if (mockBurstBusy.value) return;
  const user = mockUserName();
  mockBurstBusy.value = true;
  try {
    if (kind === 'chat') {
      const count = Math.max(1, Number(opts.count) || 10);
      const text = String(opts.text || '888');
      /* 每条各抽一个观众名：10 连发看起来像 10 个人在刷，而不是同一个人刷屏 */
      const events = Array.from({ length: count }, () => ({ kind: 'chat', user: mockUserName(), source: 'mock', content: text }));
      await api('POST', '/live/push', { events });
      toast('已连发 ' + count + ' 条「' + text + '」', 'ok');
    } else if (kind === 'gift') {
      const name = String(opts.name || '小心心');
      const count = Math.max(1, Number(opts.count) || 1);
      await api('POST', '/live/push', {
        kind: 'gift', user, source: 'mock', content: '', gift_name: name, gift_count: count,
      });
      toast('已送「' + name + '」×' + count, 'ok');
    } else if (kind === 'member') {
      await api('POST', '/live/push', { kind: 'member', user, source: 'mock', content: '' });
      await new Promise((resolve) => setTimeout(resolve, 150));
      await api('POST', '/live/push', { kind: 'like', user, source: 'mock', content: '', raw: { count: 10, total: 10 } });
      toast('已发送：进场 + 点赞 ×10', 'ok');
    }
  } catch (err) {
    toast('快捷连发失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    mockBurstBusy.value = false;
  }
}
</script>

<style scoped>
/* 「启动行为」：启动时自动连接开关已去掉，只剩演示数据的自动生成 / 手动发模拟事件（单列铺满）。 */
.startup-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}
.startup-grid > .startup-cell { min-width: 0; }
/* 演示数据「生成间隔」：一行是 [生成间隔][输入框] 秒，后面那句说明单独占下一行，
 * 窄窗口里也不会把输入框挤没（用户：开始监听处要能控制演示消息流的快慢）。 */
.mock-interval { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.mock-interval .mock-interval-input { width: 78px; flex: none; }
/* 礼物名后面的「数量」框：宽度沿用全局 input[type=number]（78px），只是别被压扁、别跟礼物名抢宽度 */
.mock-count { flex: none; }
</style>
