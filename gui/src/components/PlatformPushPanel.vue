<template>
          <div class="panel-section push-box">
            <!-- 接入卡片：整个地址、请求方法、两条硬约束和两颗动作按钮收在一张带强调边线的卡里 -->
            <div class="push-card">
              <div class="push-card-hd">
                <span class="pct">外部推送接入</span>
                <span class="hint push-card-sub">外部抓取程序把弹幕 POST 到这个地址，界面里直接就能看到、能播报</span>
                <span class="grow"></span>
                <button class="btn small" :disabled="!pushUrl" title="复制接收地址" @click="copyPushUrl">复制地址</button>
                <button
                  class="btn small primary"
                  :disabled="pushBusy"
                  title="往这个地址真发一条弹幕：一次验证地址、端口和播报链路"
                  @click="sendPushTest"
                >{{ pushBusy ? '发送中…' : '发一条测试弹幕' }}</button>
              </div>
              <div class="push-url-row">
                <span class="push-method">POST</span>
                <!-- 只读地址：点一下全选（浏览器默认点输入框不选中，主播手动拖选很容易拖丢字符） -->
                <input
                  class="mono grow"
                  readonly
                  spellcheck="false"
                  title="接收地址（只读）：点一下全选，或点右上角「复制地址」"
                  :value="pushUrl"
                  @focus="$event.target.select()"
                  @click="$event.target.select()"
                />
              </div>
              <div class="push-meta">
                <span class="push-tag mono">Content-Type: application/json</span>
                <span class="push-tag">一次最多 {{ pushMaxItems }} 条</span>
                <span class="push-tag">单条事件或 events 批量</span>
              </div>
              <div v-if="pushLanHint" class="hint push-lan">{{ pushLanHint }}</div>
              <div v-if="pushMsg" class="hint push-msg" :class="{ 'err-line': !pushOk }">{{ pushMsg }}</div>
            </div>
            <div class="sec-title">
              请求参数
              <span class="grow"></span>
              <span class="hint">共 {{ pushFields.length }} 个字段 · 单条事件与 events 批量二选一</span>
            </div>
            <div class="push-table-wrap">
              <table class="push-table">
                <thead>
                  <tr><th>字段</th><th>类型</th><th>必填</th><th>说明</th></tr>
                </thead>
                <tbody>
                  <tr v-for="f in pushFields" :key="f.name">
                    <td class="mono push-name">{{ f.name }}</td>
                    <td><span class="push-type" :class="'t-' + f.type">{{ f.type }}</span></td>
                    <!-- 必填列：多数是「否」，落成一道淡横线别抢视线；聊天/礼物必填的才给一个淡黄胶囊 -->
                    <td>
                      <span v-if="f.required === '否'" class="push-req none">—</span>
                      <span v-else class="push-req">{{ f.required }}</span>
                    </td>
                    <td class="push-desc">{{ f.desc }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="push-cols">
              <div class="push-pane">
                <div class="push-pane-hd">
                  <span>请求示例</span>
                  <span class="push-pane-tag">POST {{ pushPath }}</span>
                  <span class="grow"></span>
                  <button class="btn small" :disabled="!pushSampleText" title="复制这段 JSON" @click="copyPushSample">复制</button>
                  <button v-if="pushCurl" class="btn small" title="复制成一条 curl 命令，粘到命令行就能测" @click="copyPushCurl">curl</button>
                </div>
                <pre class="push-code">{{ pushSampleText }}</pre>
              </div>
              <div class="push-pane">
                <div class="push-pane-hd">
                  <span>返回示例</span>
                  <span class="push-pane-tag">200 · application/json</span>
                  <span class="grow"></span>
                  <button class="btn small" :disabled="!pushResponseText" title="复制返回示例" @click="copyPushResponse">复制</button>
                </div>
                <pre class="push-code">{{ pushResponseText }}</pre>
                <!-- 返回体只有两个键，主播经常不知道 accepted 是什么；右卡空着的下半截正好放这条说明 -->
                <div class="hint push-pane-note">
                  accepted = 这次真正收下的条数（和实时消息流里新增的行数一致）；ok=false 时按下面的「常见报错」查
                </div>
              </div>
            </div>
            <div class="push-errors-box">
              <div class="sec-title">
                常见报错
                <span class="grow"></span>
                <span class="hint">推不动时先看这里，返回体里也有同样的原话</span>
              </div>
              <ul class="push-errors">
                <li v-for="e in pushErrors" :key="e">{{ e }}</li>
              </ul>
            </div>
          </div>
</template>

<script setup>
/* 外部推送面板（从 PlatformView.vue 拆出；2026-12）：地址 / 参数表 / 示例 / 常见报错全部来自
 * 后端 GET /sources/push，界面不抄一份字段定义。父组件用 v-if="platform === 'push'" 挂载。 */
import { computed, onMounted, ref } from 'vue';
import { api } from '../lib/http.js';
import { toast } from '../lib/store.js';

/* ── 外部推送（platform === 'push'）──
 * 地址、参数表、返回示例全部由后端 GET /sources/push 给：真正校验字段的是 views._push_event()，
 * 参数表要是抄一份在前端，早晚出现「界面说能传、接口其实拒」的错位。 */
const pushDocs = ref(null);
const pushBusy = ref(false);
const pushMsg = ref('');
const pushOk = ref(false);
const pushUrl = computed(() => (pushDocs.value && pushDocs.value.url) || '');
const pushPath = computed(() => (pushDocs.value && pushDocs.value.path) || '/api/live/push');
const pushMaxItems = computed(() => (pushDocs.value && pushDocs.value.maxItems) || 200);
const pushLanHint = computed(() => (pushDocs.value && pushDocs.value.lanHint) || '');
const pushFields = computed(() => (pushDocs.value && pushDocs.value.fields) || []);
const pushErrors = computed(() => (pushDocs.value && pushDocs.value.errors) || []);
const pushSampleText = computed(() => JSON.stringify((pushDocs.value && pushDocs.value.sample) || {}, null, 2));
const pushResponseText = computed(() => JSON.stringify((pushDocs.value && pushDocs.value.response) || {}, null, 2));
/* 后端顺手拼好的 curl：粘到命令行就能测，省得主播自己拼 URL / header / JSON 转义 */
const pushCurl = computed(() => (pushDocs.value && pushDocs.value.curl) || '');

async function refreshPush() {
  try {
    pushDocs.value = await api('GET', '/sources/push');
  } catch (err) {
    pushDocs.value = null;
    pushOk.value = false;
    pushMsg.value = '读取接收地址失败：' + ((err && err.message) || err);
  }
}
/* 复制到剪贴板：地址、请求示例、返回示例、curl 四条都走这一个函数。
 * 失败不折腾——地址框是只读的，点进去就全选，示例也能手动拖选。 */
async function copyText(text, okText) {
  const val = String(text || '');
  if (!val) return;
  try {
    if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('no clipboard');
    await navigator.clipboard.writeText(val);
    toast(okText || '已复制', 'ok');
  } catch (err) {
    toast('复制失败了，请手动选中后复制', 'warn');
  }
}
function copyPushUrl() {
  return copyText(pushUrl.value, '已复制接收地址');
}
function copyPushSample() {
  return copyText(pushSampleText.value, '已复制请求示例');
}
function copyPushResponse() {
  return copyText(pushResponseText.value, '已复制返回示例');
}
function copyPushCurl() {
  return copyText(pushCurl.value, '已复制 curl 命令');
}
/* 「发一条测试弹幕」：直接用单条事件形态打同一个接口，验证的是这台机器上
 * 地址、端口、播报链路是不是通的，不用等抓取程序写好。 */
async function sendPushTest() {
  if (pushBusy.value) return;
  pushBusy.value = true;
  try {
    const res = await api('POST', '/live/push', {
      kind: 'chat',
      user: '测试观众',
      content: '外部推送测试弹幕',
      source: 'push',
    });
    const accepted = res && res.accepted != null ? res.accepted : 1;
    pushOk.value = true;
    pushMsg.value = '推送成功，接口返回 accepted=' + accepted + '（下面实时消息流里能看到这条）';
    toast('测试弹幕已送达', 'ok');
  } catch (err) {
    pushOk.value = false;
    pushMsg.value = '推送失败：' + ((err && err.message) || err);
  } finally {
    pushBusy.value = false;
  }
}

onMounted(() => { refreshPush(); });
</script>

<style scoped src="./PlatformPushPanel.css"></style>
