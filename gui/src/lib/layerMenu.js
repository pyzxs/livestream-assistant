/**
 * 素材「⋯」菜单 + 「设置」弹窗的唯一状态（2026-12 用户：「比如设置不在图2下显示，是弹出处理的」）。
 *
 * 为什么单开一个模块：素材行在左栏（MtScenePanel）、图层在画布上（MtCanvasStage）两处都要能唤起
 * 同一张菜单，而菜单本体挂在 App.vue 根下（fixed 定位，不会被画布的 overflow 裁掉）。状态只留一份，
 * 否则两处会各弹一张。组件见 components/MtLayerMenu.vue 与 components/MtLayerDialog.vue。
 *
 * 这里只管「菜单点了之后做什么」，真数据仍然是 cfg.video_sync.canvas_layout（见 lib/scenes.js）：
 * 每个动作改完都 touch()，自动保存照旧 700ms 落 livestream.db。
 */
import { reactive } from 'vue';
import {
  CAMERA_FILTERS, DEFAULT_BOX, LAYER_LABEL, MASK_PRESETS, TRANS_PRESETS,
  layerSummary, newLayer, normalizeLiveFields, topZ,
} from './canvas.js';
import { removeLayerById, sceneLayers, touch } from './scenes.js';
import { toast } from './store.js';

export const layerUi = reactive({
  menu: false,   /* 菜单开着没 */
  x: 0,          /* 菜单的视口坐标（fixed 定位） */
  y: 0,
  id: '',        /* 当前操作的素材 id */
  dlg: false,    /* 「设置」弹窗开着没 */
  rename: 0,     /* 每 +1 就让弹窗聚焦一次名称框（菜单里的「重命名」） */
  clip: null,    /* 复制出来的素材数据；null = 还没复制过 */
  cam: 0,        /* 每 +1 就打开一次「摄像头设置」弹窗（摄像头素材的「设置」走它，见 openCameraDialog） */
  phone: 0,      /* 每 +1 就打开一次「手机摄像头设置」弹窗（手机素材的「设置」走它，见 openPhoneDialog） */
  slide: 0,      /* 每 +1 就打开一次「图像幻灯片设置」弹窗（幻灯片素材的「设置」走它，见 openSlideDialog） */
  avatar: 0,     /* 每 +1 就打开一次「数字人设置」弹窗（数字人素材的「设置」走它，见 openAvatarDialog） */
  video: 0,      /* 每 +1 就打开一次「视频设置」弹窗（视频素材的「设置」走它，见 openVideoDialog） */
  image: 0,      /* 每 +1 就打开一次「图片设置」弹窗（图片素材的「设置」走它，见 openImageDialog） */
  capture: 0,    /* 每 +1 就打开一次「画面捕捉设置」弹窗（全屏 / 窗口素材的「设置」走它，见 openCaptureDialog） */
});

export function layerById(id) {
  return sceneLayers.value.find((l) => l.id === id) || null;
}

/* 「⋯」按在哪儿就把菜单开在哪儿：优先贴在按钮右下角，没有按钮矩形就用鼠标坐标 */
export function openMenu(id, ev) {
  if (!layerById(id)) return;
  const el = ev && ev.currentTarget;
  const rect = el && el.getBoundingClientRect ? el.getBoundingClientRect() : null;
  layerUi.id = id;
  layerUi.x = rect && (rect.right || rect.left) ? rect.right - 4 : Number(ev && ev.clientX) || 0;
  layerUi.y = rect && (rect.bottom || rect.top) ? rect.bottom + 4 : Number(ev && ev.clientY) || 0;
  layerUi.dlg = false;
  layerUi.menu = true;
}

export function closeMenu() {
  layerUi.menu = false;
}

export function openDialog(id) {
  if (!layerById(id)) return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = true;
}

export function closeDialog() {
  layerUi.dlg = false;
}

/* 摄像头素材的「设置」：打开的是「摄像头设置」弹窗（和「添加素材 → 摄像头」同一个组件），
 * 不是那条通用素材设置。这里只发一个自增信号，真正开窗在直播间那次 watch(layerUi.cam) 里做
 * —— 菜单挂在 App 根下，拿不到直播间页面的弹窗状态。（2026-12 用户：「摄像头素材的菜单和视频素材一样，
 * 设置弹窗即使添加摄像头时的那个弹窗」） */
export function openCameraDialog(id) {
  if (!layerById(id)) return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.cam += 1;
}

/* 手机摄像头素材的「设置」：打开的是「手机摄像头设置」弹窗（二维码 / 连接状态 / 断开），
 * 和「添加素材 → 手机摄像头」同一个组件——换手机、重扫码都从这里进。
 * 和摄像头一样只发一个自增信号，真正开窗在直播间页面的 watch(layerUi.phone) 里做。 */
export function openPhoneDialog(id) {
  const l = layerById(id);
  if (!l || l.type !== 'phone') return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.phone += 1;
}

/* 视频素材的「设置」（2026-12 用户：「视频界面设置的结构也参考摄像头设置」）：
 * 打开 MtVideoDialog（基础 / 滤镜 / 绿幕抠图 + 首帧预览），和摄像头 / 数字人走同一条路。 */
export function openVideoDialog(id) {
  const l = layerById(id);
  if (!l || l.type !== 'video') return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.video += 1;
}

/* 图片素材的「设置」（2026-12 用户：「添加图片素材，设置时要参考视频设置，也有基本设置 / 滤镜设置 /
 * 绿幕抠图」）：打开 MtImageDialog（和视频同一张壳），不再走那条通用素材设置。 */
export function openImageDialog(id) {
  const l = layerById(id);
  if (!l || l.type !== 'image') return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.image += 1;
}

/* 数字人素材的「设置」（2026-12 用户：「数字人设置要参考摄像头设置，能够对数字人处理，比如模糊周边」）：
 * 打开 MtAvatarDialog（基础 / 滤镜 / 人像处理 / 绿幕抠图四节 + 实时预览），和摄像头走同一条路——
 * 菜单只发一个自增信号，真正开窗在直播间页面的 watch(layerUi.avatar) 里做。 */
export function openAvatarDialog(id) {
  const l = layerById(id);
  if (!l || l.type !== 'avatar') return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.avatar += 1;
}

/* 画面捕捉素材（type = screen）的「设置」（2026-12 用户：「增加一组 画面捕捉」）：
 * 打开的是 MtCaptureDialog（选择屏幕 / 选择窗口），和「添加素材 › 全屏 / 窗口」同一个组件。
 * 同样是自增信号，真正开窗在直播间页面的 watch(layerUi.capture) 里做。 */
export function openCaptureDialog(id) {
  const l = layerById(id);
  if (!l || l.type !== 'screen') return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.capture += 1;
}

/* 幻灯片素材的「设置」：打开的是「图像幻灯片设置」弹窗（和「添加素材 → 图像幻灯片」同一个组件），
 * 那条通用素材设置只管名称和摆放。同样是发一个自增信号，真正开窗在直播间那次 watch(layerUi.slide) 里做。
 * （2026-12 用户：「添加在线幻灯片素材设置」） */
export function openSlideDialog(id) {
  if (!layerById(id)) return;
  layerUi.id = id;
  layerUi.menu = false;
  layerUi.dlg = false;
  layerUi.slide += 1;
}

/* 重命名：打开「设置」并让名称框自动聚焦选中。不用 window.prompt —— 打包后的窗口里会弹系统框，
 * 样式和本应用统一的弹窗对不上。 */
export function openRename(id) {
  openDialog(id);
  layerUi.rename += 1;
}

/* 位置重置：把素材放回它这一类默认的位置与大小（画布改乱了能一键救回来） */
export function resetLayer(id) {
  const layer = layerById(id);
  if (!layer) return;
  const box = DEFAULT_BOX[layer.type] || DEFAULT_BOX.image;
  layer.x = box.x;
  layer.y = box.y;
  layer.w = box.w;
  layer.h = box.h;
  touch();
  toast('已把「' + (layer.name || LAYER_LABEL[layer.type] || '素材') + '」放回默认位置', 'ok');
}

export function copyLayer(id) {
  const layer = layerById(id);
  if (!layer) return;
  /* 手机摄像头只能有一个（手机那一头只有一路流，两个框会显示同一画面，
     删的时候还会互相抢「连没连上」的状态），连复制都不给。 */
  if (layer.type === 'phone') {
    toast('手机摄像头只能放一个，不能复制', 'warn');
    return;
  }
  const data = JSON.parse(JSON.stringify(layer));
  delete data.id; /* 粘贴时由 newLayer 重新发一个 id */
  layerUi.clip = data;
  toast('已复制：' + layerSummary(layer), 'ok');
}

export function canPaste() {
  return !!(layerUi.clip && layerUi.clip.type);
}

/* 粘贴：同类型、往右下错开 2%、层级压在最上面 —— 复制出来的素材不能和原件完全重合，否则看起来「没反应」 */
export function pasteLayer() {
  if (!canPaste()) return null;
  const clip = layerUi.clip;
  const scene = sceneLayers.value;
  if (clip.type === 'phone' && scene.some((l) => l && l.type === 'phone')) {
    toast('画布上已经有一个手机摄像头了：只能放一个', 'warn');
    return null;
  }
  const box = DEFAULT_BOX[clip.type] || DEFAULT_BOX.image;
  const copy = newLayer(clip.type, {
    name: (String(clip.name || LAYER_LABEL[clip.type] || '素材').slice(0, 56)) + ' 副本',
    src: clip.src,
    text: clip.text,
    x: (clip.x === undefined ? box.x : Number(clip.x) || 0) + 2,
    y: (clip.y === undefined ? box.y : Number(clip.y) || 0) + 2,
    opacity: clip.opacity,
    z: topZ(scene) + 1,
    fit: clip.fit,
    color: clip.color,
    fontSize: clip.fontSize,
    muted: clip.muted,
    loop: clip.loop,
    /* 画面捕捉（全屏 / 窗口）：复制出来的这一份也得抓同一路，否则粘贴完就退回「投屏」 */
    captureMode: clip.captureMode,
    captureDisplay: clip.captureDisplay,
    captureId: clip.captureId,
    captureName: clip.captureName,
  });
  scene.push(copy);
  touch();
  toast('已粘贴：' + layerSummary(copy), 'ok');
  return copy;
}

/* ───────── 菜单里的「滤镜效果 / 蒙版 / 转场效果」（2026-12 用户：素材 ⋯ 菜单截图） ─────────
 * 三项都是真生效的：滤镜 → CSS filter（复用摄像头那套色调预设），蒙版 → CSS clip-path，
 * 转场 → 素材出现时播一次的入场动画。对图片 / 视频 / 摄像头开放（文字 / 音频 / 投屏没有像素可裁）。
 * 摄像头另外还有画质 / 美颜 / 绿幕 / 运镜那一整套，在「摄像头设置」弹窗里，字段不冲突。 */
export function setLayerFilter(id, key) {
  const layer = layerById(id);
  if (!layer) return;
  const hit = CAMERA_FILTERS.find((f) => f.key === key);
  layer.filterKey = hit ? hit.key : 'none';
  if (layer.filterKey !== 'none' && !(Number(layer.filterStrength) > 0)) layer.filterStrength = 100;
  touch();
  toast(hit && hit.key !== 'none' ? '已套用滤镜：' + hit.label : '已去掉滤镜', 'ok');
}

export function setLayerMask(id, key) {
  const layer = layerById(id);
  if (!layer) return;
  const hit = MASK_PRESETS.find((m) => m.key === key);
  layer.maskKey = hit ? hit.key : 'none';
  /* 圆形 / 椭圆的几何第一次套用时给一份「正圆铺满框」：老配置没有这几个键，
     不清成 0 也不会让蒙版算成一条线（取值见 fx-model 的 MASK_GEOM） */
  if (hit && hit.shape && !(Number(layer.maskSize) > 0)) layer.maskSize = 100;
  touch();
  toast(hit && hit.key !== 'none' ? '已套用蒙版：' + hit.label : '已去掉蒙版', 'ok');
}

/* 圆形 / 椭圆的三个可调项（直径 / 圆心 / 边缘羽化）。滑杆每一帧都写一次配置，
 * 700ms 防抖的自动保存会合并成一次落盘；范围校验仍走 canvas.js 的 normalizeLiveFields，
 * 免得滑杆的值绕过口径（脏值不能把蒙版算到框外面去）。 */
export function setMaskGeom(id, field, value) {
  const layer = layerById(id);
  if (!layer) return;
  const map = { size: 'maskSize', cx: 'maskX', cy: 'maskY', feather: 'maskFeather' };
  const key = map[field];
  if (!key) return;
  layer[key] = Number(value);
  normalizeLiveFields(layer);
  touch();
}

export function setLayerTrans(id, key) {
  const layer = layerById(id);
  if (!layer) return;
  const hit = TRANS_PRESETS.find((t) => t.key === key);
  layer.transKey = hit ? hit.key : 'none';
  /* 转场是「出现时播一次」：改完让画布重新挂一次这个图层的动画，能立刻看见效果 */
  touch();
  toast(hit && hit.key !== 'none' ? '已设置转场：' + hit.label : '已去掉转场', 'ok');
}

/* 层级：数字越大越靠上（和 CSS z-index 一致），与工具条的「置顶/置底」同一套口径。
 * 背景层固定 z-index: 0，所以图层 z 最低只能是 1 —— 以前「置底」写 0，素材会藏到背景后面像消失。
 * 同 z 时靠 scene.layers 的数组顺序分上下（先画的在下），置底后再把它挪到数组最前面。 */
export function raiseLayer(id, dir) {
  const layer = layerById(id);
  if (!layer) return;
  const list = sceneLayers.value;
  const others = list.filter((l) => l !== layer);
  if (dir === 'top') {
    layer.z = Math.min(999, topZ(list) + 1);
  } else if (dir === 'bottom') {
    const minZ = others.length ? Math.min(...others.map((l) => Number(l.z) || 1)) : 1;
    layer.z = Math.max(1, minZ);
    const i = list.indexOf(layer);
    if (i > 0) { list.splice(i, 1); list.unshift(layer); }
  } else {
    layer.z = Math.max(1, Math.min(999, (Number(layer.z) || 1) + (dir === -1 ? -1 : 1)));
  }
  touch();
}

/* 删除素材（只从画布移除，素材文件本身不删 —— 和画布里那个 × 的语义一致） */
export function removeLayer(id) {
  const layer = layerById(id);
  if (!layer) return false;
  const ok = removeLayerById(id);
  if (!ok) return false;
  layerUi.menu = false;
  if (layerUi.id === id) layerUi.dlg = false;
  toast('已从画布移除：' + layerSummary(layer), 'ok');
  return true;
}

export function layerLabel(layer) {
  return LAYER_LABEL[layer && layer.type] || '素材';
}
