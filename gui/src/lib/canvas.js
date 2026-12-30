/* 我的直播间 · 画布模型（2026-12 用户：「不加场景，默认就一个场景，增加画布，能够在画布上添加素材」）
 *
 * 一张画布 = 一个场景（.name），底下若干素材图层（.layers）。素材类型：
 *   image    图片（src = 相对 data/视频 的路径，走 /api/video/wall/background 取图）
 *   video    视频（src = 相对 data/视频 的路径，走 /api/video/wall/media 取流；也允许 http(s) 外链）
 *   text     文字（内容 / 字号 / 颜色都存在图层上）
 *   audio    音频（src = 相对 data 的路径，只做「挂在画布上 + 试听」，进播报仍走播报队列）
 *   camera   摄像头（浏览器 getUserMedia，src 为空，不落盘）
 *   screen   投屏 / 画面捕捉（getDisplayMedia 抓窗口 / 屏幕，src 为空，不落盘）
 *            2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉，下面包括全屏（第2张图设置），
 *            窗口（第3张图），截屏（截取屏幕某个区域）」——全屏 / 窗口仍是这一种图层，只是多带
 *            captureMode / captureDisplay / captureId / captureName 四个字段，让「抓哪一路」可复现；
 *            截屏不走图层类型（它是静态图）：框完区域直接当图片素材上传，图层还是 image。
 *   slideshow 图像幻灯片（slides = 相对 data/视频 的图片路径数组，按轮播时间自己换张；
 *             2026-12 用户：「添加在线幻灯片素材设置」）
 *
 * 坐标一律是**画布百分比**（0~100），这样画布容器怎么缩放都不用重算，存进配置也稳。
 * 真身存在 cfg.video_sync.canvas_layout（落 livestream.db），前端改它就是改配置，700ms 防抖自动保存。
 * 这里不许 import store / http，纯数据 + URL 拼装（组件自己拿 state.cfg 传进来）。
 */
import { FONT_KEYS } from './fonts.js';
import { imagePreviewOf } from './previewCache.js';

/* 素材效果（滤镜 / 蒙版 / 入场转场）的表和算法只有一份：wall_page/fx-model.js。
   绿幕窗口引的是同一份（/wall-static/fx-model.js），所以预览与窗口不会各算各的。 */
import {
  CAMERA_FILTERS,
  MASK_GEOM,
  MASK_PRESETS,
  TRANS_PRESETS,
  clampNum,
  filterCssOf,
  maskCssOf,
  maskGeomOf,
  maskImageOf,
  maskOf,
  maskRadiiOf,
  maskStyleOf,
  transKeyOf,
} from './fxModel.js';

/* 画布比例：和抖音直播伴侣「直播设置 › 画布选择」一个口径 */
export const RATIOS = [
  { key: '16:9', label: '横屏 16:9', w: 16, h: 9 },
  { key: '9:16', label: '竖屏 9:16', w: 9, h: 16 },
  { key: '4:3', label: '横屏 4:3', w: 4, h: 3 },
  { key: '1:1', label: '方形 1:1', w: 1, h: 1 },
];

export const LAYER_LABEL = {
  image: '图片',
  video: '视频',
  text: '文字',
  audio: '音频',
  camera: '摄像头',
  screen: '投屏',
  slideshow: '幻灯片',
  avatar: '数字人',
  /* 2026-12 用户：「添加素材 → 手机摄像头」。画面在手机那头（手机浏览器扫码后推上来的
     JPEG 帧），由主服务转成 MJPEG，画布与绿幕窗口各自挂一个 <img> 拉同一个地址。 */
  phone: '手机摄像头',
};

/* 占位物（摄像头 / 投屏）不落盘，其余都有真实素材地址。
   手机摄像头不在这一组：它不走 getUserMedia（画面是服务端转发的 MJPEG），
   所以不参与「开流 / 关流」那套采集签名的逻辑。 */
export const LIVE_TYPES = ['camera', 'screen'];

/* 手机摄像头的取流地址（主服务上的 MJPEG 出口，见 src/app/phone/views.py）。
   backend 拼给绿幕窗口的 canvasLayers 用的是同一个常量。 */
export const PHONE_STREAM_PATH = '/api/phone/stream';

/* 摄像头 / 投屏的画面参数（2026-12 用户：「参考直播伴侣实现添加摄像头素材的所有功能和界面」）。
 * 全都只靠 getUserMedia 约束 + CSS filter / canvas 抠像实现——
 * 浏览器里改不了视频格式、色彩空间、色彩范围（那是 UVC 驱动层的协商结果），这三项只存档 + 如实标注。 */
export const LIVE_RESOLUTIONS = [
  { value: '0x0', w: 0, h: 0, label: '跟随设备默认' },
  { value: '640x480', w: 640, h: 480, label: '640×480' },
  { value: '1280x720', w: 1280, h: 720, label: '1280×720' },
  { value: '1920x1080', w: 1920, h: 1080, label: '1920×1080' },
  { value: '2560x1440', w: 2560, h: 1440, label: '2560×1440' },
  { value: '3840x2160', w: 3840, h: 2160, label: '3840×2160' },
];

export const LIVE_FPS = [
  { value: 0, label: '跟随设备默认' },
  { value: 15, label: '15 FPS' },
  { value: 24, label: '24 FPS' },
  { value: 30, label: '30 FPS' },
  { value: 60, label: '60 FPS' },
];

/* 图像幻灯片的转场（2026-12 用户：「添加在线幻灯片素材设置」，对照直播伴侣那张弹窗的「转场特效」下拉）。
 * cls 是画布 / 绿幕窗口里播的入场动画（和图层出现时那次转场不是一套，见 canvas.css 末尾的 mt-slide-*），
 * js 是绿幕窗口（wall.py 里那段原生 JS）用的名字，两边共用一张表保持口径一致。 */
export const SLIDE_TRANS = [
  /* 2026-12-03 用户把「素材菜单 › 转场效果」那一整张表（无 / 淡入 / 放大 / … / 闪白，19 条）
     也加进幻灯片：表直接用 TRANS_PRESETS，差异只在「动画挂在幻灯片的新图上」——
     canvas.css 补了 .mt-slide-anim.mt-tr-*、wall.css 原有 #scene .scn-tr-* 直接复用。 */
  ...TRANS_PRESETS.map((t) => ({ key: t.key, label: t.label, cls: t.cls || '', js: t.key })),
  /* 老幻灯片配置用过的两条 key，删了老配置就读不回来；放在列表末尾 */
  { key: 'slide', label: '左右滑动', cls: 'mt-slide-slide', js: 'slide' },
  { key: 'zoom', label: '放大淡入', cls: 'mt-slide-zoom', js: 'zoom' },
];

/* 素材设置里存回来的那套摄像头参数：只认这些键，脏 JSON 里多出来的东西一律丢掉 */
/* 这几样真身在 src/app/video/wall_page/fx-model.js（绿幕窗口也引同一份）。
   这里再导出一次，是为了让 MtCameraDialog / MtLayerMenu / layerMenu 这些老 importer 不用改。 */
export {
  CAMERA_FILTERS, MASK_GEOM, MASK_PRESETS, TRANS_PRESETS,
  filterCssOf, maskCssOf, maskGeomOf, maskImageOf, maskOf, maskRadiiOf, maskStyleOf, transKeyOf,
};

export const CAMERA_SETTING_KEYS = [
  'device', 'resW', 'resH', 'fps', 'videoFormat', 'colorSpace', 'colorRange',
  'filterKey', 'filterStrength',
  'qBright', 'qContrast', 'qSaturate', 'qWarm',
  'bgMode', 'bgColor', 'bgBlur', 'lensScale',
  'mirror', 'flipX', 'flipY', 'rotation',
  /* 2026-12 用户：「摄像头素材，图2是绿幕抠图 图1是高级绿幕抠图」——模式四选一 + 细节旋钮 +
     高级抠图那帧空场景参考图（keyRef 是 dataURL，整张存在图层里，跟着配置走） */
  'keyMode', 'keyDetail', 'keyRef',
  /* 抠像之后的替换背景图（素材库里的相对路径，走 /api/video/wall/background 取图） */
  'keyBgSrc', 'keyBgFit',
  'keyEnabled', 'keyColor', 'keySimilarity', 'keySmoothness', 'keyContrast',
  'keyBrightness', 'keySpill', 'keyOpacity',
];

let seq = 0;

/* 图层 / 场景 id：同一毫秒内连续 newLayer 也不会撞。
 * 导出给 scenes.js 的 duplicateScene 用：复制场景时每个图层都要换一个 id，否则两张场景
 * 里的图层 id 相同，选中 / 删除 / 播放状态会串到另一张上去。 */
export function uid(prefix = 'ly') {
  seq += 1;
  return prefix + Date.now().toString(36) + seq.toString(36);
}

/* 「相对 data」的路径 → 「相对 data/视频」：/api/media/files 给的是「视频/礼物/a.mp4」 */
function videoRel(rel) {
  const raw = String(rel || '').replace(/\\/g, '/').replace(/^\/+/, '');
  return raw.split('视频/').pop() || '';
}

export function ratioOf(key) {
  return RATIOS.find((r) => r.key === key) || RATIOS[0];
}

/* 每类素材的默认摆放。素材菜单的「位置重置」也要用它（2026-12），所以导出。 */
export const DEFAULT_BOX = {
  image: { x: 25, y: 18, w: 50, h: 56 },
  video: { x: 22, y: 16, w: 56, h: 62 },
  text: { x: 12, y: 78, w: 76, h: 14 },
  audio: { x: 6, y: 6, w: 34, h: 10 },
  camera: { x: 22, y: 12, w: 56, h: 70 },
  screen: { x: 10, y: 10, w: 80, h: 70 },
  /* 手机一般竖着架在支架上：默认给一个偏竖的框，主播再自己拖 */
  phone: { x: 30, y: 8, w: 40, h: 78 },
  slideshow: { x: 25, y: 18, w: 50, h: 56 },
  avatar: { x: 30, y: 6, w: 40, h: 80 },
};

/* 新图层：没传的字段按类型给一套能立刻看见的默认摆放 */
export function newLayer(type, extra = {}) {
  const kind = LAYER_LABEL[type] ? type : 'image';
  const box = DEFAULT_BOX[kind];
  const base = {
    id: uid(),
    type: kind,
    name: LAYER_LABEL[kind],
    src: '',
    text: '',
    x: box.x,
    y: box.y,
    w: box.w,
    h: box.h,
    opacity: 1,
    z: 1,
    fit: 'contain',
    color: '#ffffff',
    fontSize: 28,
    /* 2026-12 用户：「文字素材设置要参考上图，要有字体、字体颜色、透明度、边框颜色和边框粗细」 */
    fontFamily: 'noto',
    strokeColor: '#000000',
    strokeWidth: 0,
    muted: true,
    loop: true,
    /* 2026-12 用户：「每种素材设置的弹窗设置都不同」——视频 / 音频有自己的音量，
       摄像头能挑设备、能左右镜像（画布预览里就生效，上播窗口还没读图层） */
    volume: 100,
    device: '',
    mirror: false,
    /* 2026-12 用户：「这个工具栏增加旋转，镜像功能」——旋转只认 0 / 90 / 180 / 270 四档（不做自由角度：
       自由角度的话选中框、缩放手柄和参考线就跟素材边对不上了）。转 90° / 270° 时盒子宽高会按像素换一遍
       （见 turnLayerBox），让框始终贴着素材边；镜像分左右 / 上下两种，作用在画面本身上。 */
    rotation: 0,
    flipX: false,
    flipY: false,
    /* 2026-12 用户：「其它有隐藏、锁定」——隐藏的图层不上画布，锁定的拖不动也删不掉 */
    hidden: false,
    locked: false,
    /* 2026-12 用户：「视频素材要能绿屏抠图」——绿幕视频素材按色度抠像去掉底色。
       默认关；参数口径对齐直播伴侣那张「高级视频设置」（相似度 / 平滑度 / 对比度 / 亮度 / 溢出比 / 透明度）。 */
    /* keyMode：none 无 / chroma 绿幕 / pro 绿幕抠图(高级，靠空场景参考帧抠) / foreground 前景抠图（要人像分割，做不到）。
       base 里留空串：extra 没带 keyMode 时按 keyEnabled 回落（老配置只有 keyEnabled），见 normalizeLiveFields。 */
    keyMode: '',
    /* 细节：alpha 曲线的陡峭程度，0 最柔（头发丝留得住）到 100 最硬（边缘干净但毛边） */
    keyDetail: 0,
    keyRef: '',
    /* 抠像之后的替换背景：素材库里的图（相对 data/视频 的路径）+ 适配方式 */
    keyBgSrc: '',
    keyBgFit: 'cover',
    keyEnabled: false,
    keyColor: '#00FF00',
    keySimilarity: 400,
    keySmoothness: 400,
    keyContrast: 0,
    keyBrightness: 0,
    keySpill: 100,
    keyOpacity: 255,
    /* 2026-12 用户（数字人设置参考摄像头设置）：「能够对数字人处理，比如模糊周边」——
       抠像后把人物边缘的 alpha 做羽化（半径 = edgeBlur，0 = 不羽化）：毛边和背景过渡得更自然。
       数字人这一层自己的值优先；没设过的老配置仍按全局 video_sync.person_blur 羽化 3px。 */
    edgeBlur: 0,
    /* 2026-12 用户：「参考直播伴侣实现添加摄像头素材的所有功能和界面」——
       采集参数（分辨率 / FPS / 格式 / 色彩）真的进 getUserMedia 约束；画面效果（画质 / 美颜 / 滤镜 /
       背景 / 变焦）全用 CSS filter 与 canvas 实现，浏览器里没有别的口子。 */
    resW: 0,
    resH: 0,
    fps: 0,
    videoFormat: 'default',
    colorSpace: 'default',
    colorRange: 'default',
    filterKey: 'none',
    filterStrength: 100,
    qBright: 100,
    qContrast: 100,
    qSaturate: 100,
    qWarm: 0,
    bgMode: 'none',
    bgColor: '#00FF00',
    bgBlur: 24,
    lensScale: 100,
    /* 素材菜单里的「滤镜效果 / 蒙版 / 转场效果」：滤镜复用 filterKey / filterStrength（图片视频都认），
       蒙版是 CSS clip-path 预设，转场是素材出现时播一次的入场动画。
       replayOnLive = 视频素材「开启导播后，同步直播画面时视频重新播放」（直播伴侣设置弹窗里那一项）。 */
    maskKey: 'none',
    /* 圆形 / 椭圆的可调项（2026-12 用户：「上图圆形蒙版」）：直径 / 圆心 / 边缘羽化。
       固定 path 的几何形状（圆角 / 菱形 / 六边形 / 五角星）不读这几个值。 */
    maskSize: 100,
    maskX: 50,
    maskY: 50,
    maskFeather: 0,
    transKey: 'none',
    replayOnLive: true,
    /* 图像幻灯片（2026-12 用户：「添加在线幻灯片素材设置」）：直播伴侣那张「图像幻灯片设置」弹窗。
       slides 是「相对 data/视频」的图片路径数组（最多 60 张，图本身在素材库，配置里只存路径）；
       每张自己的标题 / 轮播秒数 / 转场 / 转场速度存在 slideItems 里（2026-12-03 用户给的表格布局），
       slides / slideInterval / slideTrans / slideSpeed 仍是「路径列表 + 第一张的参数」的兼容镜像。 */
    /* 画面捕捉（全屏 / 窗口）：empty 的 captureMode = 老的「投屏」（系统选择器，老配置照旧能播）。
       captureDisplay 是 Electron screen.getAllDisplays() 的显示器 id（0 = 没选过）；
       captureId 是 desktopCapturer 的源 id（screen:0:0 / window:12345:0，重启后会变）；
       captureName 是显示器名 / 窗口标题，源 id 失效时用它兜底找回同一路。 */
    captureMode: '',
    captureDisplay: 0,
    captureId: '',
    captureName: '',
    /* 实时区域捕捉（captureMode === 'region'）：选区在显示器里的相对坐标（0~1）。
       用相对坐标而不是像素：画布预览和绿幕窗口拿到的流分辨率可能不同（DPI / 缩放），
       各自按 videoWidth/videoHeight 还原，两边裁出来是同一块。 */
    captureRect: null,
    slides: [],
    slideItems: [],
    slideMode: 'auto',
    /* 每张默认停 5 秒：2026-12-03 用户报「一直只有一张图」——旧默认 60 秒/张，
       7 张要 7 分钟才轮一圈，看着就像没在播。老配置的 60 由 scenes.js 的一次性迁移改成 5。 */
    slideInterval: 5,
    slideTrans: 'fade',
    slideSpeed: 500,
    slideLoop: true,
  };
  const out = Object.assign(base, extra);
  /* 数字人这一层默认开绿幕抠图（2026-12 用户：「添加数字人素材也要像图2，增加绿屏抠图功能」）：
     服务商的实时流默认是绿底，不抠会整块盖住画布；实景 / 自带透明底的形象在设置里切「无」即可。 */
  if (out.type === 'avatar' && extra.keyEnabled === undefined) out.keyEnabled = true;
  /* 关键字段一律再过一遍范围，脏配置（手改 / 老版本）不能把画布撑出屏幕 */
  out.x = clampNum(out.x, -20, 100, box.x);
  out.y = clampNum(out.y, -20, 100, box.y);
  out.w = clampNum(out.w, 2, 140, box.w);
  out.h = clampNum(out.h, 2, 140, box.h);
  out.opacity = clampNum(out.opacity, 0.1, 1, 1);
  out.z = clampNum(out.z, 1, 999, 1);
  out.fontSize = clampNum(out.fontSize, 10, 96, 28);
  out.fontFamily = FONT_KEYS.includes(String(out.fontFamily || '')) ? String(out.fontFamily) : 'noto';
  out.strokeColor = /^#[0-9a-fA-F]{6}$/.test(String(out.strokeColor || '')) ? String(out.strokeColor).toUpperCase() : '#000000';
  out.strokeWidth = Math.round(clampNum(out.strokeWidth, 0, 16, 0));
  out.fit = out.fit === 'cover' ? 'cover' : 'contain';
  out.volume = Math.round(clampNum(out.volume, 0, 100, 100));
  out.device = typeof out.device === 'string' ? out.device.slice(0, 200) : '';
  out.mirror = !!out.mirror;
  out.rotation = normalizeRotation(out.rotation);
  out.flipX = !!out.flipX;
  out.flipY = !!out.flipY;
  out.hidden = !!out.hidden;
  out.locked = !!out.locked;
  out.keyEnabled = !!out.keyEnabled;
  out.keyColor = /^#[0-9a-fA-F]{6}$/.test(String(out.keyColor || '')) ? String(out.keyColor).toUpperCase() : '#00FF00';
  out.keySimilarity = Math.round(clampNum(out.keySimilarity, 0, 1000, 400));
  out.keySmoothness = Math.round(clampNum(out.keySmoothness, 0, 1000, 80));
  out.keyContrast = Math.round(clampNum(out.keyContrast, -100, 100, 0));
  out.keyBrightness = Math.round(clampNum(out.keyBrightness, -100, 100, 0));
  out.keySpill = Math.round(clampNum(out.keySpill, 0, 200, 100));
  /* 透明度：0 当「没设过」处理（0 会让整条素材完全看不见，那是图层不透明度该管的事） */
  /* 透明度 0 会让整条素材完全看不见（看起来像「抠图抠没了」），统一兜成 255（不透明） */
  out.keyOpacity = Math.round(clampNum(out.keyOpacity, 0, 255, 255)) || 255;
  /* 人物周边模糊：0 = 不羽化，1~12 是羽化半径（窗口里 featherAlpha 的盒式模糊半径） */
  out.edgeBlur = Math.round(clampNum(out.edgeBlur, 0, 12, 0));
  out.replayOnLive = out.replayOnLive !== false;
  normalizeLiveFields(out);
  out.name = String(out.name || LAYER_LABEL[kind]).slice(0, 60);
  return out;
}

/* 摄像头 / 投屏那套采集与画面参数的范围校验：newLayer 与「摄像头设置」弹窗写回时共用一套口径，
 * 免得弹窗里存进去的值绕过校验（脏配置不能把画布搞花）。就地改，返回同一个对象。 */
export function normalizeLiveFields(out) {
  if (!out || typeof out !== 'object') return out;
  out.resW = Math.round(clampNum(out.resW, 0, 7680, 0));
  out.resH = Math.round(clampNum(out.resH, 0, 4320, 0));
  /* 分辨率要成对：只有一边等于没设，交回设备自己协商 */
  if (!out.resW || !out.resH) {
    out.resW = 0;
    out.resH = 0;
  }
  out.fps = Math.round(clampNum(out.fps, 0, 120, 0));
  /* 这三个浏览器改不了（UVC 驱动层协商），只存档，选项里也如实标出来 */
  ['videoFormat', 'colorSpace', 'colorRange'].forEach((k) => {
    out[k] = typeof out[k] === 'string' && out[k] ? out[k].slice(0, 20) : 'default';
  });
  out.filterKey = CAMERA_FILTERS.some((f) => f.key === out.filterKey) ? out.filterKey : 'none';
  out.filterStrength = Math.round(clampNum(out.filterStrength, 0, 100, 100));
  /* 素材菜单的三项：蒙版 / 转场只认预设表里的 key（脏配置不认就退回「无」） */
  out.maskKey = MASK_PRESETS.some((m) => m.key === out.maskKey) ? out.maskKey : 'none';
  /* 圆形 / 椭圆的几何：范围和 fx-model 的 MASK_GEOM 是同一份，脏配置别把蒙版算到框外面去 */
  Object.keys(MASK_GEOM).forEach((k) => {
    const g = MASK_GEOM[k];
    out[g.key] = Math.round(clampNum(out[g.key], g.min, g.max, g.dft));
  });
  out.transKey = TRANS_PRESETS.some((t) => t.key === out.transKey) ? out.transKey : 'none';
  out.qBright = Math.round(clampNum(out.qBright, 40, 200, 100));
  out.qContrast = Math.round(clampNum(out.qContrast, 40, 200, 100));
  out.qSaturate = Math.round(clampNum(out.qSaturate, 0, 200, 100));
  out.qWarm = Math.round(clampNum(out.qWarm, -100, 100, 0));
  out.bgMode = ['none', 'color', 'blur'].includes(out.bgMode) ? out.bgMode : 'none';
  out.bgColor = /^#[0-9a-fA-F]{6}$/.test(String(out.bgColor || '')) ? String(out.bgColor).toUpperCase() : '#00FF00';
  out.bgBlur = Math.round(clampNum(out.bgBlur, 0, 60, 24));
  out.lensScale = Math.round(clampNum(out.lensScale, 100, 300, 100));
  /* 绿幕：界面上能选的只有 无 / 绿幕抠图 / 绿幕抠图(高级) 三种。
     前景抠图（不挂绿幕直接把人和背景分开）要人像分割，浏览器没有，界面上置灰；配置里写了也按「无」处理。
     keyEnabled 与 keyMode 是同一件事的两种写法：老配置只有 keyEnabled，按绿幕处理。 */
  if (!['none', 'chroma', 'pro', 'foreground'].includes(out.keyMode)) {
    out.keyMode = out.keyEnabled ? 'chroma' : 'none';
  }
  if (out.keyMode === 'foreground') out.keyMode = 'none';
  out.keyEnabled = out.keyMode !== 'none';
  out.keyDetail = Math.round(clampNum(out.keyDetail, 0, 100, 0));
  /* 空场景参考帧：只认 dataURL，且别把配置撑爆（160 宽的 JPEG 一般几十 KB，给到 400KB 上限） */
  out.keyRef = typeof out.keyRef === 'string' && /^data:image\//.test(out.keyRef) && out.keyRef.length <= 400000
    ? out.keyRef : '';
  /* 替换背景图：只存「相对 data/视频」的路径（图本身在素材库里，配置不会被撑大）。
     去掉前导斜杠、拒绝 .. 上跳，长度给到 300 足够；路径不合法就当没选。 */
  out.keyBgSrc = (() => {
    const raw = String(out.keyBgSrc == null ? '' : out.keyBgSrc).replace(/\\/g, '/').trim().replace(/^\/+/, '');
    if (!raw || raw.length > 300 || raw.split('/').includes('..')) return '';
    return raw;
  })();
  out.keyBgFit = out.keyBgFit === 'contain' ? 'contain' : 'cover';
  normalizeCaptureFields(out);
  normalizeSlideFields(out);
  return out;
}

/* 图像幻灯片的字段校验（newLayer 与「图像幻灯片设置」弹窗写回共用一套口径）：
 * 路径只存「相对 data/视频」的那种，去掉前导斜杠、拒绝 .. 上跳、最多 60 张，脏值一律丢掉。
 * 图本身永远在素材库里（data/视频 下），配置里只有路径，所以老配置 / 手改都撑不大。 */
export const MAX_SLIDES = 60;
/* 直播伴侣的限制：单张不超过 10MB（太大会拖慢上传与轮播，界面上也照它写） */
export const SLIDE_MAX_BYTES = 10 * 1024 * 1024;

/* 「添加图片」时没填标题就用文件名（去掉目录与扩展名） */
export function slideTitleOf(src) {
  const path = String(src || '').replace(/\\/g, '/');
  const base = path.slice(path.lastIndexOf('/') + 1);
  const dot = base.lastIndexOf('.');
  return (dot > 0 ? base.slice(0, dot) : base).slice(0, 40);
}

export function normalizeSlideFields(out) {
  if (!out || typeof out !== 'object') return out;
  const baseInterval = Math.round(clampNum(out.slideInterval, 1, 600, 5));
  const baseTrans = SLIDE_TRANS.some((t) => t.key === out.slideTrans) ? out.slideTrans : 'fade';
  const baseSpeed = Math.round(clampNum(out.slideSpeed, 0, 3000, 500));
  const rawItems = Array.isArray(out.slideItems) ? out.slideItems : [];
  const rawSlides = Array.isArray(out.slides) ? out.slides : [];
  const source = rawItems.length ? rawItems : rawSlides.map((src) => ({ src }));
  const items = [];
  source.forEach((item) => {
    const one = typeof item === 'string' ? { src: item } : (item || {});
    const raw = String(one.src == null ? '' : one.src).replace(/\\/g, '/').trim().replace(/^\/+/, '');
    if (!raw || raw.length > 300 || raw.split('/').includes('..')) return;
    if (items.some((x) => x.src === raw)) return;
    const trans = SLIDE_TRANS.some((t) => t.key === one.trans) ? one.trans : baseTrans;
    items.push({
      src: raw,
      title: String(one.title == null ? '' : one.title).trim().slice(0, 40) || slideTitleOf(raw),
      interval: Math.round(clampNum(one.interval, 1, 600, baseInterval)),
      trans,
      speed: Math.round(clampNum(one.speed, 0, 3000, baseSpeed)),
    });
  });
  out.slideItems = items.slice(0, MAX_SLIDES);
  out.slides = out.slideItems.map((x) => x.src);
  out.slideMode = out.slideMode === 'manual' ? 'manual' : 'auto';
  const first = out.slideItems[0];
  out.slideInterval = first ? first.interval : baseInterval;
  out.slideTrans = first ? first.trans : baseTrans;
  out.slideSpeed = first ? first.speed : baseSpeed;
  out.slideLoop = out.slideLoop !== false;
  return out;
}

/* 图层 → getUserMedia 的 video 约束（摄像头设置弹窗的预览与画布共用，两处看到的必须是同一路流） */
export function cameraConstraintsOf(layer) {
  const l = layer || {};
  const video = {};
  if (typeof l.device === 'string' && l.device) video.deviceId = l.device;
  const w = Number(l.resW) || 0;
  const h = Number(l.resH) || 0;
  if (w > 0 && h > 0) {
    video.width = { ideal: w };
    video.height = { ideal: h };
  }
  const fps = Number(l.fps) || 0;
  if (fps > 0) video.frameRate = { ideal: fps };
  return video;
}

/* ───────────── 素材菜单：滤镜效果 / 蒙版 / 转场效果 ───────────── */

export function transOf(layer) {
  return TRANS_PRESETS.find((t) => t.key === (layer && layer.transKey)) || null;
}
/* 入场动画的 class：'' 表示不放 */
export function transClassOf(layer) {
  const t = transOf(layer);
  return t && t.cls ? t.cls : '';
}
/* 菜单里那三个小圆点（● = 已经设置过，和直播伴侣视频素材菜单一样） */
export function fxDotsOf(layer) {
  const l = layer || {};
  const f = CAMERA_FILTERS.some((x) => x.key === l.filterKey) && l.filterKey !== 'none';
  return {
    filter: !!f,
    /* 圆形 / 椭圆现在是按图层框现算的蒙版，不再是一段固定 css 字符串，所以看 key 而不是看字符串 */
    mask: !!maskOf(l) && l.maskKey !== 'none',
    trans: !!transClassOf(l),
  };
}

/* 图层 → 「摄像头设置」弹窗编辑用的那份设置（只挑 CAMERA_SETTING_KEYS，别把 id / 摆放带过去） */
export function cameraSettingsOf(layer) {
  const out = {};
  if (!layer) return newLayer('camera');
  Object.assign(out, newLayer(layer.type || 'camera'));
  CAMERA_SETTING_KEYS.forEach((k) => {
    if (k in layer) out[k] = layer[k];
  });
  return normalizeLiveFields(out);
}

/* 「摄像头设置」弹窗保存 → 写回图层（就地改，只碰 CAMERA_SETTING_KEYS 里的键） */
export function applyCameraSettings(layer, settings) {
  if (!layer || !settings) return layer;
  CAMERA_SETTING_KEYS.forEach((k) => {
    if (Object.prototype.hasOwnProperty.call(settings, k)) layer[k] = settings[k];
  });
  return normalizeLiveFields(layer);
}

/* ───────────── 画面捕捉（全屏 / 窗口 / 截屏，2026-12 用户：「增加一组 画面捕捉」）─────────────
 * 全屏 / 窗口是**真流**（和摄像头一样由 <video> 显示、由 getDisplayMedia 开），所以仍然走 screen 图层；
 * 截屏是静态图（框完区域直接当图片素材上传），没有自己的图层类型。
 * 「抓哪一路」必须能复现：绿幕窗口是另一个渲染进程，它只看得到配置，所以源信息落在图层上。 */
export const CAPTURE_MODES = [
  { key: 'screen', label: '全屏', icon: 'monitor', tip: '把整块屏幕当画面（可选显示器，直播画面跟着屏幕变化）' },
  { key: 'window', label: '窗口', icon: 'window', tip: '抓一个窗口当画面（浏览器 / 播放器 / 游戏窗口）' },
  { key: 'region', label: '截屏', icon: 'snip', tip: '实时抓取屏幕上的某个区域（画面跟着屏幕变，不是截图）' },
];

/* 画面捕捉字段的收敛口径（newLayer 与两个弹窗写回共用，脏配置不能把窗口搞黑）：
 *   captureMode  ''（老投屏） / 'screen'（显示器） / 'window'（窗口） / 'region'（实时区域）
 *   captureDisplay 非负整数（Electron 的显示器 id；0 = 没选过）
 *   captureId    desktopCapturer 源 id，只认 screen: / window: 前缀
 *   captureName  显示器名 / 窗口标题，只用来在源 id 失效时兜底匹配
 *   captureRect  仅 region：选区相对这块显示器的坐标（0~1），脏值退回全屏 */
export function normalizeCaptureFields(out) {
  if (!out || typeof out !== 'object') return out;
  /* 只有 screen 图层能带采集源（和 video_sync.py 的 _canvas_layers 同一个口径）：
     摄像头 / 图片 / 视频层手改出 captureMode 也要清掉，别让它进指纹或配置 */
  if (out.type && String(out.type) !== 'screen') {
    out.captureMode = '';
    out.captureDisplay = 0;
    out.captureId = '';
    out.captureName = '';
    out.captureRect = null;
    return out;
  }
  const mode = String(out.captureMode == null ? '' : out.captureMode);
  out.captureMode = mode === 'window' ? 'window'
    : (mode === 'screen' ? 'screen' : (mode === 'region' ? 'region' : ''));
  /* Electron 的 display.id 是 32 位整数，实测有 > 99999 的（用户机器上存成了 99999，
     多屏时就会抓错屏）。这里按 int32 范围收，0 仍然表示「没选过」。 */
  out.captureDisplay = Math.round(clampNum(out.captureDisplay, -2147483648, 2147483647, 0));
  const id = String(out.captureId == null ? '' : out.captureId).trim();
  out.captureId = /^(screen|window):[0-9a-zA-Z:]+$/.test(id) && id.length <= 200 ? id : '';
  out.captureName = String(out.captureName == null ? '' : out.captureName).trim().slice(0, 120);
  /* 选了窗口却没有窗口（脏配置 / 老版本写坏）：退回「没指定」，交给系统选择器，别猜 */
  if (out.captureMode === 'window' && !out.captureId && !out.captureName) out.captureMode = '';
  /* 实时区域：四个数都夹进 0~1，宽高至少 0.5%；写坏了就整块退回「全屏」，别让窗口黑屏 */
  if (out.captureMode === 'region') {
    const r = out.captureRect && typeof out.captureRect === 'object' ? out.captureRect : null;
    const fx = r ? clampNum(r.x, 0, 1, 0) : 0;
    const fy = r ? clampNum(r.y, 0, 1, 0) : 0;
    const rawW = r ? Number(r.w) : NaN;
    const rawH = r ? Number(r.h) : NaN;
    /* 宽高必须是正的；0 / 缺字段 = 没选区，退回「整块屏」，别留一条 0.5% 的细缝 */
    const fw = Number.isFinite(rawW) && rawW > 0 ? Math.min(1 - fx, Math.max(0.005, rawW)) : 0;
    const fh = Number.isFinite(rawH) && rawH > 0 ? Math.min(1 - fy, Math.max(0.005, rawH)) : 0;
    if (fw > 0 && fh > 0) {
      const round5 = (v) => Math.round(v * 100000) / 100000;
      out.captureRect = { x: round5(fx), y: round5(fy), w: round5(fw), h: round5(fh) };
    } else {
      out.captureRect = null;
      out.captureMode = 'screen';
    }
  } else {
    out.captureRect = null;
  }
  /* 选了显示器却没有 id（老配置 / 浏览器里记的 0）：保留 screen 模式，开流时按主屏走 */
  return out;
}

/* 采集指纹：变了就重开一路流（画面已经从「显示器1」换到「显示器2」时不能还挂着旧流）。
 * 空 captureMode = 老投屏：还是原来那一条 'screen'（media-source.js 与这里必须同一份口径）。 */
export function captureKeyOf(layer) {
  const l = layer || {};
  if (l.type !== 'screen') return '';
  const mode = l.captureMode === 'window' ? 'window'
    : (l.captureMode === 'screen' ? 'screen' : (l.captureMode === 'region' ? 'region' : ''));
  if (!mode) return 'screen';
  if (mode === 'window') {
    return 'screen|window|' + String(l.captureId || '') + '|' + String(l.captureName || '');
  }
  if (mode === 'region') {
    /* 选了哪块屏 + 哪一块区域：区域一变就得重开一路流（尺寸/位置都变了）；
       标注也进指纹——绿幕窗口是按 key 复用流的，标注改了不换 key 就看不到新的一笔 */
    const r = l.captureRect && typeof l.captureRect === 'object' ? l.captureRect : {};
    const q = (v) => String(Math.round(Number(v || 0) * 1000));
    return 'screen|region|' + String(Math.round(Number(l.captureDisplay) || 0))
      + '|' + q(r.x) + ',' + q(r.y) + ',' + q(r.w) + ',' + q(r.h);
  }
  return 'screen|screen|' + String(Math.round(Number(l.captureDisplay) || 0));
}

/* 画面捕捉的来源写成人话（素材行摘要 / toast / 窗口提示都用它） */
export function captureSourceLabel(layer) {
  const l = layer || {};
  if (l.captureMode === 'window') return '窗口 · ' + (l.captureName || '未命名窗口');
  if (l.captureMode === 'region') {
    return '区域 · ' + (l.captureName || ('显示器 ' + (Math.round(Number(l.captureDisplay) || 0) || 1)));
  }
  if (l.captureMode === 'screen') {
    return '全屏 · ' + (l.captureName || ('显示器 ' + (Math.round(Number(l.captureDisplay) || 0) || 1)));
  }
  /* 老「投屏」（captureMode 空）：浏览器版新加的窗口捕捉也落在这条上（没有源可记），
     名字是主播看得懂的「窗口 / 全屏」，就按名字写，别一律写「投屏」 */
  const nm = String(l.name || '');
  if (nm && nm !== '投屏') return nm + '（系统选择器）';
  return '投屏实时画面';
}

/* 空场景（没有配置时的兜底；lib/scenes.js 重建场景表时也用它） */
function blankScene(name = '场景一') {
  return { name: String(name || '场景一').slice(0, 20), ratio: '16:9', layers: [] };
}

/* 一份场景（canvas_layout 顶层，或 scenes[] 里的一条）→ 干净的场景对象（缺字段 / 脏值一律收敛，
 * 读不坏界面；raw 可以没有 id——id 只属于场景表，见 lib/scenes.js）。
 * 唯一读取口：顶层与每张非激活场景都由它规整，别在别处再写一套收敛逻辑。 */
export function readSceneObj(raw) {
  const scene = blankScene();
  if (!raw || typeof raw !== 'object') return scene;
  if (typeof raw.name === 'string' && raw.name.trim()) scene.name = raw.name.trim().slice(0, 20);
  if (RATIOS.some((r) => r.key === raw.ratio)) scene.ratio = raw.ratio;
  const list = Array.isArray(raw.layers) ? raw.layers : [];
  scene.layers = list
    .filter((l) => l && typeof l === 'object' && LAYER_LABEL[l.type])
    .slice(0, 40)
    .map((l) =>
      newLayer(l.type, {
        id: typeof l.id === 'string' && l.id ? l.id : uid(),
        name: l.name,
        src: typeof l.src === 'string' ? l.src : '',
        text: typeof l.text === 'string' ? l.text : '',
        x: l.x, y: l.y, w: l.w, h: l.h,
        opacity: l.opacity, z: l.z, fit: l.fit,
        color: typeof l.color === 'string' && l.color ? l.color : '#ffffff',
        fontSize: l.fontSize,
        fontFamily: l.fontFamily,
        strokeColor: l.strokeColor,
        strokeWidth: l.strokeWidth,
        muted: l.muted !== false,
        loop: l.loop !== false,
        volume: l.volume,
        device: l.device,
        mirror: l.mirror,
        rotation: l.rotation,
        flipX: l.flipX === true,
        flipY: l.flipY === true,
        hidden: l.hidden === true,
        locked: l.locked === true,
        keyMode: l.keyMode,
        keyDetail: l.keyDetail,
        keyRef: l.keyRef,
        /* 老配置的数字人图层没有 keyEnabled：默认按绿幕抠（以前窗口里一直这么抠），别升级后变绿底 */
        keyEnabled: l.type === 'avatar' ? l.keyEnabled !== false : l.keyEnabled === true,
        keyColor: l.keyColor,
        keySimilarity: l.keySimilarity,
        keySmoothness: l.keySmoothness,
        keyContrast: l.keyContrast,
        keyBrightness: l.keyBrightness,
        keySpill: l.keySpill,
        /* 透明度：0 会让整条素材完全看不见（看起来像「抠图抠没了」），统一按「没设过」兜成 255 */
      keyOpacity: Number(l.keyOpacity) > 0 ? Math.min(255, Number(l.keyOpacity)) : 255,
        /* 数字人这一层的「人物周边模糊」：跟着画布层走（0 = 没设过，窗口按全局 person_blur 兜底） */
        edgeBlur: l.edgeBlur,
        resW: l.resW,
        resH: l.resH,
        fps: l.fps,
        videoFormat: l.videoFormat,
        colorSpace: l.colorSpace,
        colorRange: l.colorRange,
        filterKey: l.filterKey,
        filterStrength: l.filterStrength,
        qBright: l.qBright,
        qContrast: l.qContrast,
        qSaturate: l.qSaturate,
        qWarm: l.qWarm,
        bgMode: l.bgMode,
        bgColor: l.bgColor,
        bgBlur: l.bgBlur,
        lensScale: l.lensScale,
        keyBgSrc: l.keyBgSrc,
        keyBgFit: l.keyBgFit,
        /* 画面捕捉（2026-12）：全屏 / 窗口要抓哪一路，跟着配置走（绿幕窗口只读得到配置） */
        captureMode: l.captureMode,
        captureDisplay: l.captureDisplay,
        captureId: l.captureId,
        captureName: l.captureName,
        maskKey: l.maskKey,
        maskSize: l.maskSize,
        maskX: l.maskX,
        maskY: l.maskY,
        maskFeather: l.maskFeather,
        transKey: l.transKey,
        replayOnLive: l.replayOnLive,
        slides: l.slides,
        slideItems: l.slideItems,
        slideMode: l.slideMode,
        slideInterval: l.slideInterval,
        slideTrans: l.slideTrans,
        slideSpeed: l.slideSpeed,
        slideLoop: l.slideLoop === false ? false : true,
      })
    );
  return scene;
}

/* 图层 → <img>/<video> 的 src。外链（http/https/data/blob）原样用，本机素材走后端取流接口。 */
/* 2026-12 用户（竖屏画布截图）：「直播间画面调整，比如从横屏调整为竖屏，但素材编辑的
 * 焦点及虚线应该紧靠素材边缘线」——画面比率一改，图层的百分比盒子在像素上就换了形状：
 *   盒子像素宽高比 = (w% / h%) × (画布宽 / 画布高)
 * 图片 / 视频是按 contain 缩在里面的，于是选中框、⋯/×、缩放手柄和参考线都落在素材外面那圈空框上。
 *
 * 这里按素材的真实比例把盒子的**高度**重算一遍（宽度不动、垂直中心不动），让盒子的边就是素材的边：
 *   h% = w% × (画布宽 / 画布高) / 素材宽高比
 * 返回 null = 这个素材不用动（已经贴边到 1% 以内、或者拿不到素材真实比例）。
 * 只在「画面比率变了」这一个时机动；用户自己拖右下角改大小永远不被回改。 */
export function fitLayerToAspect(layer, canvasW, canvasH, aspect) {
  const W = Number(canvasW) || 0;
  const H = Number(canvasH) || 0;
  const a = Number(aspect) || 0;
  if (!layer || W <= 0 || H <= 0 || a <= 0) return null;
  const k = W / H;
  const boxAspect = (Number(layer.w) / Math.max(0.01, Number(layer.h))) * k;
  if (Math.abs(boxAspect - a) / a < 0.01) return null;
  let w = clampNum(layer.w, 2, 140, 30);
  let h = (w * k) / a;
  if (h > 140) { h = 140; w = (h * a) / k; }
  if (w > 140) { w = 140; h = (w * k) / a; }
  if (h < 2) { h = 2; w = (h * a) / k; }
  if (w < 2) { w = 2; h = (w * k) / a; }
  const cy = Number(layer.y) + Number(layer.h) / 2;
  const round2 = (v) => Math.round(v * 100) / 100;
  return {
    w: round2(clampNum(w, 2, 140, layer.w)),
    h: round2(clampNum(h, 2, 140, layer.h)),
    y: round2(clampNum(cy - h / 2, -20, 100, layer.y)),
  };
}

/* 旋转角度收敛：只留 0 / 90 / 180 / 270（脏配置里的 45 / -90 一律归到最近的一档）。
 * 2026-12 用户：「这个工具栏增加旋转，镜像功能」。 */
export function normalizeRotation(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  const m = ((Math.round(n) % 360) + 360) % 360;
  return (Math.round(m / 90) * 90) % 360;
}

/* 转 90° 后图层盒子的新宽高（百分比）。
 * 图层坐标是画布的百分比，盒子的像素尺寸是 (w% × W, h% × H)；
 * 素材转 90° 之后它的视觉宽高就是原来的高宽，所以盒子要按像素换一遍，否则框又飘到素材外面去了：
 *   w2% = h% × H / W，h2% = w% × W / H，中心不动。
 * 返回 null = 算不了（没有画布尺寸 / 宽高异常），调用方就当只改了角度。 */
export function turnLayerBox(layer, canvasW, canvasH) {
  const W = Number(canvasW) || 0;
  const H = Number(canvasH) || 0;
  if (!layer || W <= 0 || H <= 0) return null;
  const k = W / H;
  const w = Number(layer.w) || 0;
  const h = Number(layer.h) || 0;
  if (w <= 0 || h <= 0) return null;
  const round2 = (v) => Math.round(v * 100) / 100;
  const w2 = clampNum(h / k, 2, 140, w);
  const h2 = clampNum(w * k, 2, 140, h);
  const cx = Number(layer.x) + w / 2;
  const cy = Number(layer.y) + h / 2;
  return {
    w: round2(w2),
    h: round2(h2),
    x: round2(clampNum(cx - w2 / 2, -20, 100, layer.x)),
    y: round2(clampNum(cy - h2 / 2, -20, 100, layer.y)),
  };
}

export function mediaUrl(layer) {
  const src = String((layer && layer.src) || '');
  if (!src) return '';
  if (/^(data:|blob:)/i.test(src)) return src;
  if (/^https?:/i.test(src)) {
    /* 外链视频走同源代理：跨域视频画进 canvas 会被标成「被污染」，getImageData() 抛 SecurityError，
       绿幕抠像就会静默失效（2026-12 用户：「视频设置抠图没效果」）。外链图片保持原样。 */
    return layer.type === 'video' ? '/api/video/proxy?url=' + encodeURIComponent(src) : src;
  }
  const rel = encodeURIComponent(videoRel(src));
  if (layer.type === 'image') {
    /* 2026-12-23 用户：「上传图片素材，要等一会才能在直播间显示」——本次会话上传过的图片
       直接拿选文件时留下的 blob 地址（预解码和上传并行），不等接口再取一遍；刷新后缓存为空，
       照常走服务端接口。图片幻灯片同样受益（每一张也走这里）。 */
    const local = imagePreviewOf(videoRel(src));
    if (local) return local;
    return '/api/video/wall/background?name=' + rel;
  }
  if (layer.type === 'video') return '/api/video/wall/media?name=' + rel;
  return '';
}

/* 抠像之后的替换背景图（素材库里的图片，走和图片素材同一个取图接口）。
 * 空字符串代表没选，渲染端据此决定要不要铺这块背景。 */
export function keyBgUrl(layer) {
  const rel = String((layer && layer.keyBgSrc) || '');
  if (!rel) return '';
  return mediaUrl({ type: 'image', src: rel });
}

/* ───────── 图像幻灯片 ───────── */
/* 这个图层里能用的图片路径（脏值已经由 normalizeSlideFields 清过，这里只滤空） */
export function slideList(layer) {
  const list = layer && Array.isArray(layer.slides) ? layer.slides : [];
  return list.map((x) => String(x || '')).filter(Boolean);
}

export function slideCount(layer) {
  return slideList(layer).length;
}

/* 每一张的取图 URL（和图片素材同一个接口，路径口径也一样：相对 data/视频） */
export function slideUrls(layer) {
  return slideList(layer).map((rel) => mediaUrl({ type: 'image', src: rel }));
}

/* 第 index 张的 URL（越界一律夹回范围，空列表给空串 = 画布上显示占位提示） */
export function slideUrlAt(layer, index) {
  const urls = slideUrls(layer);
  if (!urls.length) return '';
  const i = Math.max(0, Math.min(urls.length - 1, Math.round(Number(index) || 0)));
  return urls[i];
}

/* 每一张的完整参数（老配置只有 slides + 全局参数时，这里按全局参数补成逐张条目）。
   返回的是**新对象**，界面拿去改不会直接写进配置，保存时才由 normalizeSlideFields 落盘。 */
export function slideItemsOf(layer) {
  const l = layer || {};
  const interval = Math.round(clampNum(l.slideInterval, 1, 600, 5));
  const trans = SLIDE_TRANS.some((t) => t.key === l.slideTrans) ? l.slideTrans : 'fade';
  const speed = Math.round(clampNum(l.slideSpeed, 0, 3000, 500));
  const stored = Array.isArray(l.slideItems) ? l.slideItems : [];
  if (stored.length) {
    return stored.map((it) => ({
      src: String((it && it.src) || ''),
      title: String((it && it.title) || '') || slideTitleOf(it && it.src),
      interval: Math.round(clampNum(it && it.interval, 1, 600, interval)),
      trans: SLIDE_TRANS.some((t) => t.key === (it && it.trans)) ? it.trans : trans,
      speed: Math.round(clampNum(it && it.speed, 0, 3000, speed)),
    }));
  }
  return slideList(l).map((src) => ({ src, title: slideTitleOf(src), interval, trans, speed }));
}

/* 第 index 张的转场预设（界面上是下拉框，key 不认就退回淡入淡出） */
export function slideTransOf(layer, index) {
  const items = slideItemsOf(layer);
  const i = Math.max(0, Math.min(items.length - 1, Math.round(Number(index) || 0)));
  const key = items.length ? items[i].trans : (layer && layer.slideTrans);
  return SLIDE_TRANS.find((t) => t.key === key) || SLIDE_TRANS[0];
}

/* 数字人这一层走哪一路通道（canvas_layout.layers[].dhChannels = ['live_talking']）。
 * 2026-12 用户：「增加一个启用的数字人列表」，2026-12-03 又要求「这个是单选」——
 * 素材设置里是单选，恒为 1 个元素；老配置可能还留着多路，读取端按原样返回，
 * 由弹窗打开时收敛成一路（多路同屏的渲染代码保留，给历史配置兜底）。
 * 空数组 = 跟「数字人管理」里已启用的通道走（后端 dhChannels 也这么解释）。 */
export function dhChannelsOf(layer) {
  const list = Array.isArray(layer && layer.dhChannels) ? layer.dhChannels : [];
  const out = [];
  list.forEach((k) => {
    const key = String(k == null ? '' : k).trim();
    if (key && out.indexOf(key) < 0) out.push(key);
  });
  return out;
}

/* 数字人素材（2026-12 用户：「添加素材弹窗，增加一个数字人」）。
 * 画布这边拿不到数字人实时流（那在 /wall 窗口里），所以画面源复用同一套 /wall?preview=1 预览页：
 * only=dh 只显示数字人那一层，fit 跟素材自己的「铺满方式」一致。
 * 多通道时每一路一个 iframe，用 provider 指定连哪一家（wall.js 的 PREVIEW_PROVIDER 认这个参数）。
 * 真实上播时 /wall 直接按这层的框定位数字人（不再用绿幕窗口里拖出来的 view_x / view_y / view_scale）。 */
export function avatarSrcOf(layer, provider) {
  const fit = layer && layer.fit === 'cover' ? 'cover' : 'contain';
  /* layer=1：这一页的视口就是画布上那一层的框。没有数字人画面时必须是一块空矩形——
     wall 页据此把底色切成全透明（不带棋盘格 / 深色底），背景与画布素材也不会再画进来。 */
  let src = '/wall?preview=1&only=dh&layer=1&fit=' + fit;
  const key = String(provider == null ? '' : provider).trim();
  if (key) src += '&provider=' + encodeURIComponent(key);
  return src;
}

export function topZ(layers) {
  return (layers || []).reduce((m, l) => Math.max(m, Number(l.z) || 1), 0);
}

/* 图层一行摘要（素材库 / 右下角标签都能用） */
export function layerSummary(layer) {
  if (!layer) return '';
  if (layer.type === 'text') return String(layer.text || '').slice(0, 24) || '空文字';
  if (layer.type === 'slideshow') return slideCount(layer) + ' 张图片 · ' + (slideTransOf(layer).label || '淡入淡出');
  if (layer.type === 'avatar') return '数字人实时画面';
  if (layer.type === 'phone') return '手机摄像头画面';
  /* 画面捕捉（2026-12）：投屏 / 全屏 / 窗口都写清是抓的哪一路，别只写「画面捕捉实时画面」 */
  if (layer.type === 'screen') return captureSourceLabel(layer);
  if (LIVE_TYPES.includes(layer.type)) return LAYER_LABEL[layer.type] + '实时画面';
  const src = String(layer.src || '');
  return src ? src.split('/').pop() : LAYER_LABEL[layer.type];
}

