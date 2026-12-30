/* 全局状态 + 配置落盘 + WebSocket 生命周期（界面唯一的 store）。
 *
 * 保存策略：视图 v-model 直接绑 state.cfg.xxx，installAutoSave() 的
 * deep watch 防抖 700ms 后整份 PUT /config；flushSave() 供页签切换/关键操作前强制落盘。
 *
 * 三个坑，改这里之前先看：
 *  1) cfgRev（下面叫 cfgRev）保证「PUT 在飞时又改了配置」不会被旧回包整份盖掉；
 *  2) applying 计数：把后端回包写回 state.cfg 时会让 watch 以为用户改了配置，
 *     必须在这段时间里吞掉自动保存，否则会无限回写；
 *  3) 回包口径要和请求一致：GET/PUT 都带 ?reveal=1（本机明文，局域网访问才打码）。
 */
import { reactive, watch } from 'vue';
import { api } from './http.js';

/* 整份配置的镜像：cfg 是后端 AppConfig 的 JSON，meta 里带 providers / revealed 之类 */
export const state = reactive({
  booted: false,
  tab: 'platform',
  /* 系统设置的子页签：model / tts / audio / cache / sessions（顶栏状态栏点「模型」「音色」会切过来） */
  settingsTab: 'model',
  /* 礼物管理左栏当前选中的直播源（tab 徽标按它统计，避免跟着「当前直播源」跑） */
  giftSource: 'douyin',
  cfg: {},
  meta: {},
  providers: {},
  status: {},
  /* 心跳（/status/light）：一个请求拿齐顶栏 / 绿幕窗口 / 数字人徽标要的状态。
     wall = 绿幕窗口播放状态；digital = 数字人内存快照（不打网络探测）。 */
  light: {
    queueSize: 0,
    current: '',
    broadcasting: false,
    source: { running: false },
    script: {},
    tts: {},
    video: {},
  },
  wall: {},
  digital: {},
  viewers: 0,
  online: 0,
});

/* ───────────────────────── toast ───────────────────────── */
export const toasts = reactive([]);

/* 同一条提示只占一行：短时间重复出现就累加次数、重新计时。
 * 自动保存失败之类会连着报的错因此不会再叠成一屏（主播截图里的「连续报错」）。 */
const TOAST_MAX = 3;
const TOAST_TTL = { err: 4200, warn: 3200, ok: 2400 };

const toastTimers = new Map();
let toastSeq = 0;

function dropToast(id) {
  const timer = toastTimers.get(id);
  if (timer) {
    clearTimeout(timer);
    toastTimers.delete(id);
  }
  const i = toasts.findIndex((t) => t.id === id);
  if (i >= 0) toasts.splice(i, 1);
}

function armToast(item) {
  const old = toastTimers.get(item.id);
  if (old) clearTimeout(old);
  toastTimers.set(item.id, setTimeout(() => dropToast(item.id), TOAST_TTL[item.kind] || 2400));
}

export function dismissToast(id) {
  dropToast(id);
}

/* kind: ok / warn / err（err 的停留时间长一点，方便看清原因） */
export function toast(message, kind) {
  const msg = String(message);
  const k = kind || '';
  const dup = toasts.find((t) => t.msg === msg && t.kind === k);
  if (dup) {
    dup.count += 1;
    armToast(dup);
    return dup.id;
  }
  const item = { id: ++toastSeq, msg, kind: k, count: 1 };
  toasts.push(item);
  while (toasts.length > TOAST_MAX) dropToast(toasts[0].id);
  armToast(item);
  return item.id;
}

/* ───────────────────────── 模态框 ─────────────────────────
 * modal({title, text, width, fields, okText, cancel}) -> Promise
 * 确认得到 values 对象，取消得到 null；字段渲染在 App.vue 的 modal 模板里。 */
export const modalState = reactive({
  current: null,
  values: {},
});

let modalResolve = null;

export function modal(options = {}) {
  return new Promise((resolve) => {
    const values = {};
    (options.fields || []).forEach((f) => {
      /* 勾选框默认 false，其余默认空串，除非调用方显式给了 value */
      values[f.key] = f.value === undefined ? (f.type !== 'check' && '') : f.value;
    });
    modalResolve = resolve;
    modalState.values = values;
    modalState.current = options;
  });
}

export function modalClose(values) {
  const resolve = modalResolve;
  modalResolve = null;
  modalState.current = null;
  modalState.values = {};
  if (resolve) resolve(values || null);
}

/* ───────────────────────── 事件订阅（WebSocket） ───────────────────────── */
const listeners = new Set();

/* 返回取消订阅函数；视图在 onUnmounted 里调用 */
export function onEvent(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/* ───────────────────────── 配置读写 ───────────────────────── */
/* 本机界面看真实密钥：reveal=1 只对 loopback 生效（后端按来源判断），PUT 用同一口径回包 */
const CONFIG_URL = '/config?reveal=1';
/* 保存（PUT）走 full=1：界面发的本来就是整份 config，后端按业务域整段替换。
 * 不带这个参数时后端做深合并，「界面上删掉的那一条」会被库里那一版捞回来
 * （2026-12 用户：「删除的条目又冒回来」「改完又变回旧值」）。 */
const SAVE_URL = '/config?reveal=1&full=1';

/* 保存状态镜像：底栏右侧那格「已自动保存 / 有改动待保存 / 保存中…」读它。
   note = 别的保存流程（比如播报内容的文件保存）临时借用这一格显示的文案，空串表示不占用。 */
export const saveState = reactive({
  dirty: false,
  saving: false,
  at: 0,
  note: '',
});

let saveTimer = null; // 防抖句柄
let pendingDirty = false; // 还有改动没落盘
let saving = false; // PUT 在飞
let cfgRev = 0; // 每次「用户改动」+1，回包对不上就别覆盖
let applying = 0; // 正在把回包写回 state.cfg（吞掉自动保存）
let saveAttempts = 0; // 本轮连续失败次数（成功或用户再次改动后归零）
let lastPutAt = 0; // 最近一次自己保存成功的时间：后端会因此广播 config_updated，别拿它再拉一遍配置
const SAVE_RETRY_LIMIT = 3; // 失败最多再补 3 次；再失败就等下一次改动，别无限空转

/* 回包写回 state.cfg 的那一拍（applying）不能让主播的改动凭空消失。
 * 2026-12-07 用户：「我有 2 个场景，开始播报时我选择 2，但 1 先播放了。后来我把 1 删除了，
 * 还是播放 1，重启了几次客户端才没，这个是不是设置不同步、不及时处理？」
 * 正是「上一次保存的回包刚好落地，主播这时点了场景磁贴 / 删了场景」：scheduleSave 看到
 * applying 直接 return，连 700ms 的计时器都没排；saveNow() 走的 flushSave 在同一个口子上
 * 也早退。于是这一次「切场景 / 删场景」根本没发 PUT —— 界面上换了，库里还是旧的，
 * 绿幕窗口就按库里的旧场景播，重启（重新读库）也照旧。这里改成「等 applying 结束，
 * 再判断到底是真改动还是回包写回来的同一份」再落盘。 */
let persistSkipJson = ''; // 最近一次确认已落盘的配置快照（只在延后判断时比对）
let applyingSettleTimer = 0;

function snapshotJson() {
  try {
    return JSON.stringify(state.cfg || {});
  } catch (err) {
    return '';
  }
}
function scheduleApplyingSettle() {
  if (applyingSettleTimer) return;
  applyingSettleTimer = setTimeout(() => {
    applyingSettleTimer = 0;
    if (applying) {
      scheduleApplyingSettle(); // 还在写回：再等一拍
      return;
    }
    if (!state.booted || !state.cfg) return;
    const now = snapshotJson();
    /* 和库里那份一模一样 = 这一拍只是回包写回来，不算改动：
       否则会「回包 → 再存一次 → 又回包」空转 */
    if (now && now === persistSkipJson) return;
    scheduleSave();
  }, 120);
}

/* 拉整份配置；cfgRev 对齐后再放开 watch，避免把「刚读到的配置」当成用户改动 */
export async function loadConfig() {
  const data = await api('GET', CONFIG_URL);
  applying += 1;
  cfgRev += 1;
  state.cfg = data.config || {};
  persistSkipJson = snapshotJson(); // 记下「库里那份」：延后判断时用来别的改动比
  state.meta = data.meta || {};
  state.providers = (data.meta && data.meta.providers) || {};
  state.booted = true;
  saveState.dirty = false;
  await Promise.resolve();
  setTimeout(() => {
    applying -= 1;
  }, 0);
  return data;
}

/* 立即落盘，不等 700ms 防抖：给「改完一个字段马上就要看到结果」的输入框用（数字人形象等）。
 * 先手动标脏再 flush，避免 watch 还没跑到时 flushSave 看到 pendingDirty=false 直接返回。 */
export async function saveNow() {
  if (!state.cfg) return;
  cfgRev += 1;
  pendingDirty = true;
  saveState.dirty = true;
  if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
  await flushSave();
}

/* 悄悄重载：失败不弹错（保存回包已经处理过提示了） */
export async function reloadConfigQuiet() {
  try {
    await loadConfig();
  } catch (err) {
    /* 静默 */
  }
}

/* 后端改了配置（别的窗口保存、后端切场景、礼物/关键词动作、脚本导入…）：界面跟着刷新一份。
 * 2026-12 用户：「在界面上相关设置，还不是实时生效」「过一会儿或重启才变」。以前 WS 只认
 * scene_switch，config_updated 只 fan-out 给页面，而没有任何页面拿它重新读配置——
 * 后端已经写库的改动，界面得等手动刷新或重启才看见。
 * 三条护栏：
 *   1) 本地还有没落盘的改动（applying / saving / pendingDirty）就不吃后端这份，
 *      别把主播正在敲的值盖回去；
 *   2) 自己刚保存成功（lastPutAt 1.5 秒内）不重复拉：那份回包已经写回 state.cfg 了；
 *   3) loadConfig 会 cfgRev+1 并用 applying 顶住自动保存，读回来的配置不会被当成本地改动再 PUT 一趟。 */
export async function syncConfigFromBackend() {
  if (!state.booted || !state.cfg) return false;
  if (applying || saving || pendingDirty || saveState.saving || saveState.dirty) return false;
  if (lastPutAt && Date.now() - lastPutAt < 1500) return false;
  try {
    await loadConfig();
    return true;
  } catch (err) {
    return false;
  }
}

/* 立即落盘：有改动才发请求；同一时刻只跑一个 PUT。
 * 失败只补几次（300/600/900ms 退避），不会像以前那样每 300ms 无限重试。 */
let flushAgain = false; // PUT 在飞时又要求落盘：等它结束后补一次，别把这次改动丢了
let savingPromise = null; // 正在飞的那一轮 PUT：await flushSave() 要等它，才配叫「已保存」

export async function flushSave() {
  if (!state.cfg) return;
  if (applying) {
    /* 正在把回包写回 state.cfg：saveNow() 已经标了脏，这里既不能早退到「什么也没发生」
       （那次改动会一直不落盘），也不能马上发 PUT（会跟着回包空转）——等一拍再来。 */
    if (pendingDirty) setTimeout(() => { flushSave(); }, 80);
    return;
  }
  if (saving) {
    /* 上一轮还在飞：「等它落地，再把这一轮的新改动补存一次」。
       以前这里直接 return，调用方 await 完就以为存好了，紧接着发出的请求（检测 / 试说 /
       开始监听…）后端读到的还是上一版配置——2026-12 用户：「下面都提示自动保存了，
       但没有实时生效」。要的是「await 完 = 后端已经拿到这份配置」。 */
    flushAgain = true;
    if (savingPromise) {
      try {
        await savingPromise;
      } catch (err) {
        /* 那一轮自己处理过提示，这里只负责等 */
      }
    }
    if (!flushAgain) return;          // 上面那轮把最新改动一起存走了
    flushAgain = false;
    if (!pendingDirty || saveAttempts >= SAVE_RETRY_LIMIT) return;
    return flushSave();               // 还有没落盘的改动：接着存一次
  }
  if (!pendingDirty) return;
  pendingDirty = false;
  saving = true;
  saveState.saving = true;
  saveState.dirty = false;
  const rev = cfgRev;
  savingPromise = (async () => {
    try {
      const data = await api('PUT', SAVE_URL, { config: JSON.parse(JSON.stringify(state.cfg)) });
      saveAttempts = 0;
      lastPutAt = Date.now();
      if (rev === cfgRev) {
        applying += 1;
        state.cfg = data.config || state.cfg;
        persistSkipJson = snapshotJson(); // 回包就是库里那份：这一拍不该再排一次 PUT
        saveState.at = Date.now();
        await Promise.resolve();
        setTimeout(() => {
          applying -= 1;
        }, 0);
      }
    } catch (err) {
      pendingDirty = true;
      saveAttempts += 1;
      toast('保存失败：' + err.message, 'err');
    }
  })();
  try {
    await savingPromise;
  } finally {
    savingPromise = null;
    saving = false;
    saveState.saving = false;
    saveState.dirty = pendingDirty || flushAgain;
  }
  if (flushAgain) {
    flushAgain = false;
    setTimeout(flushSave, 0);
  } else if (pendingDirty && saveAttempts < SAVE_RETRY_LIMIT) {
    setTimeout(flushSave, 300 + saveAttempts * 300);
  }
}

/* 悄悄改配置：改完**不**触发自动保存。
 * 用在「把界面上已经删掉的那条再从回包里剔一次」这种修补上——正常改配置请直接改 state.cfg。
 * 不加这个口子的话，剔一次就排一次 PUT、回包又把那条塞回来，界面会在「有 / 没有」之间反复跳
 * （老后端 PUT 走深合并且会把删掉的键捞回来，用户 2026-12 的「删了又在服务商尾部出现」）。 */
export function editConfigQuiet(mutator) {
  if (!state.cfg) return;
  applying += 1;
  try {
    mutator(state.cfg);
  } finally {
    setTimeout(() => {
      applying -= 1;
      /* 这一改是「后端已经写库了，界面跟着看」：把落盘快照对齐，
         否则延后一拍的真假改动判断会把它当成新改动、再整份 PUT 回去（白写一趟还把场景换回来） */
      if (applying === 0) persistSkipJson = snapshotJson();
    }, 0);
  }
}

/* 后端把画面切到另一场场景了（关键词 / 礼物动作里的「场景」类型，见 task_engine._switch_scene）。
 * 主播可能正停在别的页面上，界面这份 cfg 里的 canvas_layout.activeId 会过期 —— 过期了还留着的话，
 * 之后任何一次保存（改个冷却时间都算）都会把整份配置 PUT 回去，等于把刚切过去的场景又换回来。
 * 所以这里就地跟着改，用 editConfigQuiet：切换是后端点触发、后端已经写库了，界面只是跟着看。 */
function applySceneSwitch(msg) {
  const id = String((msg && msg.sceneId) || '');
  if (!id) return;
  if (!state.cfg) return;
  editConfigQuiet((cfg) => {
    const vs = cfg.video_sync && typeof cfg.video_sync === 'object' ? cfg.video_sync : null;
    const doc = vs && vs.canvas_layout;
    if (!doc || typeof doc !== 'object' || !Array.isArray(doc.scenes)) return;
    const target = doc.scenes.find((s) => s && String(s.id) === id);
    if (!target) return;
    /* 和 lib/scenes.js:switchScene 一条规矩：顶层换引用，layers 与场景表条目共用同一个列表 */
    doc.activeId = target.id;
    doc.name = target.name;
    doc.ratio = target.ratio;
    doc.layers = Array.isArray(target.layers) ? target.layers : [];
  });
}

/* 装自动保存：拿到配置（state.booted）之后才生效 */
export function installAutoSave() {
  watch(
    () => state.cfg,
    () => {
      if (!state.booted) return;
      scheduleSave();
    },
    { deep: true }
  );
}

function scheduleSave(delay = 700) {
  if (applying) {
    /* 这一拍可能正在把回包写回 state.cfg：先别丢，等 applying 结束再判断真假改动 */
    scheduleApplyingSettle();
    return;
  }
  cfgRev += 1;
  pendingDirty = true;
  saveState.dirty = true;
  if (saveTimer) {
    clearTimeout(saveTimer);
    saveTimer = null;
  }
  saveAttempts = 0;
  saveTimer = setTimeout(() => {
    saveTimer = null;
    flushSave();
  }, delay);
}

/* ───────────────────────── 运行状态 ───────────────────────── */
export async function refreshStatus() {
  try {
    const data = await api('GET', '/status');
    state.status = data || {};
    if (data && data.tasks) state.viewers = data.tasks.viewers || 0;
  } catch (err) {
    /* 状态轮询失败不打扰主播 */
  }
}

/* 心跳负载里每拍都会变的纯时间戳：比对「有没有真的变」时要忽略它们，
 * 否则每 3 秒都会被当成一次变化（ts / checkedAt / uptime 都不参与界面判断）。 */
const VOLATILE_KEYS = { ts: 1, checkedAt: 1, uptime: 1 };
const lightKeys = { light: '', wall: '', digital: '' };

function heartBeatKey(value) {
  try {
    return JSON.stringify(value, (key, val) => (VOLATILE_KEYS[key] ? undefined : val));
  } catch (err) {
    /* 循环引用 / 太深：当成「变了」，宁可多刷一次也不能把状态吞掉 */
    return '';
  }
}

/* 轻量状态轮询：返回 true = 本地服务有应答，
 * false = 连不上。顶栏的「本地服务」健康点直接用它的结果，不再单独轮询 /health；
 * /health 只留给 Electron 外壳（启动 / 重启判断）和 install.py 的打包冒烟。 */
export async function refreshLight() {
  try {
    const data = await api('GET', '/status/light');
    if (!data) return true;
    /* 老后端没有 wall / digital 两段：把它们留空，别让读取方拿到 undefined */
    const { wall, digital, ...light } = data;
    /* 3 秒一拍里绝大多数拍状态没变。以前每次都整份替换 state.light / wall / digital，
     * 会让所有读它们的组件（顶栏、中控台）跟着重渲染一遍，一天下来全是白刷。
     * 先比一份忽略时间戳的签名：没变就不碰响应式对象，Vue 那边一次 patch 都不会触发。
     * 注意别做成「深合并」：整份替换才能让删掉的键真的消失。 */
    const lightKey = heartBeatKey(light);
    if (lightKey !== lightKeys.light) {
      lightKeys.light = lightKey;
      state.light = light;
    }
    const wallKey = heartBeatKey(wall || {});
    if (wallKey !== lightKeys.wall) {
      lightKeys.wall = wallKey;
      state.wall = wall || {};
    }
    const digitalKey = heartBeatKey(digital || {});
    if (digitalKey !== lightKeys.digital) {
      lightKeys.digital = digitalKey;
      state.digital = digital || {};
    }
    return true;
  } catch (err) {
    return !!(err && err.status);
  }
}

/* ───────────────────────── WebSocket ─────────────────────────
 * /ws 推 chat/gift/…/queue/status/log 等事件；断开后 3 秒重连。
 * 任何页面都能用 onEvent() 订阅原始事件。 */
let ws = null;
let reconnectTimer = null;

/* 处理一条 WS 消息（或后端合批后的 batch：按原顺序逐条处理）。
 * 合批只改变「一次 WebSocket 帧带几条」，每条消息的类型 / 顺序 / 订阅者回调都和单发完全一样；
 * store 自己关心的 scene_switch / config_updated 也必须按批内顺序执行。 */
function dispatchWsMessage(msg) {
  if (!msg || !msg.type) return;
  if (msg.type === 'batch') {
    const items = Array.isArray(msg.items) ? msg.items : [];
    for (const item of items) dispatchWsMessage(item);
    return;
  }
  if (msg.type === 'scene_switch') {
    applySceneSwitch(msg);
  } else if (msg.type === 'config_updated') {
    /* 后端已经写库了：界面这份跟着刷新，别等重启（本地有未保存改动时它会自己让开） */
    syncConfigFromBackend();
  }
  listeners.forEach((fn) => {
    try {
      fn(msg);
    } catch (err) {
      console.error('[event]', err);
    }
  });
}

export function connectWs() {
  if (ws) return ws;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  try {
    ws = new WebSocket(proto + '://' + location.host + '/ws');
  } catch (err) {
    ws = null;
    return null;
  }
  ws.onmessage = (ev) => {
    let msg = null;
    try {
      msg = JSON.parse(ev.data);
    } catch (err) {
      return;
    }
    dispatchWsMessage(msg);
  };
  ws.onclose = () => {
    ws = null;
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connectWs, 3000);
  };
  ws.onerror = () => {};
  return ws;
}

export function closeWs() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (!ws) return;
  const sock = ws;
  ws = null;
  sock.onclose = null;
  try {
    sock.close();
  } catch (err) {
    /* 已经关了 */
  }
}
