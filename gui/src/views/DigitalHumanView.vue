<script setup>
/* 直播间（2026-12 用户：「参考直播伴侣，直播间，要给 gui 直播间加上场景、素材、预览画面」）。
 *
 * 结构照直播伴侣的「画布」页（那边的画布就是直播间），但没有搬它的三栏外壳：
 *   顶部条 = 画面比率（跟绿幕窗口真实尺寸走）/ 画布背景（透明 / 黑 / 白 / 绿 / 任意色）/
 *            视频素材怎么摆 / 显示比例 / 启用视频直播
 *   左栏   = 场景磁贴 + 当前场景的素材列表（LiveScenePanel）
 *   中间   = 预览画布（MtCanvasStage）：按绿幕窗口的宽高比画，背景铺最底层，素材图层叠在上面，
 *            拖动改位置、右下角改大小，选中素材后预览区右侧浮出「工具箱」一列（MtCanvasTools：适应 / 对齐 /
 *            旋转 / 镜像 / 层级 / 撤销，图标 + 文字）
 *   弹窗   = 添加素材（MtAddMediaDialog）/ 素材库（MtMediaLibrary）/ 素材设置（MtLayerDialog）/
 *            素材菜单（MtLayerMenu）/ 摄像头设置（MtCameraDialog）/ 图像幻灯片（MtSlideDialog）；
 *   多场景（2026-12 用户：「原来直播间是多场景，后来去掉了。现在再加回来」）：切 / 新建 / 改名 /
 *   删除都走 lib/scenes.js，切完立刻 saveNow() 落盘——绿幕窗口下一轮轮询读到的顶层 layers 就是新场景
 *
 * 数据只有一个真源：cfg.video_sync.canvas_layout = { name, ratio, layers, activeId, scenes[] }，
 * 前端改它就是改配置，installAutoSave 的 700ms 防抖自动落 livestream.db（见 lib/scenes.js 的注释：
 * VideoSyncConfig 是 extra="ignore"，所以多场景表塞在声明过的 canvas_layout 里，不新开字段）。
 *
 * 上播：绿幕窗口按 wall_state.canvasLayers 画同一份图层；数字人显隐与初始视频让位共用
 * lib/stageModel.js（预览画布固定按「编排」显示：数字人常显，方便摆位置）。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import {
  LAYER_LABEL, RATIOS, applyCameraSettings, captureSourceLabel, layerSummary, newLayer,
  normalizeLiveFields, normalizeRotation, normalizeSlideFields, topZ, turnLayerBox,
} from '../lib/canvas.js';
import {
  SCENE_MAX, activeScene, addScene, delScene, duplicateScene, ensureScene, renameScene,
  sceneLayers, sceneList, switchScene, touch,
} from '../lib/scenes.js';
import { closeDialog, closeMenu, layerUi, openMenu } from '../lib/layerMenu.js';
import { editConfigQuiet, flushSave, modal, onEvent, saveNow, saveState, state, toast } from '../lib/store.js';
import { getPath, setPath } from '../lib/util.js';
import { api } from '../lib/http.js';
import { applyWallSize, prewarmWall, wallSize } from '../lib/videoWall.js';
import { canNativeSnip, snipWithOverlay } from '../lib/screenCapture.js';
import { imagePreviewOf } from '../lib/previewCache.js';
import LiveScenePanel from '../components/LiveScenePanel.vue';
import MtAddMediaDialog from '../components/MtAddMediaDialog.vue';
import MtAvatarDialog from '../components/MtAvatarDialog.vue';
import MtVideoDialog from '../components/MtVideoDialog.vue';
import MtImageDialog from '../components/MtImageDialog.vue';
import MtCanvasStage from '../components/MtCanvasStage.vue';
import MtCameraDialog from '../components/MtCameraDialog.vue';
import MtCaptureDialog from '../components/MtCaptureDialog.vue';
import MtSnipDialog from '../components/MtSnipDialog.vue';
import MtCanvasTools from '../components/MtCanvasTools.vue';
import MtLayerDialog from '../components/MtLayerDialog.vue';
import MtLayerMenu from '../components/MtLayerMenu.vue';
import MtMediaLibrary from '../components/MtMediaLibrary.vue';
import MtPhoneDialog from '../components/MtPhoneDialog.vue';
import MtSlideDialog from '../components/MtSlideDialog.vue';
import { useDhViewSettings } from '../lib/dh-view-settings.js';

ensureScene();
const scene = computed(() => activeScene.value || { name: '场景一', ratio: '16:9', layers: [] });
const layers = computed(() => sceneLayers.value);
/* 左栏磁贴：[{ id, name, count, active }]（lib/scenes.js 的 sceneList） */
const scenes = computed(() => sceneList.value);
const selectedId = ref('');
const selected = computed(() => layers.value.find((l) => l.id === selectedId.value) || null);
const addOpen = ref(false);
const libOpen = ref(false);
const libTab = ref('image');
/* 摄像头设置弹窗（2026-12 用户：「参考直播伴侣实现添加摄像头素材的所有功能和界面」）：
 * create = 从「添加素材 → 摄像头」进来，确认后新建一个图层；edit = 对已有摄像头图层改设置 */
const camOpen = ref(false);
const camMode = ref('create');
const camId = ref('');
const camLayer = computed(() => (camMode.value === 'edit' ? layers.value.find((l) => l.id === camId.value) || null : null));

/* ───────── 直播中锁定：整间直播间只读（2026-12 用户：截图划掉工具条的「开始播放」开关） ─────────
 * 用户原话：「未开始 直播间能编辑；直播开始后直播间不能编辑」，工具条上那颗「开始播放 / 停止直播」
 * 开关旁边写着「去掉」。
 *
 * 所以这里不再自己开一套开关（以前是 localStorage 里的 livestream.liveLocked，跟真开播完全脱钩：
 * 点「开始播放」其实什么都没播，右上角真开播了直播间却还能改）。现在锁只认真实开播状态——
 * 顶栏右上角「开始直播 / 停止直播」把播报器拉起来（语音还是视频都算）之后，直播间自动锁；
 * 点「停止直播」后自动解锁。状态来自 /status/light（App.vue 每 2.5 秒轮询一次）。
 *
 * 口径：这把锁只拦**本机界面上的编排操作**，不碰后端、不改 wall_state——正在播的画面一点不受影响，
 * 它拦的是「手一抖把场上的画面改了」。所以全部是界面侧的：
 *   1) 会改内容的入口（加 / 删 / 改素材、场景删改、画布拖动缩放、画面比率、
 *      Ctrl+Z）在 handler 里先过 editBlocked()，直接拦下（2026-12 用户：「把右下角的提示去掉」
 *      —— 不再每次点击都弹「正在直播中：先点「停止直播」再修改」的 toast，按钮本身已置灰）；
 *   2) 控件同时置灰（左栏 / 工具条 / 画布由 liveLocked 传下去），别让人对着能点的按钮白点；
 *   3) 开播那一刻把开着的编辑弹窗关掉、选中清掉——留一个开着的弹窗等于留一条后门。 */
const liveLocked = computed(() => !!(state.light && state.light.broadcasting));

/* 开播瞬间（轮询把 broadcasting 翻成 true）收掉所有编辑入口：
   添加素材 / 素材库 / 摄像头 / 幻灯片 / 素材菜单 / 素材设置，外加画布选中 */
watch(liveLocked, (on) => {
  if (!on) return;
  addOpen.value = false;
  libOpen.value = false;
  camOpen.value = false;
  phoneOpen.value = false;
  slideOpen.value = false;
  avatarOpen.value = false;
  videoOpen.value = false;
  captureOpen.value = false;
  snipOpen.value = false;
  closeMenu();
  closeDialog();
  selectedId.value = '';
});

/* 所有会改内容的入口都先问它：锁着就直接拦（不弹 toast，控件已置灰足以说明；见上方注释） */
function editBlocked() {
  return liveLocked.value;
}

/* 子组件里锁着还被点到（按钮已置灰，双击磁贴 / 键盘还是会到）：同样静默拦下 */
function onBlocked() {
}

/* 「添加素材」的三个入口（左栏按钮 / 画布空态 / 素材库跳转）统一走这里 */
function openAdd() {
  if (editBlocked()) return;
  addOpen.value = true;
}

function openCameraSettings(mode, id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  camMode.value = mode === 'edit' && id ? 'edit' : 'create';
  camId.value = String(id || '');
  camOpen.value = true;
}

/* 「摄像头设置」弹窗确认：新建就加一层，编辑就写回那个图层（采集参数一变，画布那头会重开一路流） */
function onCameraApply(settings) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (camMode.value === 'edit') {
    const l = layers.value.find((x) => x.id === camId.value);
    if (!l) {
      camOpen.value = false;
      toast('这个素材已经不在了', 'warn');
      return;
    }
    applyCameraSettings(l, settings);
    /* 不透明度在旧那条「素材设置」里也能改，摄像头改走「摄像头设置」后不能丢这个能力 */
    if (Number.isFinite(Number(settings.opacity))) {
      l.opacity = Math.min(1, Math.max(0.1, Number(settings.opacity)));
    }
    touch();
    toast('摄像头设置已应用', 'ok');
  } else {
    const layer = newLayer('camera', Object.assign({ name: '摄像头', z: topZ(scene.value.layers) + 1 }, settings));
    scene.value.layers.push(layer);
    selectedId.value = layer.id;
    persist();
    toast('已加到画布：摄像头', 'ok');
  }
  camOpen.value = false;
}

/* 素材 ⋯ 菜单的「设置」对摄像头不再是那条通用素材设置，而是和「添加素材 → 摄像头」同一个弹窗
 * （2026-12 用户：「摄像头素材的菜单和视频素材一样，设置弹窗即使添加摄像头时的那个弹窗」）。
 * 菜单挂在 App 根下拿不到这里的弹窗状态，所以它只把 layerUi.cam +1，开窗在这里做。 */
watch(() => layerUi.cam, () => {
  if (!layerUi.id) return;
  closeDialog(); /* 万一通用素材设置还开着，先关掉，别叠两个弹窗 */
  openCameraSettings('edit', layerUi.id);
});

/* 图像幻灯片设置弹窗（2026-12 用户：「添加在线幻灯片素材设置」）：和摄像头一样，
 * create = 从「添加素材 → 图像幻灯片」进来；edit = 素材行「⋯ › 设置」改已有幻灯片 */
const slideOpen = ref(false);
const slideMode = ref('create');
const slideId = ref('');
const slideLayer = computed(() => (slideMode.value === 'edit' ? layers.value.find((l) => l.id === slideId.value) || null : null));

function openSlideSettings(mode, id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  slideMode.value = mode === 'edit' && id ? 'edit' : 'create';
  slideId.value = String(id || '');
  slideOpen.value = true;
}

/* 幻灯片确认：新建就加一层，编辑就把图片列表与轮播参数写回那个图层（画布那头按 slides 重新轮播） */
function onSlideApply(settings) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (slideMode.value === 'edit') {
    const l = layers.value.find((x) => x.id === slideId.value);
    if (!l) {
      slideOpen.value = false;
      toast('这个素材已经不在了', 'warn');
      return;
    }
    const fixed = normalizeSlideFields(Object.assign({}, l, settings));
    ['slides', 'slideItems', 'slideMode', 'slideInterval', 'slideTrans', 'slideSpeed', 'slideLoop', 'fit'].forEach((k) => { l[k] = fixed[k]; });
    if (Number.isFinite(Number(settings.opacity))) {
      l.opacity = Math.min(1, Math.max(0.1, Number(settings.opacity)));
    }
    touch();
    toast('幻灯片设置已应用', 'ok');
  } else {
    const layer = newLayer('slideshow', Object.assign({ name: '幻灯片', z: topZ(scene.value.layers) + 1 }, settings));
    scene.value.layers.push(layer);
    selectedId.value = layer.id;
    persist();
    toast('已加到画布：图像幻灯片', 'ok');
  }
  slideOpen.value = false;
}

/* 菜单「设置」对幻灯片走它自己的弹窗（同摄像头那条路：菜单只发 layerUi.slide +1） */
watch(() => layerUi.slide, () => {
  if (!layerUi.id) return;
  closeDialog();
  openSlideSettings('edit', layerUi.id);
});

/* ───────── 数字人设置弹窗（2026-12 用户：「数字人设置要参考摄像头设置，能够对数字人处理，比如模糊周边」）─────────
 * 和摄像头 / 幻灯片同一条路：素材行 ⋯ › 设置 对数字人分流到 MtAvatarDialog（基础 / 滤镜 / 人像处理 /
 * 绿幕抠图四节 + 一路实时预览）。菜单挂在 App 根下，只发 layerUi.avatar +1，开窗在这里做。 */
const avatarOpen = ref(false);
const avatarId = ref('');
const avatarLayer = computed(() => (avatarOpen.value ? layers.value.find((l) => l.id === avatarId.value && l.type === 'avatar') || null : null));
function openAvatarSettings(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layers.value.find((x) => x.id === id && x.type === 'avatar');
  if (!l) return;
  closeDialog();
  closeMenu();
  avatarId.value = l.id;
  avatarOpen.value = true;
}
watch(() => layerUi.avatar, () => {
  if (!layerUi.id) return;
  openAvatarSettings(layerUi.id);
});

/* ───────── 视频设置弹窗（2026-12 用户：「视频界面设置的结构也参考摄像头设置」）─────────
 * 视频素材的「设置」打开 MtVideoDialog（基础 / 滤镜 / 绿幕抠图 + 首帧预览），
 * 与摄像头 / 数字人同一条自增信号路。 */
const videoOpen = ref(false);
const videoId = ref('');
const videoLayer = computed(() => (videoOpen.value ? layers.value.find((l) => l.id === videoId.value && l.type === 'video') || null : null));
function openVideoSettings(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layers.value.find((x) => x.id === id && x.type === 'video');
  if (!l) return;
  closeDialog();
  closeMenu();
  videoId.value = l.id;
  videoOpen.value = true;
}
watch(() => layerUi.video, () => {
  if (!layerUi.id) return;
  openVideoSettings(layerUi.id);
});

/* ───────── 图片设置弹窗（2026-12 用户：「添加图片素材，设置时要参考视频设置，
 * 也有基本设置 / 滤镜设置 / 绿幕抠图」）─────────
 * 和视频 / 摄像头 / 数字人同一条自增信号路。 */
const imageOpen = ref(false);
const imageId = ref('');
const imageLayer = computed(() => (imageOpen.value ? layers.value.find((l) => l.id === imageId.value && l.type === 'image') || null : null));
function openImageSettings(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layers.value.find((x) => x.id === id && x.type === 'image');
  if (!l) return;
  closeDialog();
  closeMenu();
  imageId.value = l.id;
  imageOpen.value = true;
}
watch(() => layerUi.image, () => {
  if (!layerUi.id) return;
  openImageSettings(layerUi.id);
});

/* ───────── 画面捕捉（全屏 / 窗口）与截屏（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉，
 * 下面包括全屏（第2张图设置）， 窗口（第3张图），截屏（截取屏幕某个区域）」）─────────
 *
 * 全屏 / 窗口：先弹 MtCaptureDialog（选显示器 / 选窗口），确定后加一层 screen 图层，
 *   图层上带 captureMode / captureDisplay / captureId / captureName——画布预览和绿幕窗口
 *   都按这四个字段去主进程要同一路采集源（lib/screenCapture.js）。
 *   素材行 ⋯ › 设置 也回到这张弹窗（换屏 / 换窗口），走 layerUi.capture 自增信号。
 * 截屏：弹 MtSnipDialog（拍整屏 → 框选 → 上传素材库），回来就是一张普通图片素材。 */
const captureOpen = ref(false);
const captureMode = ref('screen');
const captureId = ref('');
const captureLayer = computed(() => (captureOpen.value && captureId.value
  ? layers.value.find((l) => l.id === captureId.value && l.type === 'screen') || null
  : null));

function openCaptureSettings(mode, id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  captureMode.value = mode === 'window' ? 'window' : 'screen';
  captureId.value = String(id || '');
  captureOpen.value = true;
  closeMenu();
  closeDialog();
}

/* 确定：新建就加一层；编辑就改那一层的采集源（采集签名一变，画布与窗口会各自重开一路流） */
function onCaptureApply(settings) {
  if (editBlocked()) return;
  const s = settings || {};
  const l = captureId.value ? layers.value.find((x) => x.id === captureId.value) : null;
  if (l) {
    l.captureMode = s.captureMode;
    l.captureDisplay = s.captureDisplay;
    l.captureId = s.captureId;
    l.captureName = s.captureName;
    normalizeLiveFields(l);
    /* 名称跟着来源走（「全屏」「窗口」），但主播自己改过名字就别覆盖 */
    const auto = ['全屏', '窗口', '投屏'];
    if (!l.name || auto.includes(String(l.name))) l.name = captureMode.value === 'window' ? '窗口' : '全屏';
    touch();
    saveNow();
    toast('已换到：' + captureSourceLabel(l), 'ok');
  } else {
    addLayer({
      type: 'screen',
      /* 名字看弹窗模式而不是 captureMode：浏览器版窗口捕捉没有源（captureMode 留空走系统选择器） */
      name: captureMode.value === 'window' ? '窗口' : '全屏',
      captureMode: s.captureMode,
      captureDisplay: s.captureDisplay,
      captureId: s.captureId,
      captureName: s.captureName,
    });
  }
  captureOpen.value = false;
  /* 全屏（整块显示器）采集：直播窗口要是就在这块屏上，画面必然把它自己拍进去（套娃）。
   * 多屏时主进程能把它挪到另一块屏；单屏物理上无解，只能明说。 */
  if (captureMode.value === 'screen') {
    const api = typeof window !== 'undefined' && window.electronAPI && window.electronAPI.capture;
    const displayId = Number((l && l.captureDisplay) || s.captureDisplay || 0);
    if (api && typeof api.avoidWall === 'function' && displayId) {
      api.avoidWall(displayId).then((r) => {
        if (!r) return;
        if (r.moved) toast('直播窗口已挪到另一块屏（否则全屏会把它自己拍进去）', 'warn');
        else if (r.overlap) toast('全屏会把直播窗口自己拍进去：单屏没法避免，请把直播窗口放到另一块屏，或改用「截屏」框一块不含它的区域', 'warn');
      }).catch(() => { /* 老外壳没有这个口 */ });
    }
  }
}

/* 素材行 ⋯ › 设置：画面捕捉图层走它自己的弹窗（和摄像头 / 幻灯片同一条自增信号路）。
 * 实时区域图层（captureMode='region'）不是「换显示器 / 换窗口」，而是重新框一块。 */
watch(() => layerUi.capture, () => {
  if (!layerUi.id) return;
  const l = layers.value.find((x) => x.id === layerUi.id && x.type === 'screen');
  if (!l) return;
  if (l.captureMode === 'region' && canNativeSnip()) { reselectRegion(l); return; }
  openCaptureSettings(l.captureMode === 'window' ? 'window' : 'screen', l.id);
});

/* 重新框一块区域，改的是这一层（不新增图层）：换显示器 / 换选区都会换采集指纹，窗口跟着重开流 */
async function reselectRegion(l) {
  if (editBlocked() || !l) return;
  if (snipBusy.value) return;
  snipBusy.value = true;
  try {
    const picked = await snipWithOverlay();
    if (!picked || !picked.rect) return;
    if (editBlocked()) return;
    l.captureMode = 'region';
    l.captureDisplay = picked.displayId;
    l.captureRect = picked.rect;
    touch();
    saveNow();
    toast('已更新屏幕区域', 'ok');
  } catch (e) {
    toast('区域捕捉失败：' + (e && e.message ? e.message : String(e)), 'err');
  } finally {
    snipBusy.value = false;
  }
}

const snipOpen = ref(false);
const snipBusy = ref(false);
/* 截屏 = **实时区域捕捉**（2026-12 用户：「不是截图，是截住这块屏幕」）：
 * 桌面外壳里走主进程的全透明覆盖层——先把本程序藏起来 → 主播在真桌面上框一块 →
 * 主界面回来 → 加一层 captureMode='region' 的 screen 图层，画布和直播窗口实时显示这块屏幕。
 * 不再是静态图片：不截图、不上传素材库。
 * 浏览器里没有这层窗口，退回 MtSnipDialog（浏览器只能做静态截图）。 */
async function openSnip() {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (!canNativeSnip()) {
    snipOpen.value = true;
    return;
  }
  if (snipBusy.value) return;
  snipBusy.value = true;
  try {
    const picked = await snipWithOverlay();
    if (!picked || !picked.rect) return;     /* Esc / 右键取消：什么都不加 */
    if (editBlocked()) return;
    addLayer({
      type: 'screen',
      name: '区域',
      captureMode: 'region',
      captureDisplay: picked.displayId,
      captureRect: picked.rect,
      captureId: '',
      captureName: '',
    });
    toast('已添加屏幕区域（实时画面）', 'ok');
    /* 选区里包含直播窗口 = 画面自己拍自己（套娃）。主进程能挪就挪了，挪不开让主播自己挪 */
    if (picked.wallMoved) {
      toast('直播窗口已挪到选区外（不然画面会自己拍自己）', 'warn');
    } else if (picked.wallOverlap) {
      toast('选区里有直播窗口，画面会套娃：把直播窗口拖出选区，或改框一块', 'warn');
    }
  } catch (e) {
    toast('区域捕捉失败：' + (e && e.message ? e.message : String(e)), 'err');
  } finally {
    snipBusy.value = false;
  }
}
/* 截屏弹窗已经把 PNG 传进素材库了，这里只负责把它加到画布（和「图片」素材同一条路） */
function onSnipApply(payload) {
  if (editBlocked()) return;
  const p = payload || {};
  if (!p.src) return;
  snipOpen.value = false;
  addLayer({ type: 'image', name: p.name || '截屏', src: p.src });
}

/* ───────── 手机摄像头设置弹窗（2026-12 方案 B：手机扫码直连）─────────
 * 「添加素材 → 手机摄像头」与素材行 ⋯ › 设置 打开同一张 MtPhoneDialog：
 * 二维码 / 连接状态 / 断开连接；分辨率与画质在手机上选（只有手机那头知道实时能力），
 * 画布这一层只记摆放与不透明度。 */
const phoneOpen = ref(false);
const phoneMode = ref('create');
const phoneId = ref('');
const phoneLayer = computed(() => (phoneMode.value === 'edit'
  ? layers.value.find((l) => l.id === phoneId.value && l.type === 'phone') || null
  : null));

function openPhoneSettings(mode, id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  phoneMode.value = mode === 'edit' && id ? 'edit' : 'create';
  phoneId.value = String(id || '');
  phoneOpen.value = true;
}

/* 手机摄像头确认：新建就加一层（只能有一层），编辑只改不透明度 */
function onPhoneApply(settings) {
  if (editBlocked()) return;
  if (phoneMode.value === 'edit') {
    const l = layers.value.find((x) => x.id === phoneId.value);
    if (!l) {
      phoneOpen.value = false;
      toast('这个素材已经不在了', 'warn');
      return;
    }
    if (Number.isFinite(Number(settings.opacity))) {
      l.opacity = Math.min(1, Math.max(0.1, Number(settings.opacity)));
    }
    touch();
    toast('手机摄像头设置已应用', 'ok');
  } else {
    /* 只留一个：手机那一头是一路转发的流，画布上摆两层没有意义，
       删的时候还会互相抢「连没连上」的状态。 */
    const exists = scene.value.layers.find((l) => l && l.type === 'phone');
    if (exists) {
      selectedId.value = exists.id;
      phoneOpen.value = false;
      toast('画布上已经有一个手机摄像头了：只能放一个，已经帮你选中它', 'warn');
      return;
    }
    const layer = newLayer('phone', {
      name: '手机摄像头',
      z: topZ(scene.value.layers) + 1,
      opacity: Number(settings && settings.opacity) || 1,
    });
    scene.value.layers.push(layer);
    selectedId.value = layer.id;
    persist();
    /* 结构变化立刻落盘：绿幕窗口靠 config_updated 才会把这一层画上去 */
    saveNow();
    toast('已加到画布：手机摄像头（手机扫码后出画面）', 'ok');
  }
  phoneOpen.value = false;
}

watch(() => layerUi.phone, () => {
  if (!layerUi.id) return;
  closeDialog();
  openPhoneSettings('edit', layerUi.id);
});

/* 手机连没连上：画布上这一层要写「等待手机画面…」就得知道。
 * 只有画布上真有手机素材时才每 2 秒问一次，没有就一个请求都不发。 */
const phoneOnline = ref(false);
let phoneTimer = 0;
async function pollPhone() {
  try {
    const st = await api('GET', '/phone/state');
    phoneOnline.value = !!(st && st.connected);
  } catch (err) {
    phoneOnline.value = false;
  }
}
function syncPhonePoll() {
  const has = (scene.value.layers || []).some((l) => l && l.type === 'phone' && !l.hidden);
  if (has && !phoneTimer) {
    phoneTimer = window.setInterval(pollPhone, 2000);
    pollPhone();
  } else if (!has && phoneTimer) {
    window.clearInterval(phoneTimer);
    phoneTimer = 0;
    phoneOnline.value = false;
  }
}
watch(
  () => (scene.value.layers || []).map((l) => l.type + ':' + (l.hidden ? 1 : 0)).join('|'),
  syncPhonePoll,
  { immediate: true }
);
onBeforeUnmount(() => {
  if (phoneTimer) window.clearInterval(phoneTimer);
  phoneTimer = 0;
});

/* ───────── 直播窗口状态（当前场景）─────────
 * 2026-12-03 用户（截图圈住「黑场 / 静音 / 场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
 * 黑场 / 静音的按钮、/api/video/wall/command 命令通道、场景转场配置整套下线（VideoSync 里不再有
 * _blackout / _mute / canvasTrans）。这里只剩「窗口现在画的是哪一场」：后台 / 其它入口换了场景，
 * 界面跟着换过去，否则主播看到的还是旧场景的素材。
 *
 * 2026-12-07 用户：「我有 2 个场景，开始播报时我选择 2，但 1 先播放了。后来我把 1 删除了，
 * 还是播放 1，重启了几次才没，这个是不是设置不同步、不及时处理？」
 * 老写法在这里直接 switchScene(sid)（lib/scenes.js:touch 会造一份新的 layers 数组），
 * installAutoSave 的深 watch 700ms 后就把**整份配置**PUT 回 livestream.db —— 后端报的还是切换
 * 之前那一场（它下一轮轮询才读到新 activeId），于是主播刚选的那一场被界面自己写回去了，
 * 播的还是旧场景。跟改后端报来的场景只能「只看不写」：走 editConfigQuiet（和
 * lib/store.js 的 applySceneSwitch 一条规矩），并且本地还有没落盘的改动时压根不吃这份状态。 */
let sceneIntentAt = 0; // 本机最后一次主动切 / 增 / 删场景的时刻（毫秒）
let sceneIntentId = ''; // 那次主动切换想让它上的场景 id
let sceneRepush = 0; // 已经为这次意图重推过几次配置
const SCENE_ADOPT_GRACE_MS = 4000; // 这段时间内后端报的 canvasScene 可能是切换前的旧值
let sceneAdoptSkipWarned = 0;

function readWallState(st) {
  if (!st || typeof st !== 'object') return;
  const sid = String(st.canvasScene || '');
  if (!sid || !activeScene.value) return;
  if (sid === activeScene.value.id) {
    /* 后端已经按本机切的那一场在画了：这次意图结束 */
    if (sceneIntentId === sid) {
      sceneIntentId = '';
      sceneRepush = 0;
    }
    return;
  }
  /* 本地场景表里没有这一场：多半是本机刚删掉、后端还没跟上（它还在报删掉的那一场），
   * 绝不能反过来把删掉的场景捞回界面、再随一次保存写回库里 */
  if (!scenes.value.some((s) => s.id === sid)) return;
  /* 本地还有改动没落盘 / 刚切完场景：这份状态是旧的，等它追上再跟 */
  if (saveState.saving || saveState.dirty) return;
  if (sceneIntentAt && Date.now() - sceneIntentAt < SCENE_ADOPT_GRACE_MS) {
    const now = Date.now();
    if (now - sceneAdoptSkipWarned > 1000) {
      sceneAdoptSkipWarned = now;
      /* 主播刚切完场景，窗口里还是旧的：等窗口按新场景重画，别在这里改回去 */
      console.debug('[live] 后端还在报旧场景', sid, '本机场景', activeScene.value.id);
    }
    return;
  }
  /* 宽限期过了后端还在报别的场景：先分清是「本机那次 PUT 没落上」还是「后端真换场了」。
   * 未开播时本机这次切换是主播刚点的，后端忙 / 刚重启会把 PUT 丢掉 —— 再推一次配置，
   * 推过两次还不行就说明后端确实换过场，老老实实跟过去（别一直跟后端顶牛）。 */
  if (!editBlocked() && sceneIntentId && activeScene.value.id === sceneIntentId && sceneRepush < 2) {
    sceneRepush += 1;
    sceneIntentAt = Date.now();
    console.warn('[live] 场景没同步到后端，重新落一次配置', sceneIntentId, '（后端报', sid, '）');
    try {
      saveNow();
    } catch (e) {
      /* 配置还没加载好就算了，等自动保存 */
    }
    return;
  }
  sceneIntentId = '';
  sceneRepush = 0;
  /* 后端点动作（关键词 / 礼物里的「场景」）把画面切走了：只跟改本地引用，**不落盘** ——
   * 那次切换后端已经写进 canvas_layout 了，界面再 PUT 一次只会把整份配置写回去 */
  guardSceneChange(() => {
    editConfigQuiet(() => {
      switchScene(sid);
    });
    resetStageSelection();
  });
}
/* 2026-12 用户：「把更多弹窗内容移动到主界面」——「更多」浮层下线，转场与单条控制直接摆在
 * 工具条上（窄窗口由 .dh-top-row 的 flex-wrap 换行，不再用浮层藏功能）。 */
let offWallCtl = null;
onMounted(() => {
  /* 首屏先拿一次真实状态：WS 可能还没推过 video 事件 */
  pollLiveState();
  offWallCtl = onEvent((msg) => {
    if (msg && msg.type === 'video' && msg.state) readWallState(msg.state);
    /* 2026-12 直播窗口运行时改造：布局 / 播放计划改成独立事件推送（不再每次夹带全量 state） */
    else if (msg && msg.type === 'wall_layout' && msg.layout) readWallState({ canvasScene: msg.layout.scene });
    else if (msg && msg.type === 'wall_playback' && msg.plan) {
      /* 播放计划只带 playing/seq/cue：主界面只关心当前场景，这里不需要处理 */
    }
    else if (msg && msg.type === 'scene_switch') {
      /* 关键词 / 礼物动作把画面切走了（2026-12 用户要求「除了文本，音频、视频外增加上场景类型」）：
       * 配置那份已经被 lib/store.js 跟着改过了，这里只清掉画布上的选中和撤销栈 ——
       * 不清的话「撤销上一步」会把新场景的素材按旧场景的样子改回去。 */
      resetStageSelection();
    }
  });
});

  const { FRAME_PRESETS, sizePath, frame, frameValue, ratioKeyFor, onFrame, VIDEO_FRAMES, videoFrameValue, onVideoFrame, 
  ZOOM_MIN, ZOOM_MAX, ZOOM_STEP, ZOOM_KEY, zoomPctOf, readZoom, zoom, zoomPct, zoomReadout, onZoom, onZoomSlide } = useDhViewSettings({ 
  editBlocked, state, getPath, setPath, touch, flushSave, applyWallSize, toast, onSceneRatio: (v) => { scene.value.ratio = v; } });
/* ───────── 直播窗口状态（当前场景 / 当前片）─────────
 * 2026-12 用户：「编排 / 试播 / 直播」整组下线（编排就是常态：数字人常显，方便摆位置），
 * 这份状态还留着读一个字段：别的入口（后台 / 旧版脚本）换了场景时，界面跟着换过去。
 * 黑场 / 静音 2026-12-03 连同后端命令通道一起删了，这里不再读它们。 */
async function pollLiveState() {
  try {
    const s = await api('GET', '/video/wall/state');
    readWallState(s);
  } catch (e) { /* 挂件没开 / 后端没跑：保持上一次状态，别刷错误 */ }
}



/* ───────── 启用视频直播（video_sync.enabled）─────────
 * 2026-12 用户：「启用视频直播开关没加载直播间上」——原来这个开关跟着设置面板一起被删掉了，
 * 现在放回顶部工具条（和画面比率 / 显示比例并排）。关掉时顺手停掉正在放的画面。 */
const videoLiveOn = computed(() => !!getPath(state.cfg, 'video_sync.enabled'));
async function onVideoLive(ev) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const on = !!(ev && ev.target && ev.target.checked);
  setPath(state.cfg, 'video_sync.enabled', on);
  await flushSave();
  if (!on) {
    try { await api('POST', '/video/stop'); } catch (err) { /* 播放器没在跑，忽略 */ }
  }
  toast(on ? '视频直播已启用：开始直播会按视频播报（需先启用数字人服务商）' : '视频直播已关闭：开始直播按语音播报，视频只留声音或回退文本', on ? 'ok' : 'warn');
}

/* ───────── 直播窗口工具栏（video_sync.wall_toolbar）─────────
 * 2026-12 用户：「这个直播窗口是否可以有一个悬浮工具栏，控制这个直播窗口，并且在直播间控制
 * 这个工具栏的隐藏显示呢？」开关写给绿幕窗口（/wall 每轮 wall_state 读 wallToolbar）：
 * 开着时窗口里平时一个像素都不画，鼠标贴到顶部一条才浮现（切场景 / 静音 / 全屏 / 刷新 / 关闭），
 * 2.5 秒不动自己收回去；关掉连窗口里的鼠标监听都不挂。
 * 和上面几个控件不一样，这一条**直播中也能改**：它的用处就是「发现工具栏被窗口捕获拍进了画面，
 * 当场关掉」，跟着 editBlocked() 走反而失灵。 */
const wallToolbarOn = computed(() => getPath(state.cfg, 'video_sync.wall_toolbar') !== false);
async function onWallToolbar(ev) {
  const on = !!(ev && ev.target && ev.target.checked);
  setPath(state.cfg, 'video_sync.wall_toolbar', on);
  await flushSave();
  toast(
    on
      ? '直播窗口工具栏已打开：鼠标贴到直播窗口顶部就浮出来（2.5 秒不动自己收）'
      : '直播窗口工具栏已关闭：直播窗口里不会再出现这条浮层',
    on ? 'ok' : 'warn'
  );
}

/* ───────── 直播窗口消息流（video_sync.message_stream）─────────
 * 2026-12 用户（截图圈住「直播窗口工具栏」右边一格，写「启动消息流 / 如果启动在直播窗口显示
 * 实时流和回复内容」）：勾上后绿幕窗口左下角浮出一块面板，把平台收到的实时消息和回复贴出来。
 * 写配置、绿幕窗口每轮 wall_state 读 messageStream；**直播中也能改**——和工具栏同一条理由，
 * 发现面板被窗口捕获拍进画面、挡住画布时当场关掉。消息正文走 /ws 的 event / reply，不经过这里。 */
const messageStreamOn = computed(() => getPath(state.cfg, 'video_sync.message_stream') === true);
async function onMessageStream(ev) {
  const on = !!(ev && ev.target && ev.target.checked);
  setPath(state.cfg, 'video_sync.message_stream', on);
  await flushSave();
  toast(
    on
      ? '消息流已打开：直播窗口左下角会显示实时消息和回复（直播伴侣窗口捕获会一起拍进去）'
      : '消息流已关闭：直播窗口不再显示消息和回复',
    on ? 'ok' : 'warn'
  );
}

/* ───────── 背景：真配置 video_sync.background_*，画布铺在最底层 + 绿幕窗口同一份 ─────────
 * 2026-12 用户（截图圈住预览区、箭头指在画面比率右边）：「在画布比率后加上一个画布背景色
 * 黑色、白色、透明等」——工具条那一格就在这个块里读写，界面上只给「透明 / 黑 / 白 / 绿 /
 * 自定义颜色」；图片 / 视频两种背景仍只如实显示当前是什么（目前没有上传入口，别让下拉里
 * 随手一选就把配置里已有的背景文件顶掉）。 */
const fit = computed(() => {
  const v = String(getPath(state.cfg, 'video_sync.fit') || 'contain').toLowerCase();
  return v === 'cover' || v === 'fill' ? v : 'contain';
});
const BACKGROUND_MODES = ['transparent', 'color', 'image', 'video'];
const bgImageKey = computed(() => String(getPath(state.cfg, 'video_sync.background_image') || ''));
const bgMode = computed(() => {
  const raw = String(getPath(state.cfg, 'video_sync.background_mode') || '').trim().toLowerCase();
  if (BACKGROUND_MODES.includes(raw)) return raw;
  return bgImageKey.value ? 'image' : 'transparent';
});
const bgColor = computed(() => {
  const c = String(getPath(state.cfg, 'video_sync.custom_background') || '').trim();
  return /^#[0-9a-fA-F]{6}$/.test(c) ? c.toUpperCase() : '#00FF00';
});
const bgVideoKey = computed(() => String(getPath(state.cfg, 'video_sync.background_video') || ''));
/* 取流接口要「相对 data/视频」的名字：配置里存「背景/x.png」或「视频/x.mp4」 */
function wallRel(rel) {
  const raw = String(rel || '').replace(/\\/g, '/');
  return raw.indexOf('视频/') === 0 ? raw.slice('视频/'.length) : raw;
}
const bgImageUrl = computed(() => (bgImageKey.value
  ? (imagePreviewOf(wallRel(bgImageKey.value)) || '/api/video/wall/background?name=' + encodeURIComponent(wallRel(bgImageKey.value)))
  : ''));
const bgVideoUrl = computed(() => (bgVideoKey.value ? '/api/video/wall/media?name=' + encodeURIComponent(wallRel(bgVideoKey.value)) : ''));
const stageBg = computed(() => ({
  mode: bgMode.value,
  color: bgColor.value,
  fit: fit.value,
  imageUrl: bgImageUrl.value,
  videoUrl: bgVideoUrl.value,
}));

/* ───────── 画布背景色（工具条「画面比率」右边那一格）─────────
 * 写的是 video_sync.background_mode / custom_background，和绿幕窗口同一个真源（/wall 每轮
 * wall_state 都读它）：透明 = 窗口不铺底（OBS 等外部采集按透明出）；纯色 = 画布与窗口都刷
 * 这个色。下拉只列最常用的黑 / 白 / 绿，任意色走旁边那颗取色器（点它就切到纯色）。
 * 「图片 / 视频背景」只在配置里本来就有的时候才列出来，选中只切回那种类型、不传文件。 */
const BG_COLORS = [
  { value: '#000000', label: '黑色' },
  { value: '#FFFFFF', label: '白色' },
  { value: '#00FF00', label: '绿色（绿幕）' },
];
const bgHasImage = computed(() => !!bgImageKey.value);
const bgHasVideo = computed(() => !!bgVideoKey.value);
/* 下拉当前值：透明 / 某个预设色 / custom（非预设的十六进制）/ 图片 / 视频 */
const bgSelectValue = computed(() => {
  if (bgMode.value === 'image') return 'image';
  if (bgMode.value === 'video') return 'video';
  if (bgMode.value !== 'color') return 'transparent';
  const hex = bgColor.value.toUpperCase();
  return BG_COLORS.some((x) => x.value === hex) ? hex : 'custom';
});
async function onBgSelect(value) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const v = String(value || '');
  if (v === 'image' || v === 'video') {
    setPath(state.cfg, 'video_sync.background_mode', v);
    touch();
    await flushSave();
    return;
  }
  if (v === 'transparent') {
    setPath(state.cfg, 'video_sync.background_mode', 'transparent');
    touch();
    await flushSave();
    toast('画布背景：透明（绿幕窗口不铺底色，外部采集按透明出）', 'ok');
    return;
  }
  /* 「自定义颜色」只在当前色不是预设色时出现，本身不用切什么（取色走旁边那颗色块） */
  if (v === 'custom') return;
  const hex = v.toUpperCase();
  if (!/^#[0-9A-F]{6}$/.test(hex)) return;
  setPath(state.cfg, 'video_sync.background_mode', 'color');
  setPath(state.cfg, 'video_sync.custom_background', hex);
  touch();
  await flushSave();
  const hit = BG_COLORS.find((x) => x.value === hex);
  toast('画布背景：' + (hit ? hit.label : hex), 'ok');
}
/* 取色器拖动时 @input 会连着来：只标脏（700ms 防抖落盘），别每个色号都发一次 PUT */
function onBgColor(ev) {
  if (editBlocked()) return;
  const hex = String((ev && ev.target && ev.target.value) || '').toUpperCase();
  if (!/^#[0-9A-F]{6}$/.test(hex)) return;
  setPath(state.cfg, 'video_sync.background_mode', 'color');
  setPath(state.cfg, 'video_sync.custom_background', hex);
  touch();
}

/* ───────── 场景 / 素材 ───────── */
function persist() {
  touch();
}

function onMaterial(id) {
  selectedId.value = String(id || '');
}
function onMaterialMenu(id, ev) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  openMenu(id, ev);
}

/* ───────── 素材行右侧的动作：播放/停止（视频）、隐藏、锁定 ─────────
 * hidden / locked 是图层字段（落 cfg，刷新还在）；playing 只是运行状态，不写配置。 */
const playing = reactive({});
function layerById(id) {
  return layers.value.find((l) => l.id === id) || null;
}
function onMaterialPlay(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layerById(id);
  if (!l) return;
  if (l.hidden) {
    toast('这个素材被隐藏了，先点眼睛显示出来再播放', 'warn');
    return;
  }
  playing[id] = !playing[id];
}
function onMediaEnded(id) {
  playing[id] = false;
}
function onMaterialHide(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layerById(id);
  if (!l) return;
  l.hidden = !l.hidden;
  if (l.hidden) playing[id] = false;
  touch();
  toast(l.hidden ? '已隐藏：' + (l.name || '素材') : '已显示：' + (l.name || '素材'), 'ok');
}
function onMaterialLock(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const l = layerById(id);
  if (!l) return;
  l.locked = !l.locked;
  touch();
  toast(l.locked ? '已锁定（拖不动、删不掉）：' + (l.name || '素材') : '已解锁：' + (l.name || '素材'), 'ok');
}

function addLayer(spec) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (!spec || !spec.type) return;
  const layer = newLayer(spec.type, {
    name: spec.name || spec.text || LAYER_LABEL[spec.type],
    src: spec.src || '',
    text: spec.text || '',
    z: topZ(scene.value.layers) + 1,
    fit: fit.value === 'cover' ? 'cover' : 'contain',
    /* 画面捕捉（2026-12）：全屏 / 窗口图层要记住抓的是哪一路，绿幕窗口只读得到配置 */
    captureMode: spec.captureMode,
    captureDisplay: spec.captureDisplay,
    captureId: spec.captureId,
    captureName: spec.captureName,
    /* 实时区域捕捉的选区（2026-12）：漏传这个，区域图层会被收敛成「全屏」——
       用户看到的就是「点了完成，直播间显示整块屏幕」。 */
    captureRect: spec.captureRect,
  });
  scene.value.layers.push(layer);
  selectedId.value = layer.id;
  persist();
  /* 加素材这一类「结构变化」立刻落盘，不等 700ms 防抖：绿幕窗口靠 config_updated 才会
     把新图层画上去（数字人素材还要据此去连会话），防抖等于让直播窗口白等一拍
     （2026-12 用户：「直播间添加数字人，要等几秒才显示」）。 */
  saveNow();
  toast('已加到画布：' + layerSummary(layer), 'ok');
}

/* 添加素材 › 数字人（2026-12 用户：「添加素材弹窗，增加一个数字人」）。
 * 数字人的实时画面只有 /wall 窗口里有，所以画布上这一层就是个「取景框」：摆在哪、多大、铺满还是完整，
 * 上播时 /wall 直接按这层的框把数字人放上去（不再用绿幕窗口里拖出来的视频位置）。画布上只留一个。 */
function addAvatar() {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const exists = scene.value.layers.find((l) => l.type === 'avatar' && !l.hidden);
  if (exists) {
    selectedId.value = exists.id;
    toast('画布上已经有一个数字人素材了：只能放一个，已经帮你选中它', 'warn');
    return;
  }
  addLayer({ type: 'avatar', name: '数字人' });
  /* 数字人首帧要等 WebRTC 建连：窗口先在后台连上，点「直播窗口」就是即时画面 */
  prewarmWall();
}

function removeLayer(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const i = scene.value.layers.findIndex((l) => l.id === id);
  if (i < 0) return;
  if (scene.value.layers[i].locked) {
    toast('这个素材锁着呢，先解锁再删', 'warn');
    return;
  }
  const gone = scene.value.layers[i];
  delete playing[id];
  scene.value.layers.splice(i, 1);
  if (selectedId.value === id) selectedId.value = '';
  persist();
  saveNow();   /* 同 addLayer：结构变化立刻落盘，直播窗口马上跟着变 */
  toast('已从画布移除：' + layerSummary(gone), 'ok');
}

async function clearAll() {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (!scene.value.layers.length) {
    toast('画布上还没有素材', 'warn');
    return;
  }
  const ok = await modal({
    title: '清空画布',
    text: '会把画布上的 ' + scene.value.layers.length + ' 个素材全部移除（背景不动）。素材文件本身不删，随时能从素材库再加回来。',
    okText: '清空画布',
  });
  if (!ok) return;
  scene.value.layers = [];
  selectedId.value = '';
  persist();
  toast('画布已清空', 'ok');
}

/* ───────── 浮动工具条：适应 / 铺满 / 对齐 / 层级 / 撤销 ───────── */
const undoStack = ref([]);
const UNDO_MAX = 40;
const pendingUndo = ref(false);
let burst = '';
let burstTimer = 0;
let restoring = false;

function layerSnapshot() {
  return JSON.stringify(scene.value.layers || []);
}
function commitBurst() {
  if (burstTimer) {
    clearTimeout(burstTimer);
    burstTimer = 0;
  }
  if (!burst) return;
  undoStack.value.push(burst);
  if (undoStack.value.length > UNDO_MAX) undoStack.value.shift();
  burst = '';
  pendingUndo.value = false;
}
watch(layerSnapshot, (val, old) => {
  if (restoring) return;
  if (val === old) return;
  if (!burst) burst = old;
  pendingUndo.value = true;
  if (burstTimer) clearTimeout(burstTimer);
  burstTimer = setTimeout(commitBurst, 150);
});
const canUndo = computed(() => pendingUndo.value || undoStack.value.length > 0);

function undo() {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  commitBurst();
  const prev = undoStack.value.pop();
  if (!prev) {
    toast('没有可撤销的操作', 'warn');
    return;
  }
  restoring = true;
  scene.value.layers = JSON.parse(prev);
  if (!scene.value.layers.some((l) => l.id === selectedId.value)) selectedId.value = '';
  persist();
  Promise.resolve().then(() => { restoring = false; });
  toast('已撤销上一步编排', 'ok');
}

/* ───────── 多场景（2026-12 用户：「原来直播间是多场景，后来去掉了。现在再加回来」） ─────────
 * 切场景 = 把顶层 name / ratio / layers 换成目标那张（lib/scenes.js 的 switchScene），
 * 绿幕窗口下一轮轮询就画新场景。撤销栈只记「当前场景的素材」，所以换场景要清空它；
 * 换场景本身不是一次编排操作，用 restoring 挡住那个 watch，别让它压进撤销栈。 */
function resetStageSelection() {
  selectedId.value = '';
  undoStack.value = [];
  pendingUndo.value = false;
  burst = '';
  if (burstTimer) {
    clearTimeout(burstTimer);
    burstTimer = 0;
  }
}
/* 切 / 增 / 删 / 改名都要**立刻落盘**：深 watch 的 700ms 抖动能省，但切场景要马上上播 */
function persistScene() {
  /* 记一笔「本机刚动过场景」：PUT 落盘到后端下一轮轮询刷新状态之间有几百毫秒，
   * 这中间 WS 推来的 canvasScene 还是旧场景，readWallState 不能照着它把界面改回去 */
  sceneIntentAt = Date.now();
  sceneIntentId = (activeScene.value && activeScene.value.id) || '';
  sceneRepush = 0;
  try {
    saveNow();
  } catch (e) {
    /* 配置还没加载好就算了，等自动保存 */
  }
}
function guardSceneChange(fn) {
  restoring = true;
  try {
    fn();
  } finally {
    Promise.resolve().then(() => {
      restoring = false;
    });
  }
}
function onSceneSwitch(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (!switchScene(id)) return; // 点的就是当前这张，不用动
  guardSceneChange(resetStageSelection);
  persistScene();
}
/* 新建场景（2026-12-04 用户（截图圈住场景标题行的「＋ 新建」）：「场景上的新建按钮打开，不要隐藏了」）：
 * 建一张空场景并**直接切过去**——主播点它就是要在上面摆素材，不切过去等于白建。
 * 插在当前场景后面、名字取不重复的「场景X」（lib/scenes.js 的 addScene 负责），满 SCENE_MAX 张就提示。 */
function onSceneAdd() {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  let newId = '';
  guardSceneChange(() => {
    newId = addScene();
    if (!newId) return;
    switchScene(newId);
    resetStageSelection();
  });
  if (!newId) {
    toast('场景最多 ' + SCENE_MAX + ' 个', 'warn');
    return;
  }
  persistScene();
  const one = ((activeScene.value && activeScene.value.scenes) || []).find((s) => s.id === newId);
  toast('已新建「' + ((one && one.name) || '场景') + '」', 'ok');
}
/* 复制场景（2026-12 用户：「场景模板 / 场景复制」）：素材连同效果一起复制一份，改改就能用。
 * 复制出来**不自动切过去**——手一抖连点两下不至于把正在播的画面换掉，切不切由主播自己点。 */
function onSceneCopy(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const newId = duplicateScene(id);
  if (!newId) {
    toast('场景最多 ' + SCENE_MAX + ' 个', 'warn');
    return;
  }
  persistScene();
  const one = ((activeScene.value && activeScene.value.scenes) || []).find((s) => s.id === newId);
  toast('已复制为「' + ((one && one.name) || '场景') + '」', 'ok');
}
function onSceneRename(id, name) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (!renameScene(id, name)) return;
  persistScene();
}
async function onSceneDelete(id) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  const doc = activeScene.value;
  const list = (doc && doc.scenes) || [];
  const target = list.find((s) => s.id === id);
  if (!target) return;
  if (list.length <= 1) {
    toast('至少要留一个场景', 'warn');
    return;
  }
  if ((target.layers || []).length) {
    const ok = await modal({
      title: '删除场景',
      text: '「' + target.name + '」上有 ' + target.layers.length + ' 个素材，删了场景就一起没了（素材文件本身不删，随时能从素材库再加回来）。',
      okText: '删除场景',
    });
    if (!ok) return;
  }
  const wasActive = id === doc.activeId;
  let done = false;
  guardSceneChange(() => {
    done = delScene(id);
    if (done && wasActive) resetStageSelection();
  });
  if (!done) return;
  persistScene();
  toast(wasActive ? '已删除场景，切到「' + scene.value.name + '」' : '已删除场景', 'ok');
}

function round2(v) {
  return Math.round(v * 100) / 100;
}
function scaleCenter(l, factor) {
  const f = Number(factor) || 1;
  l.w = round2(Math.min(400, Math.max(1, l.w * f)));
  l.h = round2(Math.min(400, Math.max(1, l.h * f)));
  l.x = round2((100 - l.w) / 2);
  l.y = round2((100 - l.h) / 2);
}

function onTool(name) {
  /* 直播中一律不许改直播间内容（2026-12 用户：「所有直播间所有操作都不能操作」） */
  if (editBlocked()) return;
  if (name === 'undo') {
    undo();
    return;
  }
  const l = selected.value;
  if (!l) return;
  if (name === 'fit') {
    scaleCenter(l, Math.min(100 / Math.max(l.w, 1), 100 / Math.max(l.h, 1)));
  } else if (name === 'fill') {
    scaleCenter(l, Math.max(100 / Math.max(l.w, 1), 100 / Math.max(l.h, 1)));
  } else if (name === 'x:left') {
    l.x = 0;
  } else if (name === 'x:center') {
    l.x = round2((100 - l.w) / 2);
  } else if (name === 'x:right') {
    l.x = round2(100 - l.w);
  } else if (name === 'y:top') {
    l.y = 0;
  } else if (name === 'y:middle') {
    l.y = round2((100 - l.h) / 2);
  } else if (name === 'y:bottom') {
    l.y = round2(100 - l.h);
  } else if (name === 'rot:left' || name === 'rot:right') {
    /* 2026-12 用户：「这个工具栏增加旋转，镜像功能」。
       转 90° 时盒子按像素换宽高（turnLayerBox），这样选中框、⋯/×、缩放手柄还是贴着素材边；
       换不了尺寸（没量到画布）就只改角度，框会按新比例自己调一次（画布重算时那一套）。 */
    const deg = name === 'rot:right' ? 90 : -90;
    const f = frame.value || {};
    const box = turnLayerBox(l, f.width, f.height);
    l.rotation = normalizeRotation((Number(l.rotation) || 0) + deg);
    if (box) {
      l.w = box.w;
      l.h = box.h;
      l.x = box.x;
      l.y = box.y;
    }
  } else if (name === 'mirror') {
    l.flipX = !l.flipX;
  } else if (name === 'mirror:y') {
    l.flipY = !l.flipY;
  } else if (name === 'front') {
    l.z = Math.min(999, topZ(layers.value) + 1);
  } else if (name === 'back') {
    /* 2026-12 用户：「设置之置底后消失了」——画布背景层固定 z-index: 0，
       图层 z 一旦被压到 0 以下就藏到背景后面。置底 = 压到「其它图层里最低的 z」但不低于 1；
       同 z 时靠 scene.layers 的数组顺序分上下（先画的在下），所以再把它挪到数组最前面。 */
    const others = layers.value.filter((x) => x !== l);
    const minZ = others.length ? Math.min(...others.map((x) => Number(x.z) || 1)) : 1;
    l.z = Math.max(1, minZ);
    const arr = layers.value;
    const i = arr.indexOf(l);
    if (i > 0) { arr.splice(i, 1); arr.unshift(l); }
  } else if (name === 'remove') {
    removeLayer(l.id);
    return;
  } else {
    return;
  }
  persist();
}

function onLiveError(msg) {
  toast(msg, 'warn');
}

/* 选中的图层同步给 layerUi.id：素材列表靠它高亮，⋯ 菜单 / 设置弹窗也认它 */
watch(selectedId, (v) => { layerUi.id = String(v || ''); }, { immediate: true });

function onKeydown(ev) {
  const el = ev.target;
  const typing = el && (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || '') || el.isContentEditable);
  if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !typing && String(ev.key).toLowerCase() === 'z') {
    ev.preventDefault();
    undo();
    return;
  }
  if (ev.key !== 'Escape') return;
  if (addOpen.value) {
    addOpen.value = false;
    ev.stopPropagation();
  } else if (libOpen.value) {
    libOpen.value = false;
    ev.stopPropagation();
  }
}
/* 进「直播间」就把绿幕窗口在后台建好（数字人首帧要 1~3 秒，图片 / 视频是本地文件所以瞬时）。
 * 预热只建窗口不显示，点「直播窗口」时直接 show —— 打开就有画面。正在直播时 prewarmWall 自己会跳过。
 * 2026-12 用户：「直播间添加数字人，要等几秒才显示；直播窗口里也要等几秒」——所以**不再等画布上
 * 先有数字人素材**：数字人一启用就把窗口建起来，窗口按 wall_state.digitalWarm 先把 LiveTalking
 * 会话连上（见 backend 的 VideoSync.digital_warm）。这样往画布上摆数字人素材、或者切到有数字人的
 * 场景，直播窗口里都是现成的画面，不用再等模型预热那 2~3 秒。 */
function warmWallHost() {
  prewarmWall();
}
/* 进页面 / 回到这页都要做的事：把场景比例对齐绿幕窗口的真实尺寸（老配置里可能记着别的比例），
 * 顺便预热绿幕窗口（数字人首帧 1~3 秒，预热只建窗口不显示，点「直播窗口」直接 show）。 */
function syncLiveHost() {
  const size = wallSize();
  const key = ratioKeyFor(Number(size.width) || 720, Number(size.height) || 480);
  if (scene.value.ratio !== key) {
    scene.value.ratio = key;
    persist();
  }
  warmWallHost();
}
onMounted(() => {
  window.addEventListener('keydown', onKeydown);
  syncLiveHost();
});
/* 这页是「常驻页」（App.vue 的 PINNED_TABS）：切走不卸载、回来也不再触发 onActivated，
 * 否则里面的 /wall 预览 iframe 每次都要重新握手（用户报的「等几秒」）。所以改成盯页签自己：
 * 一切回「直播间」就补一次对齐 + 预热。 */
watch(() => state.tab, (tab) => {
  if (tab === 'digital') syncLiveHost();
});
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown);
  if (offWallCtl) { offWallCtl(); offWallCtl = null; }
});
</script>

<template>
  <div class="page active dh-page">
    <div class="dh-body">
      <LiveScenePanel
        :scenes="scenes"
        :layers="layers"
        :sel-id="selectedId"
        :playing="playing"
        :locked="liveLocked"
        @scene="onSceneSwitch"
        @scene-add="onSceneAdd"
        @scene-del="onSceneDelete"
        @scene-rename="onSceneRename"
        @scene-copy="onSceneCopy"
        @material="onMaterial"
        @menu="onMaterialMenu"
        @material-play="onMaterialPlay"
        @material-hide="onMaterialHide"
        @material-lock="onMaterialLock"
        @add-media="openAdd()"
        @blocked="onBlocked"
        @clear="clearAll"
      />

      <!-- 2026-12 用户（截图圈住顶部工具条和整块预览区）：「能不能像素材一样，增加一个容器，
           把相应内容放到这个容器内」——预览区和它上面的控件收进一张和「素材」同款的面板卡片：
           头上一行是标题「预览」+ 画面比率 / 显示比例 / 缩放滑块 / 启用视频直播，
           卡片里面是画布和底部那行说明。 -->
      <section class="dh-stage-host panel dh-preview-card">
        <!-- 顶部工具条（2026-12 用户：「把更多弹窗内容移动到主界面」）：浮层不再需要，
             全部控件平铺一行 = 画面（比率 / 缩放 / 启用视频直播）+ 打开直播窗口。
             原来的「开始播放 / 停止直播」开关、以及 2026-12-03 被圈掉的 场景转场 / 黑场 / 静音
             都已去掉，直播间锁不锁只看右上角那颗真「开始直播 / 停止直播」。 -->
        <div class="dh-top">
          <div class="dh-top-row">
            <span class="dh-preview-title">预览</span>
            <!-- 2026-12 用户：「在数字人管理界面，预览数字人是原始的数字人，没经过任何处理的，直播间
                 数字人预览的才是经过设置后的，这个要区分」——这块是合成后的直播间效果，挂「已应用设置」；
                 数字人管理那张预览挂「原始画面」，两边一眼分得清。 -->
            <span class="dh-preview-tag" title="这块是直播间合成后的效果：抠像、背景、挂件、位置缩放都算在里面。想看没处理的原画，去「数字人管理 › 数字人画面」">已应用设置</span>
            <div class="dh-top-field">
              <span class="k">画面比率</span>
              <select :value="frameValue" :disabled="liveLocked" title="绿幕窗口 / 上播画面的尺寸（画布就按这个比例画）" @change="onFrame($event.target.value)">
                <option value="">自定义（{{ frame.width }}×{{ frame.height }}）</option>
                <option v-for="x in FRAME_PRESETS" :key="x.value" :value="x.value">{{ x.label }}</option>
              </select>
            </div>
            <!-- 2026-12 用户（截图圈住预览区，箭头指在画面比率右边）：「在画布比率后加上一个
                 画布背景色 黑色、白色、透明等」。写 video_sync.background_mode /
                 custom_background——画布和最底层、绿幕窗口是同一份真源，选完窗口下一轮
                 轮询就换底色；透明 = 窗口真透明（OBS 等外部采集按透明出）。 -->
            <div class="dh-top-field">
              <span class="k">画布背景</span>
              <select
                :value="bgSelectValue"
                :disabled="liveLocked"
                title="画布 / 绿幕窗口的底色：透明（默认，窗口不铺底）/ 黑色 / 白色 / 绿色（绿幕）/ 自定义颜色；图片、视频背景只显示配置里已有的那种"
                @change="onBgSelect($event.target.value)"
              >
                <option value="transparent">透明（默认）</option>
                <option v-for="x in BG_COLORS" :key="x.value" :value="x.value">{{ x.label }}</option>
                <!-- 当前色不是黑 / 白 / 绿时才多这一项：只是如实显示「现在是个自定义色」，
                     取色仍走旁边那颗色块 -->
                <option v-if="bgSelectValue === 'custom'" value="custom">自定义颜色</option>
                <option v-if="bgHasImage" value="image">图片背景</option>
                <option v-if="bgHasVideo" value="video">视频背景</option>
              </select>
              <!-- 任意色：点色块取色，取完自动切到「纯色」背景 -->
              <input
                class="dh-bg-color"
                type="color"
                :value="bgColor"
                :disabled="liveLocked"
                title="自定义画布背景色（点色块取色；选完就是纯色背景）"
                aria-label="自定义画布背景色"
                @input="onBgColor"
              />
            </div>
            <!-- 视频素材（关键词 / 礼物触发的视频）在直播窗口里怎么摆（2026-12-05）：
                 素材视频比例和窗口对不上时，「铺满窗口」会裁掉一部分，选「完整显示」就整段都在。 -->
            <div class="dh-top-field">
              <span class="k">视频素材</span>
              <select
                :value="videoFrameValue"
                :disabled="liveLocked"
                title="关键词 / 礼物视频在直播窗口里怎么摆：铺满窗口（按窗口裁切）/ 完整显示（不裁，比例不一致就留边）/ 落在数字人框内"
                @change="onVideoFrame($event.target.value)"
              >
                <option v-for="x in VIDEO_FRAMES" :key="x.value" :value="x.value">{{ x.label }}</option>
              </select>
            </div>
            <!-- 显示比例（2026-12 用户：「去掉下拉框，仅用后面的滑块控制」）：
                 只有一个滑块，拖到最左端 = 自适应；右边小字只是读数，不带交互。 -->
            <div class="dh-top-field">
              <span class="k">显示比例</span>
              <input
                class="dh-zoom-range"
                type="range"
                :min="ZOOM_MIN"
                :max="ZOOM_MAX"
                :step="ZOOM_STEP"
                :value="zoomPct"
                :aria-label="'缩放预览画布，当前 ' + zoomReadout"
                :title="'左右拖动放大 / 缩小预览画布（' + ZOOM_MIN + '% ~ ' + ZOOM_MAX + '%）；拖到最左端 = 自适应'"
                @input="onZoomSlide"
                @change="onZoomSlide"
              />
              <span class="dh-zoom-num">{{ zoomReadout }}</span>
            </div>
            <label class="check dh-top-check" :class="{ locked: liveLocked }" title="勾选：开始直播按视频播报（数字人出画）；不勾：按语音播报。念到视频台词 / 关键词视频时也需要它">
              <input type="checkbox" :checked="videoLiveOn" :disabled="liveLocked" @change="onVideoLive" />启用视频直播
            </label>
            <!-- 2026-12 用户：「这个直播窗口是否可以有一个悬浮工具栏，控制这个直播窗口，并且在
                 直播间控制这个工具栏的隐藏显示呢？」——写 video_sync.wall_toolbar，绿幕窗口每轮
                 wall_state 读它。**故意不跟 liveLocked / editBlocked 走**：这一条的用处正是
                 「直播中发现工具栏被窗口捕获拍进了画面，当场关掉」，锁住就等于没法救场。 -->
            <label class="check dh-top-check" title="在直播窗口顶部显示一条悬浮工具栏（切场景 / 静音 / 全屏 / 刷新 / 关闭）。鼠标贴到窗口顶部才浮现，2.5 秒不动自己收回去；直播伴侣是窗口捕获，浮层会被一起拍进画面，发现漏出来了就关掉这条">
              <input type="checkbox" :checked="wallToolbarOn" @change="onWallToolbar" />直播窗口工具栏
            </label>
            <!-- 2026-12 用户（截图圈住「直播窗口工具栏」右边，写「启动消息流 / 如果启动在直播窗口
                 显示实时流和回复内容」）：勾上后直播窗口左下角浮出实时消息 + 回复面板。
                 和工具栏一样**故意不跟 liveLocked / editBlocked 走**：直播中发现被拍进画面要能当场关。 -->
            <label class="check dh-top-check" title="启动消息流：在直播窗口左下角显示实时消息和 AI / 关键词回复（直播伴侣窗口捕获会一起拍进画面）。直播中也能当场开关">
              <input type="checkbox" :checked="messageStreamOn" @change="onMessageStream" />启动消息流
            </label>
            <!-- 「开始播放 / 停止直播」开关已去掉（2026-12 用户截图划掉并要求「去掉」）：
                 直播间锁不锁只看右上角那颗真「开始直播 / 停止直播」，不再有第二套开关。 -->
            <span class="dh-top-spacer"></span>
            <!-- 2026-12-03 用户（截图圈住「黑场 / 静音 / 场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
                 两组控件连同后端命令通道（/api/video/wall/command）、转场配置一起下线。 -->
            <!-- 「显示窗口 / 隐藏窗口」2026-12-05 按用户要求搬到顶栏「开始直播」后面了：
                 那扇窗是全软件共用的，不该只长在直播间这一页。 -->
          </div>
        </div>

        <MtCanvasTools v-if="selected && !liveLocked" :has="!!selected" :can-undo="canUndo" :flip="!!(selected && selected.flipX)" :flip-y="!!(selected && selected.flipY)" @tool="onTool" />
        <MtCanvasStage
          :scene="scene"
          :selected-id="selectedId"
          :frame="frame"
          :zoom="zoom"
          :bg="stageBg"
          :playing="playing"
          :phone-online="phoneOnline"
          :live-on="!!(state.light && state.light.broadcasting)"
          :locked="liveLocked"
          @select="selectedId = $event"
          @change="persist"
          @add="openAdd()"
          @remove="removeLayer"
          @menu="onMaterialMenu"
          @play="onMaterialPlay"
          @media-ended="onMediaEnded"
          @live-error="onLiveError"
        />
      </section>
    </div>

    <MtAddMediaDialog
      :open="addOpen"
      @close="addOpen = false"
      @add="addLayer"
      @camera="addOpen = false; openCameraSettings('create')"
      @phone="addOpen = false; openPhoneSettings('create')"
      @slides="addOpen = false; openSlideSettings('create')"
      @avatar="addOpen = false; addAvatar()"
      @capture-screen="addOpen = false; openCaptureSettings('screen')"
      @capture-window="addOpen = false; openCaptureSettings('window')"
      @snip="addOpen = false; openSnip()"
      @library="addOpen = false; libTab = 'image'; libOpen = true"
    />
    <MtMediaLibrary :open="libOpen" :start-tab="libTab" @close="libOpen = false" @add="addLayer" />
    <MtLayerMenu />
    <MtLayerDialog />
    <MtCameraDialog
      :open="camOpen"
      :mode="camMode"
      :layer="camLayer"
      :scene-name="scene.name"
      @close="camOpen = false"
      @apply="onCameraApply"
    />
    <MtPhoneDialog
      :open="phoneOpen"
      :mode="phoneMode"
      :layer="phoneLayer"
      :scene-name="scene.name"
      @close="phoneOpen = false"
      @apply="onPhoneApply"
    />
    <MtSlideDialog
      :open="slideOpen"
      :mode="slideMode"
      :layer="slideLayer"
      :scene-name="scene.name"
      @close="slideOpen = false"
      @apply="onSlideApply"
    />
    <MtAvatarDialog
      :open="avatarOpen"
      :layer="avatarLayer"
      :scene-name="scene.name"
      @close="avatarOpen = false"
    />
    <MtVideoDialog
      :open="videoOpen"
      :layer="videoLayer"
      :scene-name="scene.name"
      @close="videoOpen = false"
    />
    <MtImageDialog
      :open="imageOpen"
      :layer="imageLayer"
      :scene-name="scene.name"
      @close="imageOpen = false"
    />
    <MtCaptureDialog
      :open="captureOpen"
      :mode="captureMode"
      :layer="captureLayer"
      :scene-name="scene.name"
      @close="captureOpen = false"
      @apply="onCaptureApply"
    />
    <MtSnipDialog
      :open="snipOpen"
      :scene-name="scene.name"
      @close="snipOpen = false"
      @apply="onSnipApply"
    />
  </div>
</template>

<style scoped>
.dh-page { display: flex; flex-direction: column; height: 100%; min-height: 0; gap: 10px; }
/* 2026-12 用户（截图圈住顶部工具条和整块预览区）：「能不能像素材一样，增加一个容器，把相应内容
   放到这个容器内」——原来这条工具条裸在页面顶上、预览区也直接铺在灰底上；现在两者都收进
   「预览」这张卡片（.dh-preview-card = .panel），这条就变成卡片头：标题 + 控件一行，窄了自动换行。 */
/* 卡片头一行放全部控件（2026-12 用户：「把更多弹窗内容移动到主界面」——浮层已下线）：
   画面比率 / 显示比例 + 滑块 / 启用视频直播 ··· 直播窗口。窄到放不下时整组换行。
   （场景转场 / 黑场 / 静音 / 暂停·重播·刷新窗口 都按用户圈图要求下线了） */
.dh-top {
  display: flex; align-items: center; gap: 8px 10px; flex: none; position: relative;
  padding: 0 0 10px; margin: 0 0 10px; border-bottom: 1px solid var(--border);
}
.dh-top-row { display: flex; align-items: center; gap: 8px 10px; flex-wrap: wrap; flex: 1 1 auto; min-width: 0; }
.dh-top-spacer { flex: 1 1 auto; min-width: 0; }
.dh-preview-title { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; color: var(--text); }
/* 和全局 .panel > .panel-title::before 同一条竖杠（标题不直接挨着 .panel，只能用 scoped 补一个） */
.dh-preview-title::before { content: ""; width: 3px; height: 12px; border-radius: 2px; flex: none; background: var(--accent); }
/* 「已应用设置」小标签：和数字人管理那张预览的「原始画面 · 未处理」成对，别让人把两处画面看混 */
.dh-preview-tag {
  display: inline-flex; align-items: center; flex: none;
  height: 18px; padding: 0 7px; border-radius: 999px;
  border: 1px solid var(--accent); color: var(--accent);
  background: transparent; font-size: 11px; font-weight: 500; white-space: nowrap;
}
.dh-top-field { display: flex; align-items: center; gap: 6px; min-width: 0; }
.dh-top-field .k { font-size: 11.5px; color: var(--muted); white-space: nowrap; }
.dh-top-field select { width: 128px; }
.dh-top-field select:disabled { opacity: .45; cursor: not-allowed; }
.dh-zoom-range { width: 108px; accent-color: var(--accent); cursor: pointer; }
/* 「画布背景」旁边那颗取色器：只是一块色板，别把工具条撑高（点它就是纯色背景） */
.dh-bg-color {
  width: 30px; height: 24px; padding: 0; flex: none;
  border: 1px solid var(--border); border-radius: 6px;
  background: transparent; cursor: pointer;
}
/* 滑块右侧的读数（自适应 / 75%）：只显示，不参与操作 */
.dh-zoom-num { font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; min-width: 34px; }
.dh-top-check { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--text); }
/* 直播中：整条工具条上的控件一起认输（只有显示比例滑块还能点，其余等停止直播） */
.dh-top :disabled { opacity: .45; cursor: not-allowed; }
.dh-top-check.locked { opacity: .55; }
.dh-body { display: flex; gap: 10px; flex: 1 1 auto; min-height: 0; min-width: 0; }
/* 左「素材」会先收缩，画布至少留 240px；再窄就由 .tab-body 横向滚，别把预览压成一条 */
.dh-stage-host { flex: 1 1 auto; min-width: 240px; min-height: 0; display: flex; flex-direction: column; position: relative; }
/* 预览卡片的留白比默认 .panel 小一点：里面还要放画布和底部那行，别把画面挤小 */
.dh-preview-card { padding: 12px 14px 10px; }
/* 画布工作台（2026-12 用户截图：9:16 时画布左右两条空白和画布本身一个色，看不出哪里是画面边界）：
   外面那圈铺点阵 + 内描边，画布本身加一圈亮边和外投影。只改外观，量尺寸仍由 MtCanvasStage 负责。 */
.dh-stage-host :deep(.mt-stage-scroll) {
  border-radius: 12px;
  background-image: radial-gradient(rgba(255, 255, 255, .06) 1px, transparent 1px);
  background-size: 14px 14px;
  box-shadow: inset 0 0 0 1px var(--hairline, rgba(255, 255, 255, .06));
}
.dh-stage-host :deep(.mt-canvas-board) {
  box-shadow: 0 0 0 1px rgba(255, 255, 255, .10), 0 14px 36px rgba(0, 0, 0, .45);
}
@media (max-width: 1180px) {
  .dh-top-field select { width: 132px; }
  .dh-zoom-range { width: 104px; }
}
</style>
