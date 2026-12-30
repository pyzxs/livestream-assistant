/**
 * 直播间画布的**多场景**数据源（2026-12 用户：「原来直播间是多场景，后来去掉了。现在再加回来」）。
 *
 * 真身只存在一处：
 *   cfg.video_sync.canvas_layout = {
 *     name, ratio, layers,                    // 当前激活场景的镜像（三处只认这三个键）
 *     activeId,                               // 激活场景的 id
 *     scenes: [{ id, name, ratio, layers }],  // 全部场景，顺序 = 左栏磁贴顺序
 *   }
 *
 * 为什么激活场景还要在顶层再镜像一份（别改成只留 scenes[]）：
 *  ① 绿幕窗口上播只读顶层：src/app/video/services/video_sync.py 的 _canvas_layers() 取的是
 *     doc["layers"]，切场景必须改顶层才会换掉上播画面；
 *  ② MtCanvasStage 直接改 props.scene.layers 里的图层对象（拖动改 x/y/w/h），必须是 cfg 的
 *     reactive 嵌套对象，不能是副本；
 *  ③ PUT /config 回包会整体换掉 state.cfg，任何独立副本都会跟丢。
 * 所以激活那一条的 layers **就是**顶层 doc.layers（同一个数组引用），切场景只换引用、不深拷贝；
 * touch() 把 name / ratio / layers 回写到激活条目，两边永远是同一份。
 *
 * 后端 PUT 是深合并（src/app/settings/views.py 的 _merge_config）：字典合并、列表整份替换，
 * 所以 scenes 只要在请求里带上，库里就是它；反过来说库里也可能留着旧版本写下的 scenes / activeId。
 * ensureScene() 只认「activeId 能在 scenes 里找到」的那一份，对不上就当没有——
 * 老版本留下的 scenes 曾经把顶层 layers 顶掉过（2026-12 用户：「添加素材后自动就没了」）。
 */
import { computed } from 'vue';
import { state } from './store.js';
import { LAYER_LABEL, readSceneObj, uid } from './canvas.js';

/* ratio 只有这四种（和 lib/canvas.js 的 RATIOS / 绿幕窗口预设一致） */
const RATIO_KEYS = ['16:9', '9:16', '4:3', '1:1'];
/* 左栏是 3 列磁贴，最多 12 个（再多就该做场景切换器了，不是这一版的事） */
export const SCENE_MAX = 12;
const CN_NUM = ['一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二'];

/* 场景 id：只求本机内唯一，不用 crypto（老 Electron 里不一定有） */
let seq = 0;
function newSceneId() {
  seq += 1;
  return 'sc' + Date.now().toString(36) + seq.toString(36) + Math.random().toString(36).slice(2, 6);
}

const isNum = (v) => typeof v === 'number' && isFinite(v);

/* 图层结构是否已经规整（缺 x/y/w/h 的老图层直接上画布会画歪） */
function layersOk(layers) {
  if (!Array.isArray(layers)) return false;
  for (const l of layers) {
    if (!l || typeof l !== 'object' || typeof l.id !== 'string' || !l.id) return false;
    if (typeof l.type !== 'string' || !LAYER_LABEL[l.type]) return false;
    if (!isNum(l.x) || !isNum(l.y) || !isNum(l.w) || !isNum(l.h)) return false;
  }
  return true;
}

/* 场景表能不能直接用：非空、id 唯一且非空、名字非空、ratio 合法、layers 是数组、activeId 能找到 */
function sceneTableOk(doc) {
  if (!Array.isArray(doc.scenes) || !doc.scenes.length) return false;
  if (typeof doc.activeId !== 'string' || !doc.activeId) return false;
  const seen = new Set();
  for (const s of doc.scenes) {
    if (!s || typeof s !== 'object' || Array.isArray(s)) return false;
    if (typeof s.id !== 'string' || !s.id || seen.has(s.id)) return false;
    seen.add(s.id);
    if (typeof s.name !== 'string' || !s.name.trim()) return false;
    if (RATIO_KEYS.indexOf(s.ratio) < 0) return false;
    if (!Array.isArray(s.layers)) return false;
  }
  return doc.scenes.some((s) => s.id === doc.activeId);
}

/* 重建场景表：把顶层现有内容当成唯一一张（老配置迁移 / 库里残留的 scenes 不可信） */
function rebuildSceneTable(doc) {
  doc.scenes = [
    {
      id: newSceneId(),
      name: typeof doc.name === 'string' && doc.name.trim() ? doc.name : '场景一',
      ratio: RATIO_KEYS.indexOf(doc.ratio) < 0 ? '16:9' : doc.ratio,
      layers: Array.isArray(doc.layers) ? doc.layers : [],
    },
  ];
  doc.activeId = doc.scenes[0].id;
}

function activeOf(doc) {
  const list = Array.isArray(doc.scenes) ? doc.scenes : [];
  return list.find((s) => s.id === doc.activeId) || null;
}

/* 名字取第一个没被占用的「场景N」（不能按「现有数量 + 1」—— 删掉中间那张后会撞名） */
function freeName(scenes) {
  const used = new Set(scenes.map((s) => String((s && s.name) || '').trim()));
  for (const n of CN_NUM) {
    const name = '场景' + n;
    if (!used.has(name)) return name;
  }
  let i = scenes.length + 1;
  while (used.has('场景' + i)) i += 1;
  return '场景' + i;
}

/* 已经做过「scenes → 顶层」迁移的 doc 对象（见 ensureScene 里的说明） */
const mirrorAdopted = new WeakSet();

/* 确保 cfg 里有一份可用的场景表。幂等：形状对就一个字节都不写，可以反复在 computed 里调。 */
export function ensureScene() {
  const cfg = state.cfg || {};
  if (!cfg.video_sync || typeof cfg.video_sync !== 'object') cfg.video_sync = {};
  let doc = cfg.video_sync.canvas_layout;
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
    doc = {};
    cfg.video_sync.canvas_layout = doc;
  }
  if (!Array.isArray(doc.layers)) doc.layers = [];
  if (!sceneTableOk(doc)) rebuildSceneTable(doc);

  const active = activeOf(doc);
  /* 顶层镜像可能是空的（很老的多场景配置只把内容放在 scenes 里）：先把激活那条提到顶层。
   * 这份迁移**每个 doc 对象只做一次**——否则用户清空素材时（clearAll 先写 doc.layers = [] 再
   * touch）会被这里用激活条目里的旧图层又捞回来，「清空」等于没清。PUT 回包会换掉 state.cfg，
   * 新对象照样能迁移一次。 */
  if (!mirrorAdopted.has(doc)) {
    mirrorAdopted.add(doc);
    if (!doc.layers.length && active.layers.length) doc.layers = active.layers;
  }
  if (typeof doc.name !== 'string' || !doc.name.trim()) doc.name = active.name || '场景一';
  if (RATIO_KEYS.indexOf(doc.ratio) < 0) doc.ratio = RATIO_KEYS.indexOf(active.ratio) >= 0 ? active.ratio : '16:9';
  /* 顶层图层结构脏（很老的配置）：过一遍 readSceneObj 收敛，和单场景时代的迁移口径一致 */
  if (!layersOk(doc.layers)) doc.layers = readSceneObj({ name: doc.name, ratio: doc.ratio, layers: doc.layers }).layers;
  /* 底下几张非激活场景的图层次要脏：等切过去时才发现缺 x/y 就晚了，这里顺手规整（只在脏时动） */
  for (const s of doc.scenes) {
    if (!layersOk(s.layers)) s.layers = readSceneObj(s).layers;
  }
  /* 数字人绿幕抠图默认开（2026-12 用户：「数字人素材在预览区显示的，背景要透明」）：
     这个开关上线前保存的 avatar 图层 keyEnabled 一律是 false，一次性打开并写 avatarKeyV1；
     之后用户在设置里切「无」不再被改回来（标记落盘后这段整段不跑）。 */
  if (doc.avatarKeyV1 !== true) {
    doc.avatarKeyV1 = true;
    const bumpKey = (list) =>
      (Array.isArray(list) ? list : []).forEach((layer) => {
        if (layer && layer.type === 'avatar' && layer.keyEnabled === false) {
          layer.keyEnabled = true;
          layer.keyMode = 'chroma';
        }
      });
    bumpKey(doc.layers);
    (Array.isArray(doc.scenes) ? doc.scenes : []).forEach((s) => bumpKey(s && s.layers));
  }
  /* 幻灯片轮播（2026-12-03 用户报「一直只有一张图」）：旧默认 60 秒/张，7 张要 7 分钟才轮一圈。
     一次性把「所有行都还是 60」的幻灯片改成 5 秒；用户改过任何一行（不是全 60）就都不动。
     和后端 settings._migrate 的 slideSecondsV1 用同一个标记，两边只生效一次。 */
  if (doc.slideSecondsV1 !== true) {
    doc.slideSecondsV1 = true;
    const bump = (list) =>
      (Array.isArray(list) ? list : []).forEach((layer) => {
        if (!layer || layer.type !== 'slideshow') return;
        const items = Array.isArray(layer.slideItems) ? layer.slideItems : [];
        if (items.length) {
          if (items.every((it) => Number(it && it.interval) === 60)) {
            items.forEach((it) => { it.interval = 5; });
            layer.slideInterval = 5;
          }
        } else if (Number(layer.slideInterval) === 60) {
          layer.slideInterval = 5;
        }
      });
    bump(doc.layers);
    (Array.isArray(doc.scenes) ? doc.scenes : []).forEach((s) => bump(s && s.layers));
  }
  /* 镜像收尾：激活条目就**是**顶层（同一份引用 / 同一个名字 / 同一个比例） */
  if (active.layers !== doc.layers) active.layers = doc.layers;
  if (active.name !== doc.name) active.name = doc.name;
  if (active.ratio !== doc.ratio) active.ratio = doc.ratio;
  return doc;
}

export const activeScene = computed(() => ensureScene());
export const sceneLayers = computed(() => (activeScene.value && activeScene.value.layers) || []);

/* 左栏磁贴用：全部场景 + 每张的素材数 + 谁在选中（只读视图，别往里写） */
export const sceneList = computed(() => {
  const doc = activeScene.value;
  const list = Array.isArray(doc.scenes) ? doc.scenes : [];
  return list.map((s) => ({
    id: s.id,
    name: s.name,
    count: Array.isArray(s.layers) ? s.layers.length : 0,
    active: s.id === doc.activeId,
  }));
});

/* 2026-12-03 用户（截图圈住「场景转场」）：「上面圈起来的去掉，后端功能也去掉」——
 * 原来这里还有 SCENE_TRANS / sceneTransOf / setSceneTrans（写 canvas_layout.transition，
 * 绿幕窗口换场时做整屏过渡）。整套下线：换场直接换，前端不再读写 transition 键。 */

/* 图层字段改了之后统一走这里：把顶层 name / ratio / layers 回写到激活条目，
 * 再浅赋值一次数组当变更点，让深 watch 的 auto-save 一定看见。 */
export function touch() {
  const doc = ensureScene();
  const active = activeOf(doc);
  doc.layers = doc.layers.slice();
  if (active) {
    active.name = doc.name;
    active.ratio = doc.ratio;
    active.layers = doc.layers;
  }
}

/* 切场景：顶层换成目标那条（只换引用，不深拷贝）。绿幕窗口下一轮轮询就画新场景。
 * 返回是否真的切了（切到当前这张时返回 false，调用方据此跳过收尾工作）。 */
export function switchScene(id) {
  const doc = ensureScene();
  if (typeof id !== 'string' || !id || id === doc.activeId) return false;
  const target = activeOf({ scenes: doc.scenes, activeId: id });
  if (!target) return false;
  doc.activeId = target.id;
  doc.name = target.name;
  doc.ratio = target.ratio;
  doc.layers = target.layers;
  touch();
  return true;
}

/* 新建一张空场景：插在当前场景后面（和直播伴侣一样，新建的空场景紧跟着当前那张）。
 * 返回新场景 id；到上限返回 ''（调用方 toast 提示）。 */
export function addScene(name) {
  const doc = ensureScene();
  if (doc.scenes.length >= SCENE_MAX) return '';
  const given = String(name || '').trim().slice(0, 20);
  const used = doc.scenes.some((s) => s.name === given);
  const scene = {
    id: newSceneId(),
    name: given && !used ? given : freeName(doc.scenes),
    ratio: doc.ratio,
    layers: [],
  };
  const at = doc.scenes.findIndex((s) => s.id === doc.activeId);
  doc.scenes.splice(at < 0 ? doc.scenes.length : at + 1, 0, scene);
  return scene.id;
}

/* 复制一张场景（2026-12 用户：「场景模板 / 场景复制」）：图层深拷贝、每个图层换新 id。
 * 为什么要换 id：两张场景里若有同样的图层 id，选中 / 删除 / 播放状态会串到另一张上去。
 * 插在源场景后面（和 addScene 一致，复制出来的就在原场景右手边）；满 12 张返回 ''。 */
export function duplicateScene(id) {
  const doc = ensureScene();
  if (!Array.isArray(doc.scenes) || doc.scenes.length >= SCENE_MAX) return '';
  const i = doc.scenes.findIndex((s) => s.id === id);
  if (i < 0) return '';
  const src = doc.scenes[i];
  const layers = (Array.isArray(src.layers) ? src.layers : []).map((l) => {
    /* JSON 深拷贝够用：图层都是纯数据（坐标 / 文本 / slides 数组 / keyRef 的 dataURL） */
    let one = {};
    try {
      one = JSON.parse(JSON.stringify(l || {}));
    } catch (e) {
      one = Object.assign({}, l);
    }
    one.id = uid('ly');
    return one;
  });
  const base = String(src.name || '场景').slice(0, 16) + ' 副本';
  const used = new Set(doc.scenes.map((s) => String((s && s.name) || '').trim()));
  let name = base;
  let n = 2;
  while (used.has(name) && n < 99) {
    name = base + n;
    n += 1;
  }
  const scene = {
    id: newSceneId(),
    name: name.slice(0, 20),
    ratio: RATIO_KEYS.indexOf(src.ratio) < 0 ? doc.ratio : src.ratio,
    layers,
  };
  doc.scenes.splice(i + 1, 0, scene);
  return scene.id;
}

/* 改名：空名字当取消（磁贴要有个能读的字），名字最长 20 字（和 blankScene 一致） */
export function renameScene(id, name) {
  const doc = ensureScene();
  const scene = (doc.scenes || []).find((s) => s.id === id);
  const next = String(name || '').trim().slice(0, 20);
  if (!scene || !next) return false;
  scene.name = next;
  if (scene.id === doc.activeId) doc.name = next;
  else touch();
  return true;
}

/* 删场景：最后一张不许删；删的是激活那张就把顶层切到相邻那张（先看左边，没有就看右边） */
export function delScene(id) {
  const doc = ensureScene();
  if (!Array.isArray(doc.scenes) || doc.scenes.length <= 1) return false;
  const i = doc.scenes.findIndex((s) => s.id === id);
  if (i < 0) return false;
  const wasActive = doc.scenes[i].id === doc.activeId;
  doc.scenes.splice(i, 1);
  if (wasActive) {
    const next = doc.scenes[Math.max(0, i - 1)];
    doc.activeId = next.id;
    doc.name = next.name;
    doc.ratio = next.ratio;
    doc.layers = next.layers;
  }
  touch();
  return true;
}

/* 从画布移除一个图层（lib/layerMenu.js 的「删除素材」用；素材文件本身不删） */
export function removeLayerById(id) {
  const doc = ensureScene();
  const i = (doc.layers || []).findIndex((l) => l.id === id);
  if (i < 0) return false;
  doc.layers.splice(i, 1);
  touch();
  return true;
}
