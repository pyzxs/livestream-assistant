<script setup>
/* 手机摄像头（2026-12 用户：「添加素材 → 手机摄像头」）。
 *
 * 手机浏览器只在**安全上下文**里给摄像头（https 或 localhost），而主服务只绑 127.0.0.1、
 * 也不该开给局域网。所以这里给手机一个**独立**的 https 小服务地址 + 二维码：
 *   手机扫码 → /phone?t=<令牌> → 自己取摄像头 → JPEG 帧推到那个小服务
 *   → 主服务的 /api/phone/stream（MJPEG）→ 画布预览和绿幕窗口各挂一个 <img>
 * 这个弹窗只负责：把二维码给出去、显示连没连上、断了能重来。
 * 画面参数（免电 / 高清 / 超清）在手机上选——那是手机那头才知道的实时能力。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { toast } from '../lib/store.js';
import { raiseLayer } from '../lib/layerMenu.js';
import { PHONE_STREAM_PATH } from '../lib/canvas.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  /* create = 从「添加素材 → 手机摄像头」进来；edit = 素材 ⋯ › 设置 */
  mode: { type: String, default: 'create' },
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close', 'apply']);

const isEdit = computed(() => props.mode === 'edit');
const title = computed(() => (isEdit.value ? '手机摄像头设置' : '手机摄像头') + ' - ' + (props.sceneName || '场景一'));

const info = ref({});
const live = ref({});
const loading = ref(false);
const error = ref('');
const opacity = ref(1);
const copied = ref(false);
const stopConfirm = ref(false);
let stopTimer = 0;
/* 预览图的时间戳：弹窗每开一次换一个，别让浏览器拿缓存里那张旧画面 */
const stamp = ref(0);

const qr = computed(() => String(info.value.qr || ''));
const url = computed(() => String(info.value.url || ''));
const running = computed(() => !!(info.value.running || live.value.running));
const connected = computed(() => !!live.value.connected);
const statusText = computed(() => {
  if (error.value) return error.value;
  if (!running.value) return '手机连接服务没在运行';
  if (!connected.value) return '等待手机扫码…';
  const w = Number(live.value.width) || 0;
  const h = Number(live.value.height) || 0;
  const fps = Number(live.value.fps) || 0;
  return '已连接' + (w && h ? ' · ' + w + '×' + h : '') + (fps ? ' · ' + fps + ' FPS' : '');
});
const streamSrc = computed(() => PHONE_STREAM_PATH + '?v=' + stamp.value);
const errorText = computed(() => String(info.value.error || ''));

function errText(err) {
  return err && err.message ? err.message : String(err);
}

async function loadInfo() {
  loading.value = true;
  error.value = '';
  try {
    /* start=1：打开弹窗就把那个 https 小服务拉起来（幂等，已经起着就只回状态） */
    info.value = await api('GET', '/phone/info?start=1');
    live.value = info.value || {};
  } catch (err) {
    error.value = '读取连接信息失败：' + errText(err);
  } finally {
    loading.value = false;
  }
}

async function pollState() {
  try {
    const st = await api('GET', '/phone/state');
    live.value = st || {};
    if (!info.value.running && st && st.running) info.value = { ...info.value, running: true };
  } catch (err) {
    /* 轮询失败不打扰：下一拍还会再来一次（真起不来上面那行会写原因） */
  }
}

let pollTimer = 0;
function startPoll() {
  stopPoll();
  pollTimer = window.setInterval(pollState, 1500);
}
function stopPoll() {
  if (pollTimer) {
    window.clearInterval(pollTimer);
    pollTimer = 0;
  }
}

async function copyUrl() {
  const text = url.value;
  if (!text) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const el = document.createElement('textarea');
      el.value = text;
      el.style.position = 'fixed';
      el.style.opacity = '0';
      document.body.appendChild(el);
      el.select();
      document.execCommand('copy');
      document.body.removeChild(el);
    }
    copied.value = true;
    window.setTimeout(() => { copied.value = false; }, 1600);
  } catch (err) {
    toast('复制失败：' + errText(err), 'warn');
  }
}

/* 关闭连接服务 = 手机那头立刻断，所以点两下才真关（第一次只是换个文案提醒） */
async function stopServer() {
  if (!stopConfirm.value) {
    stopConfirm.value = true;
    stopTimer = window.setTimeout(() => { stopConfirm.value = false; }, 4000);
    return;
  }
  stopConfirm.value = false;
  if (stopTimer) window.clearTimeout(stopTimer);
  try {
    live.value = await api('POST', '/phone/stop');
    info.value = { ...info.value, running: false, error: '' };
    toast('手机连接服务已停止；再扫码会提示「二维码已失效」', 'ok');
  } catch (err) {
    toast('停止失败：' + errText(err), 'err');
  }
}

async function restartServer() {
  loading.value = true;
  error.value = '';
  try {
    info.value = await api('POST', '/phone/start');
    live.value = info.value || {};
    if (info.value.error) error.value = String(info.value.error);
  } catch (err) {
    error.value = '启动失败：' + errText(err);
  } finally {
    loading.value = false;
  }
}

function onRaise(dir) {
  if (!props.layer) return;
  raiseLayer(props.layer.id, dir);
}

function close() {
  stopPoll();
  emit('close');
}

function confirm() {
  const settings = { opacity: Math.min(1, Math.max(0.1, Number(opacity.value) || 1)) };
  emit('apply', settings);
  close();
}

watch(
  () => props.open,
  (open) => {
    if (!open) {
      stopPoll();
      return;
    }
    stamp.value = Date.now();
    error.value = '';
    copied.value = false;
    stopConfirm.value = false;
    opacity.value = props.layer ? Number(props.layer.opacity) || 1 : 1;
    loadInfo();
    startPoll();
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  stopPoll();
  if (stopTimer) window.clearTimeout(stopTimer);
});

function onKey(ev) {
  if (!props.open) return;
  if (ev && ev.key === 'Escape') close();
}
window.addEventListener('keydown', onKey);
onBeforeUnmount(() => window.removeEventListener('keydown', onKey));
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-cam-dlg ph-dlg" role="dialog" :aria-label="title">
      <div class="mt-dlg-head">
        <div class="t">{{ title }}</div>
        <span class="grow"></span>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="close">×</button>
      </div>

      <div class="mt-dlg-body cam-body">
        <section class="cam-main ph-main">
          <header class="cam-sec-head">
            <span class="t">扫码连接</span>
            <span class="ph-dot" :class="{ on: connected, run: running && !connected, err: !!errorText }"></span>
            <span class="ph-status" :class="{ on: connected, err: !!errorText }">{{ statusText }}</span>
            <span class="grow"></span>
            <button v-if="!running" class="cam-link" type="button" :disabled="loading" @click="restartServer">
              {{ loading ? '启动中…' : '重新启用' }}
            </button>
          </header>

          <div class="ph-cols">
            <!-- 左：二维码 + 地址 -->
            <div class="ph-left">
              <div class="ph-qr" :class="{ dis: !url || !running }">
                <div v-if="qr" class="ph-qr-svg" v-html="qr"></div>
                <div v-else class="ph-qr-empty">{{ running ? '二维码生成失败' : '连接服务没在运行' }}</div>
              </div>
              <div class="ph-url" :title="url">
                <input :value="url" type="text" readonly spellcheck="false" @focus="$event.target.select()" />
                <button class="mini" type="button" :disabled="!url" @click="copyUrl">{{ copied ? '已复制' : '复制' }}</button>
              </div>
              <p class="ph-tip">
                手机和电脑要在<strong>同一个 WiFi</strong>（访客网络会隔离设备，连不上）。
                第一次打开会提示「不安全」——点<b>高级 → 继续前往</b>，这是本机自己签的证书。
              </p>
            </div>

            <!-- 右：实时预览 + 说明 -->
            <div class="ph-right">
              <div class="ph-preview">
                <img :src="streamSrc" alt="手机画面预览" />
                <div v-if="!connected" class="ph-preview-wait">
                  {{ running ? '等待手机画面…' : '连接服务没在运行' }}
                </div>
              </div>
              <ol class="ph-steps">
                <li>手机扫左边的二维码，点页面上的「开始共享」并允许使用摄像头。</li>
                <li>画质在手机上选：省电 540p / 高清 720p / 超清 1080p（越高越清楚，也越费电）。</li>
                <li>保持手机页面在前台、别锁屏——浏览器一切后台就会掐掉摄像头。</li>
                <li>手机端断开 / 换 WiFi 后，这里会显示「等待手机扫码」，重新扫一次即可。</li>
              </ol>
              <p v-if="errorText" class="ph-error">{{ errorText }}</p>

              <template v-if="isEdit">
                <div class="ly-sec">图层</div>
                <div class="insp-row">
                  <span class="k">不透明度</span>
                  <input v-model.number="opacity" type="range" min="0.1" max="1" step="0.05" />
                  <span class="val">{{ Math.round((Number(opacity) || 1) * 100) }}%</span>
                </div>
                <div class="insp-row">
                  <span class="k">层级</span>
                  <div class="insp-btns">
                    <button type="button" class="mini" @click="onRaise(1)">上移</button>
                    <button type="button" class="mini" @click="onRaise(-1)">下移</button>
                    <button type="button" class="mini" @click="onRaise('top')">置顶</button>
                    <button type="button" class="mini" @click="onRaise('bottom')">置底</button>
                  </div>
                </div>
                <p class="insp-note">不透明度点底栏「保存」才生效；层级按钮点一下立刻动，不用保存。</p>
              </template>

              <div class="ph-actions">
                <button class="btn small" type="button" :class="{ danger: stopConfirm }" :disabled="!running" @click="stopServer">
                  {{ stopConfirm ? '再点一次：关闭手机连接服务' : '关闭手机连接服务' }}
                </button>
                <span class="ph-actions-note">关掉之后手机那头会断，需要重新扫码。</span>
              </div>
            </div>
          </div>
        </section>
      </div>

      <div class="mt-dlg-foot">
        <span class="grow"></span>
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn primary" type="button" @click="confirm">{{ isEdit ? '保存' : '添加到画布' }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 壳子沿用摄像头设置那张（.mt-cam-dlg），但内容只有两栏：左边二维码，右边预览 + 说明 */
.ph-dlg { width: min(720px, 100%); height: min(520px, calc(100vh - 56px)); }
.ph-main { overflow: auto; }

.ph-dot {
  flex: none; width: 7px; height: 7px; border-radius: 50%;
  background: var(--muted); opacity: .5;
}
.ph-dot.run { background: #f59e0b; opacity: 1; }
.ph-dot.on { background: #22c55e; opacity: 1; }
.ph-dot.err { background: #ef4444; opacity: 1; }
.ph-status { font-size: 11.5px; color: var(--muted); white-space: nowrap; }
.ph-status.on { color: #22c55e; }
.ph-status.err { color: #ef4444; }

.ph-cols { display: flex; gap: 18px; align-items: flex-start; }
.ph-left { flex: 0 0 240px; display: flex; flex-direction: column; gap: 8px; }
.ph-right { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 10px; }

/* 二维码必须白底黑码：深色主题下直接贴 SVG 会扫不出来 */
.ph-qr {
  width: 240px; height: 240px; border-radius: 12px; background: #fff;
  display: grid; place-items: center; overflow: hidden;
  box-shadow: 0 0 0 1px rgba(255, 255, 255, .10);
}
.ph-qr.dis { background: var(--field); }
.ph-qr-svg { width: 100%; height: 100%; display: grid; place-items: center; }
.ph-qr-svg :deep(svg) { width: 100%; height: 100%; display: block; }
.ph-qr-empty { color: #6b7280; font-size: 12px; text-align: center; padding: 0 12px; }

.ph-url { display: flex; gap: 6px; }
.ph-url input {
  flex: 1 1 auto; min-width: 0; height: 28px; padding: 0 8px;
  border: 1px solid var(--border); border-radius: 7px;
  background: var(--field); color: var(--muted); font-size: 11px;
}
.ph-tip { margin: 0; font-size: 11.5px; line-height: 1.6; color: var(--muted); }
.ph-tip b { color: var(--text); font-weight: 600; }

.ph-preview {
  position: relative; width: 100%; aspect-ratio: 16 / 9; border-radius: 10px;
  background: #000; overflow: hidden;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, .06);
}
.ph-preview img { width: 100%; height: 100%; object-fit: contain; display: block; }
.ph-preview-wait {
  position: absolute; inset: 0; display: grid; place-items: center;
  color: #9aa0a6; font-size: 12px; background: rgba(0, 0, 0, .35);
}

.ph-steps { margin: 0; padding-left: 18px; font-size: 11.5px; line-height: 1.7; color: var(--muted); }
.ph-steps li { margin: 1px 0; }

.ph-error {
  margin: 0; padding: 6px 8px; border-radius: 7px; font-size: 11.5px;
  color: #fca5a5; background: rgba(239, 68, 68, .10);
}
.ph-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.ph-actions .btn.small { height: 26px; padding: 0 10px; font-size: 11.5px; }
.ph-actions .btn.danger { border-color: rgba(239, 68, 68, .5); color: #fca5a5; }
.ph-actions-note { font-size: 11px; color: var(--muted); }
</style>
