<script setup>
/* 画面捕捉设置 —— 全屏 / 窗口（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉，
 * 下面包括全屏（第2张图设置）， 窗口（第3张图），截屏（截取屏幕某个区域）」）。
 *
 * 版式照主播给的直播伴侣两张截图：标题「选择屏幕 / 选择窗口」，中间是可选清单，
 * 下面是「设置」一节，底栏 取消 / 确定。但**只摆真能生效的开关**（和摄像头设置同一个原则）：
 *   真生效：选哪块显示器（Electron 的 screen.getAllDisplays）、选哪个窗口（desktopCapturer），
 *           确定之后主进程的 setDisplayMediaRequestHandler 就按这个源开流（capture-pick）。
 *   做不到：显示鼠标 / 兼容性(3D游戏) / 兼容性捕获——那是 Windows 采集器（直播伴侣 / OBS）的开关，
 *           Chromium 的屏幕采集没有对应接口，所以三项置灰并在下面注明，不摆假开关。
 * 浏览器里没有 electronAPI：显示器只能给「当前屏幕」一条，窗口列表为空，
 * 确定后交给系统选择器（主播自己选一块屏 / 一个窗口），同样能上画布。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { toast } from '../lib/store.js';
import { displayLabelOf, isDesktopCapture, listDisplays, listWindows } from '../lib/screenCapture.js';

const props = defineProps({
  open: { type: Boolean, default: false },
  /* screen = 全屏（选择屏幕），window = 窗口（选择窗口） */
  mode: { type: String, default: 'screen' },
  /* 编辑已有画面捕捉图层时带进来（回填选中的显示器 / 窗口） */
  layer: { type: Object, default: null },
  sceneName: { type: String, default: '场景一' },
});
const emit = defineEmits(['close', 'apply']);

const displays = ref([]);
const windows = ref([]);
const displayId = ref(0);
const winId = ref('');
const busy = ref(false);
const tip = ref('');

const isWindow = computed(() => props.mode === 'window');
const title = computed(() => (isWindow.value ? '选择窗口' : '选择屏幕'));
const desktop = computed(() => isDesktopCapture());
const curDisplay = computed(() => displays.value.find((d) => Number(d.id) === Number(displayId.value)) || displays.value[0] || null);
/* 窗口模式：列得出窗口就必须选一个；浏览器版列不出窗口（desktop=false），
   确定后交给系统选择器，所以允许直接确定（否则这条路是死的）。 */
const canConfirm = computed(() => !busy.value && (isWindow.value ? (!!winId.value || !desktop.value) : !!curDisplay.value));

/* 分辨率写成人话：3840×2160（主播截图里就是这一行字） */
function resText(d) {
  return (d && d.width && d.height ? d.width + '×' + d.height : '分辨率未知');
}

async function refresh() {
  busy.value = true;
  tip.value = '';
  try {
    if (isWindow.value) {
      windows.value = await listWindows();
      if (!windows.value.length) {
        tip.value = desktop.value
          ? '现在没有列出来的窗口：先把要抓的窗口打开、别最小化，再点「刷新」'
          : '浏览器版列不出窗口：点「确定」后由系统选择器让你选一个窗口';
      }
    } else {
      displays.value = await listDisplays();
      if (!desktop.value) {
        tip.value = '浏览器版只能拿到当前这一块屏幕（多屏要客户端版）；点「确定」后系统还会让你确认一次';
      }
    }
  } finally {
    busy.value = false;
  }
}

/* 打开时回填：编辑带进来的源优先，其次主屏 / 列表第一个 */
watch(
  () => props.open,
  async (open) => {
    if (!open) return;
    winId.value = '';
    displayId.value = 0;
    const l = props.layer || null;
    if (isWindow.value && l && l.captureMode === 'window') winId.value = String(l.captureId || '');
    if (!isWindow.value && l && l.captureMode === 'screen') displayId.value = Math.round(Number(l.captureDisplay) || 0);
    await refresh();
    if (isWindow.value && winId.value && !windows.value.some((w) => w.id === winId.value)) {
      /* 窗口 id 重启就变：编辑老图层时列表里找不到它，按标题定位一次 */
      const byName = windows.value.find((w) => w.name === String(l.captureName || ''));
      winId.value = byName ? byName.id : '';
    }
    if (!isWindow.value && !displayId.value) {
      const primary = displays.value.find((d) => d.primary) || displays.value[0];
      displayId.value = primary ? Number(primary.id) : 0;
    }
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKey);
});

function onKey(ev) {
  if (!props.open) return;
  if (ev.key === 'Escape') {
    ev.stopPropagation();
    close();
  }
}
if (typeof window !== 'undefined') window.addEventListener('keydown', onKey);

function close() {
  emit('close');
}

function confirm() {
  if (busy.value) return;
  if (isWindow.value) {
    const w = windows.value.find((x) => x.id === winId.value);
    if (!w) {
      if (!desktop.value) {
        /* 浏览器版没有窗口列表：让主进程 / 系统选择器给一路。
           captureMode 留空 = 老「投屏」那条路（不 pick、走系统选择器），别写死成某一台显示器。 */
        emit('apply', { captureMode: '', captureId: '', captureName: '', captureDisplay: 0 });
        return;
      }
      toast('先选一个窗口（列表里没有就点「刷新」）', 'warn');
      return;
    }
    emit('apply', {
      captureMode: 'window',
      captureId: w.id,
      captureName: w.name,
      captureDisplay: 0,
    });
    return;
  }
  const d = curDisplay.value;
  if (!d) {
    toast('没有可选的显示器：先点「刷新」', 'warn');
    return;
  }
  const idx = Math.max(0, displays.value.findIndex((x) => x.id === d.id));
  emit('apply', {
    captureMode: 'screen',
    captureId: '',
    captureDisplay: Number(d.id) || 0,
    /* 名字写成「显示器1 3840×2160」：素材行摘要、绿幕窗口的兜底匹配都用它 */
    captureName: displayLabelOf(d, idx) + ' ' + resText(d),
  });
}
</script>

<template>
  <div v-if="open" class="mt-mask">
    <div class="mt-dlg mt-cap-dlg" role="dialog" :aria-label="title">
      <header class="mt-dlg-head">
        <span class="t">{{ title }}</span>
        <span class="grow"></span>
        <button class="mt-dlg-x" type="button" title="关闭（Esc）" @click="close">×</button>
      </header>

      <div class="mt-dlg-body cap-body">
        <!-- 全屏：显示器清单（主播截图第2张：红点单选 + 「显示器1 3840×2160」） -->
        <template v-if="!isWindow">
          <div class="cap-list">
            <button
              v-for="(d, i) in displays"
              :key="d.id"
              type="button"
              class="cap-item"
              :class="{ on: Number(displayId) === Number(d.id) }"
              @click="displayId = Number(d.id)"
            >
              <i class="dot"></i>
              <span class="nm">{{ displayLabelOf(d, i) }}</span>
              <span v-if="d.primary" class="cap-main">主屏</span>
              <span class="res">{{ resText(d) }}</span>
            </button>
          </div>
          <p v-if="!displays.length" class="insp-note">还没有读到显示器：点下面的「刷新」再来一次。</p>
        </template>

        <!-- 窗口：标题说明 + 下拉（主播截图第3张） -->
        <template v-else>
          <p class="cap-lead">选择窗口（请保持窗口打开并放于桌面上）</p>
          <div class="cap-pick">
            <select v-model="winId" :disabled="busy || !windows.length" :title="windows.length ? '要抓的那个窗口' : '浏览器版没有窗口列表'">
              <option value="">{{ windows.length ? '请选择' : (desktop ? '没有可选的窗口' : '浏览器版由系统选择器选窗口') }}</option>
              <option v-for="w in windows" :key="w.id" :value="w.id">{{ w.name }}</option>
            </select>
            <button class="mini" type="button" :disabled="busy" title="重新列一遍现在开着的窗口" @click="refresh">
              {{ busy ? '刷新中…' : '刷新' }}
            </button>
          </div>
        </template>

        <!-- 设置（两张截图都有这一节；这三项是采集器的开关，Chromium 没有接口） -->
        <div class="cap-sec">设置</div>
        <label class="cap-chk dis" title="浏览器 / Electron 的屏幕采集没有「是否带鼠标指针」的开关，由系统采集决定">
          <input type="checkbox" disabled />
          <span>显示鼠标</span>
          <span class="cap-why">由系统采集决定，没有开关</span>
        </label>
        <template v-if="isWindow">
          <label class="cap-chk dis" title="3D 游戏的兼容性采集是 Windows 采集器的开关，Chromium 没有对应接口">
            <input type="checkbox" disabled />
            <span>兼容性：3D游戏需要勾选</span>
            <span class="cap-why">采集器开关，做不到</span>
          </label>
          <label class="cap-chk dis" title="「兼容性捕获」会把窗口附近的内容一起拍进来，是直播伴侣 / OBS 的选项">
            <input type="checkbox" disabled />
            <span>兼容性捕获：可能采集到窗口附近画面</span>
            <span class="cap-why">采集器开关，做不到</span>
          </label>
        </template>

        <p v-if="tip" class="insp-note">{{ tip }}</p>
        <p class="insp-note">
          {{ isWindow ? '窗口捕捉' : '全屏捕捉' }}是真画面：确定后这一层会开一路屏幕流，画布预览和直播窗口都按它显示。
          设置里那三项置灰是故意的——它们属于 Windows 采集器（直播伴侣 / OBS），浏览器内核没有这些开关；
          要固定鼠标指针 / 3D 兼容行为，请在那里用「窗口捕获」抓本程序画面。
        </p>
      </div>

      <div class="mt-dlg-foot">
        <button class="btn" type="button" :disabled="busy" @click="refresh">刷新</button>
        <span class="grow"></span>
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn primary" type="button" :disabled="!canConfirm" @click="confirm">确定</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mt-cap-dlg { width: min(540px, 100%); }
.cap-body { display: flex; flex-direction: column; gap: 10px; }
.cap-list { display: flex; flex-direction: column; gap: 8px; }
/* 行样式对着截图：深色圆角块 + 左边粉红单选点 + 右边分辨率 */
.cap-item {
  display: flex; align-items: center; gap: 10px; width: 100%;
  padding: 12px 14px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--field); color: var(--text); font: inherit; font-size: 13px;
  text-align: left; cursor: pointer;
}
.cap-item:hover { border-color: var(--border-strong, rgba(255, 255, 255, .2)); }
.cap-item.on { border-color: var(--accent); background: var(--accent-weak, rgba(255, 59, 107, .12)); }
.cap-item .dot {
  flex: none; width: 14px; height: 14px; border-radius: 50%;
  border: 1px solid var(--border-strong, rgba(255, 255, 255, .3)); background: transparent;
}
.cap-item.on .dot { border-color: #ff3b6b; box-shadow: inset 0 0 0 3.5px #ff3b6b; }
.cap-item .nm { flex: 0 0 auto; }
.cap-item .res { margin-left: auto; color: var(--muted); font-variant-numeric: tabular-nums; }
.cap-main {
  flex: none; padding: 0 6px; border-radius: 999px; font-size: 10px; line-height: 16px;
  color: var(--accent); border: 1px solid var(--accent);
}
.cap-lead { margin: 0; font-size: 13px; color: var(--text); }
.cap-pick { display: flex; align-items: center; gap: 8px; }
.cap-pick select {
  flex: 1 1 auto; min-width: 0; height: 30px; padding: 0 8px; border: 1px solid var(--border);
  border-radius: 8px; background: var(--field); color: var(--text); font: inherit; font-size: 12px;
}
.cap-sec { margin-top: 4px; font-size: 13px; font-weight: 600; color: var(--text); }
.cap-chk { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--text-dim); }
.cap-chk input { accent-color: var(--accent); }
.cap-chk.dis { opacity: .55; }
.cap-why { margin-left: auto; font-size: 10.5px; color: var(--muted); }
</style>
