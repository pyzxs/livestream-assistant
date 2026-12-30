/* 直播助手 Electron 主进程：无边框窗口 + 托盘 + 内嵌 Python 服务（livestream-server.exe）
 * 开发：loadURL('http://localhost:5173')（vite dev server，代理 /api /ws 到 18765）
 * 打包：先让系统分配空闲端口（resolveAppUrl），该端口健康后 loadURL（前端由 Python 服务托管 gui/dist）
 */
'use strict';

/* 启动方式守卫（别删）：本文件只由 Electron 主进程加载。
 * 用 `node electron/main.cjs` 或带 ELECTRON_RUN_AS_NODE=1 的 shell 启动时，
 * require('electron') 拿到的是 npm 包（导出一个 electron.exe 路径字符串），不是 Electron 内建模块，
 * 于是下面的 app 是 undefined，会在 const isDev = !app.isPackaged 处抛
 * "TypeError: Cannot read properties of undefined (reading 'isPackaged')"——看不出真正原因。
 * 这里提前拦下，把正确的启动方式直接打出来。真实 Electron 下 electronApi 是带 app/BrowserWindow 的对象。
 */
let electronApi = null;
try {
  electronApi = require('electron');
} catch (err) {
  console.error('[livestream] 加载 electron 模块失败：' + err.message);
  console.error('        gui/node_modules 里的 electron 包不完整，执行：cd gui ^&^& npm install --ignore-scripts');
  process.exit(1);
}
if (!electronApi || typeof electronApi !== 'object' || !electronApi.app || !electronApi.BrowserWindow) {
  console.error([
    '[livestream] 启动方式不对：electron/main.cjs 只能由 Electron 主进程运行。',
    '        现在 require("electron") 拿到的是 ' + (electronApi === null ? 'null' : typeof electronApi) +
      (typeof electronApi === 'string' ? '（npm 包的 electron.exe 路径，不是内建模块）' : '（缺少 app/BrowserWindow）') + '，',
    '        说明这个进程是被 node 直接跑的，或者 shell 里带了 ELECTRON_RUN_AS_NODE=1。',
    '',
    '  正确启动：',
    '    cd gui ; npm run electron            # = node_modules\\electron\\dist\\electron.exe .',
    '    带前端热更新：先 cd gui ; npm run dev，再另开一个窗口 npm run electron',
    '    打包版：release\\win-unpacked\\LivestreamAssistant.exe',
    '',
    '  如果 shell 里带了 ELECTRON_RUN_AS_NODE：PowerShell 执行 Remove-Item Env:ELECTRON_RUN_AS_NODE 后重跑。',
    '  （从 Electron 应用内嵌终端里启动时容易被继承这个变量。）',
  ].join('\n'));
  process.exit(1);
}
const { app, BrowserWindow, ipcMain, Tray, Menu, dialog, shell, nativeImage, screen, session, desktopCapturer } = electronApi;
const path = require('path');
const fs = require('fs');
const http = require('http');
const { execFile, spawn } = require('child_process');
/* 绿幕窗口的等比例缩放算法（纯函数） */
const WallRatio = require('./wall-ratio.cjs');
/* 截屏覆盖层的矩形换算（纯函数） */
const SnipGeom = require('./snip-geometry.cjs');
/* 打包版 userData 落点（<安装目录>\gui + 老 %APPDATA% profile 搬迁） */
const Paths = require('./paths.cjs');

const HOST = '127.0.0.1';
// 端口策略（优先级：LIVESTREAM_PORT 环境变量 > 系统分配）：
// - 打包版让系统分配空闲端口：固定端口会撞上 Hyper-V / WSL 开机动态预留的那几段
//   （绑定报 WinError 10013，历史上 8765 就是这么没的），随机端口不会碰到；
// - 开发模式固定 18765：vite 的 proxy 目标写死这个端口，随机了热更新就断；
// - 显式设 LIVESTREAM_PORT 时以它为准（调试 / 同机跑两份都用它）；
// - 8020、8765 是历史默认端口，已停用，这里不提供回退，和后端 src/main.py 口径一致。
const DEV_PORT = 18765;
let PORT = Number(process.env.LIVESTREAM_PORT) || 0;   // 0 = 交给系统挑空闲端口
let APP_URL = '';                                  // resolveAppUrl() 按最终 PORT 拼好
let HEALTH_URL = '';
const DEV_URL = 'http://localhost:5173';
const BACKEND_EXE_NAME = 'livestream-server.exe';
const MAX_RESTART_COUNT = 5;
const isDev = !app.isPackaged;

/* ───────────────────── 用户数据（profile）落点 ─────────────────────
 * 打包版把 Electron 的 userData 从 %APPDATA%\livestream-assistant-gui 改到 <安装目录>\gui：
 * Chromium 的 Cache / Local Storage / Preferences 和外壳的 prefs.json 全在那儿，
 * 装完软件 C 盘用户目录里不再多一个目录，拷走整个安装目录也能带着窗口记忆走。
 * 只读安装位置（Program Files 之类）退回 %APPDATA%\LivestreamAssistant\gui，和后端回退同一个根。
 *
 * 必须在 app ready 之前 setPath：再晚 Chromium 已经按默认目录建好 profile 了。
 * 老版本的目录第一次启动时整目录搬过来（搬不动就留着用新目录，绝不阻塞启动）。
 */
const shellDataDir = Paths.shellDataDir({
  isPackaged: app.isPackaged,
  exePath: app.getPath('exe'),
  portableDir: process.env.PORTABLE_EXECUTABLE_DIR,
  appDataDir: app.getPath('appData'),
});
if (shellDataDir) {
  const legacyUserData = app.getPath('userData');
  const migration = Paths.adoptLegacyProfile(legacyUserData, shellDataDir);
  if (migration === 'moved' || migration === 'copied') {
    console.log('[paths] 用户数据已从 ' + legacyUserData + ' 迁到 ' + shellDataDir + '（' + migration + '）');
  } else if (migration === 'failed') {
    console.warn('[paths] 旧用户数据没搬成，继续用 ' + shellDataDir + '（旧目录 ' + legacyUserData + ' 保留）');
  }
  app.setPath('userData', shellDataDir);
  console.log('[paths] userData = ' + shellDataDir);
}

/* ───────────────────── 启动日志（2026-12-13）─────────────────────
 * 2026-12-13 用户：「打包后 win-unpacked 不能运行」。GUI 版双击没反应时 Electron 的
 * stderr / console.log 谁都看不到（以前只打在控制台里），只能靠猜。从这一版起启动链的
 * 每一步都写 <userData>\main.log（打包版就是 <安装目录>\gui\main.log）：
 *   [start]   版本 / 是否打包 / exe / resources / userData
 *   [start]   端口 / 后端 exe 路径 / spawn 结果 / 健康检查结果
 *   [backend] spawn pid / 退出码 / spawn 失败原因
 *   [window]  页面加载失败（did-fail-load）、渲染进程崩溃、preload 报错
 *   [fatal]   主进程未捕获异常 / 未处理的 Promise
 * 双击没反应时先看这个文件，别再靠猜。
 */
const SHELL_LOG_PATH = path.join(app.getPath('userData'), 'main.log');
let shellLogBroken = false;
function shellLog(msg) {
  if (shellLogBroken) return;
  try {
    const line = '[' + new Date().toISOString() + '] ' + String(msg) + '\r\n';
    try {
      if (fs.statSync(SHELL_LOG_PATH).size > 2 * 1024 * 1024) fs.writeFileSync(SHELL_LOG_PATH, '');
    } catch (err) { /* 文件还不存在 */ }
    fs.appendFileSync(SHELL_LOG_PATH, line, 'utf8');
  } catch (err) {
    /* 日志目录不可写：只放弃日志，绝不因为它影响启动 */
    shellLogBroken = true;
  }
}

/* 主进程里的异常以前只会打到看不见的 stderr：记进日志，保住进程，别静默退出 */
process.on('uncaughtException', (err) => {
  shellLog('[fatal] uncaughtException: ' + (err && err.stack ? err.stack : err));
});
process.on('unhandledRejection', (reason) => {
  shellLog('[fatal] unhandledRejection: ' + (reason && reason.stack ? reason.stack : reason));
});

/* 绿幕窗口里的 <video> 要能无人值守自动出声（Chromium 默认会拦带声音的自动播放）。
 * 必须在 app ready 之前追加，放这里是因为它是本文件最早接触到 app 的地方。 */
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

/* 直播窗口被别的窗口完全挡住时也要持续出新帧（2026-12-23 用户：「所有素材在直播间显示都有延迟」）。
 * 查到的原因不在素材读取：配置、WS、DOM 都是立刻到的，但 Chromium 的「原生窗口遮挡」判定会把
 * 被挡住的窗口当成后台页，暂停绘制 / 降低渲染进程优先级 / 节流定时器——直播伴侣用窗口捕获拍
 * 到的就是旧帧，等窗口重新露出来才一次性补上，看着像所有素材都慢半拍。createVideoWall() 里
 * 的 backgroundThrottling:false 只放开了 webContents 这一层，挡不住原生遮挡和后台降权。
 * 直播窗口是给直播伴侣持续供帧的，不能按普通后台窗口省电：这里在 app ready 前把四项一起关掉。
 * （只在 Electron 桌面版生效；浏览器源码版没有这个开关，wall.js 会把「被挡住」报给主界面提示。） */
app.commandLine.appendSwitch('disable-background-timer-throttling');
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
app.commandLine.appendSwitch('disable-renderer-backgrounding');
try {
  const off = app.commandLine.getSwitchValue('disable-features');
  if (!/(^|,)CalculateNativeWinOcclusion(,|$)/.test(off)) {
    app.commandLine.appendSwitch('disable-features',
      [off, 'CalculateNativeWinOcclusion'].filter(Boolean).join(','));
  }
} catch (err) {
  /* 老 Electron 没有 getSwitchValue：前面三个开关已经能救大部分场景 */
}

/* 让系统分配一个空闲端口：绑 127.0.0.1:0 拿到端口号，立刻释放，随后交给后端去绑。
 * 与 install.py 的 _free_port() 同一个套路（那个是打包冒烟用）。 */
function pickFreePort() {
  return new Promise((resolve, reject) => {
    const srv = require('net').createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, HOST, () => {
      const picked = srv.address().port;
      srv.close(() => resolve(picked));
    });
  });
}

/* 定端口 + 拼出 APP_URL / HEALTH_URL。必须在 startBackend() / waitForBackend() /
 * checkBackendRunning() / postBackend() 之前调用一次（whenReady 里第一件事）。 */
async function resolveAppUrl() {
  if (!PORT) {
    if (isDev) {
      PORT = DEV_PORT;
    } else {
      try {
        PORT = await pickFreePort();
      } catch (err) {
        // 极端情况（系统不给 socket）：退回固定端口，至少留下能排查的日志
        console.warn('[shell] 分配空闲端口失败，退回 ' + DEV_PORT + '：' + (err && err.message ? err.message : err));
        PORT = DEV_PORT;
      }
    }
  }
  APP_URL = 'http://' + HOST + ':' + PORT;
  HEALTH_URL = APP_URL + '/health';
  console.log('[shell] 端口 ' + PORT + '（' + (isDev ? '开发固定' : '系统分配') + '）→ ' + APP_URL);
}

/* 主窗口尺寸：1280×820，最小 1024×640 */
const MAIN_SIZE = { width: 1280, height: 820 };
const MAIN_MIN = { width: 1024, height: 640 };

let mainWindow = null;
let tray = null;
let backendProcess = null;
let backendStarting = null;
let backendError = '';
let restartCount = 0;
let quitting = false;
let trayHintShown = false;

/* ───────────────────────── 外壳偏好（托盘 / 最小化） ─────────────────────────
 * 窗口行为属于外壳设置，存在 userData/prefs.json；业务配置仍归后端 livestream.db。
 * 默认值：点最小化 / 关闭都收进托盘（不占任务栏，播报继续跑），启动时正常显示。
 * 托盘菜单只留一个开关「最小化到托盘」（closeToTray）：勾上时点关闭（X）只隐藏
 * 主界面、托盘图标继续常驻（播报不受影响）；取消勾选后关闭直接退出、最小化回任务栏。
 * 旧版分开存的 minimizeToTray / closeToTray 在 loadPrefs 里合并成这一个。
 */
const DEFAULT_PREFS = {
  closeToTray: true,
  startMinimized: false,
  wallOnTop: false,   // 绿幕窗口是否置顶（wallBounds 是它上次的位置尺寸）
  theme: 'light',     // 上次的界面主题：只用来定窗口底色（真身在 cfg.ui_settings.theme）
};

/* 无边框窗口在「还没画出页面」的瞬间露出的是 BrowserWindow 的底色，
 * 白天给浅灰、夜间给深底，否则夜间模式每次开窗都会白闪一下。 */
const WINDOW_BG = { light: '#f0f2f5', dark: '#12141a' };
let prefs = { ...DEFAULT_PREFS };

function prefsFile() {
  return path.join(app.getPath('userData'), 'prefs.json');
}

function loadPrefs() {
  try {
    const raw = JSON.parse(fs.readFileSync(prefsFile(), 'utf8'));
    if (raw && typeof raw === 'object') {
      const legacy = { ...raw };
      /* 旧版「最小化到托盘 / 关闭窗口时最小化到托盘」两个开关合并成一个：
         以 closeToTray 为准，老配置只有 minimizeToTray 时沿用它的值 */
      if (typeof legacy.closeToTray !== 'boolean' && typeof legacy.minimizeToTray === 'boolean') {
        legacy.closeToTray = legacy.minimizeToTray;
      }
      delete legacy.minimizeToTray;
      prefs = { ...DEFAULT_PREFS, ...legacy };
    }
  } catch { /* 没文件或内容坏了：用默认值 */ }
  return prefs;
}

function savePrefs() {
  try {
    fs.mkdirSync(path.dirname(prefsFile()), { recursive: true });
    fs.writeFileSync(prefsFile(), JSON.stringify(prefs, null, 2), 'utf8');
  } catch (err) {
    console.warn('[prefs] 保存失败:', err);
  }
}

function setPrefs(patch) {
  if (patch && typeof patch === 'object') {
    for (const key of Object.keys(DEFAULT_PREFS)) {
      if (typeof patch[key] === 'boolean') prefs[key] = patch[key];
    }
    savePrefs();
    refreshTrayMenu();
  }
  return { ...prefs };
}

/* ───────────────────────── 后端进程 ───────────────────────── */

function resourcesRoot() {
  // 打包后：<安装目录>\resources（extraFiles 把 backend 放在 <安装目录>\backend）
  return isDev ? path.join(__dirname, '..', '..') : path.dirname(process.resourcesPath);
}

function getBackendExePath() {
  const candidates = [];
  if (isDev) {
    candidates.push(path.join(__dirname, '..', '..', 'dist', 'livestream-server', BACKEND_EXE_NAME));
  } else {
    const root = resourcesRoot();
    candidates.push(path.join(root, 'backend', BACKEND_EXE_NAME));
    candidates.push(path.join(process.resourcesPath, 'backend', BACKEND_EXE_NAME));
  }
  for (const p of candidates) {
    try { if (fs.existsSync(p)) return p; } catch { /* ignore */ }
  }
  return null;
}

function checkBackendRunning(timeout = 1500) {
  return new Promise((resolve) => {
    const req = http.get(HEALTH_URL, { timeout }, (res) => {
      res.resume();
      resolve(res.statusCode >= 200 && res.statusCode < 400);
    });
    req.on('timeout', () => { req.destroy(); resolve(false); });
    req.on('error', () => resolve(false));
  });
}

/* 退出前把声音停干净：实时话术轮播 / 播报队列 / 正在出声的音频。
 * 托盘「退出」、关窗退出、窗口里的退出都走 app.quit()，都会经过 before-quit，
 * 所以停播放在这一处；否则后端是被直接杀掉的，最后一句会被硬切断。
 * 后端没启动时会立刻 ECONNREFUSED，不会拖慢退出。 */
const STOP_PLAYBACK_PATHS = ['/api/script/stop', '/api/broadcast/stop', '/api/audio/stop'];

function postBackend(pathname, timeoutMs = 700) {
  return new Promise((resolve) => {
    const req = http.request(
      { host: HOST, port: PORT, path: pathname, method: 'POST', timeout: timeoutMs },
      (res) => { res.resume(); res.on('end', resolve); },
    );
    req.on('timeout', () => { req.destroy(); resolve(); });
    req.on('error', () => resolve());
    req.end();
  });
}

async function stopPlaybackBeforeQuit() {
  for (const p of STOP_PLAYBACK_PATHS) {
    await postBackend(p);
  }
}

async function startBackend() {
  if (backendStarting) return backendStarting;
  backendStarting = (async () => {
    if (await checkBackendRunning()) { backendError = ''; return true; }
    if (backendProcess) return true;
    const exePath = getBackendExePath();
    if (!exePath) {
      backendError = isDev ? '开发模式：请先手动启动后端（start.bat 或 python -m src.main）' : '未找到内置服务 livestream-server.exe（安装目录下的 backend 文件夹）';
      shellLog('[backend] ' + backendError);
      console.warn('[backend] ' + backendError);
      return false;
    }
    try {
      backendError = '';
      backendProcess = spawn(exePath, [], {
        cwd: path.dirname(exePath),
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
        detached: false,
        env: { ...process.env, LIVESTREAM_PORT: String(PORT) },
      });
      shellLog('[backend] spawn pid=' + (backendProcess && backendProcess.pid) + ' exe=' + exePath + ' port=' + PORT);
      backendProcess.stdout.on('data', (d) => process.stdout.write('[backend] ' + d));
      backendProcess.stderr.on('data', (d) => process.stderr.write('[backend] ' + d));
      backendProcess.on('exit', (code) => {
        shellLog('[backend] exited with code ' + code);
        console.warn('[backend] exited with code ' + code);
        backendProcess = null;
        if (!quitting && restartCount < MAX_RESTART_COUNT) {
          restartCount += 1;
          setTimeout(() => { startBackend(); }, 3000);
        } else if (!quitting) {
          backendError = '内置服务反复退出（code ' + code + '），请查看日志';
        }
      });
      backendProcess.on('error', (err) => {
        shellLog('[backend] spawn failed: ' + (err && err.stack ? err.stack : err));
        console.error('[backend] spawn failed:', err);
        backendError = '内置服务启动失败：' + err.message;
        backendProcess = null;
      });
      return true;
    } catch (err) {
      backendError = '内置服务启动异常：' + (err && err.message ? err.message : String(err));
      backendProcess = null;
      return false;
    }
  })();
  try { return await backendStarting; } finally { backendStarting = null; }
}

async function waitForBackend(retries = 40, delay = 500) {
  for (let i = 0; i < retries; i += 1) {
    if (await checkBackendRunning(1200)) return true;
    await new Promise((r) => setTimeout(r, delay));
  }
  return false;
}

function stopBackend() {
  const proc = backendProcess;
  backendProcess = null;
  if (!proc || proc.killed) return;
  try {
    if (process.platform === 'win32' && proc.pid) {
      execFile('taskkill', ['/pid', String(proc.pid), '/f', '/t'], { windowsHide: true }, () => {});
    } else {
      proc.kill('SIGTERM');
    }
  } catch (err) {
    console.warn('[backend] stop failed:', err);
  }
}

/* ───────────────────────── 窗口 ───────────────────────── */

/* 图标查找顺序：asar 内 electron/../build → resources/build（extraResources）→ exe 同级 build */
function iconDirs() {
  const dirs = [path.join(__dirname, '..', 'build')];
  if (process.resourcesPath) dirs.push(path.join(process.resourcesPath, 'build'));
  if (process.execPath) dirs.push(path.join(path.dirname(process.execPath), 'build'));
  return dirs;
}

function iconPath(name) {
  for (const dir of iconDirs()) {
    const p = path.join(dir, name);
    try { if (fs.existsSync(p)) return p; } catch { /* 无权限就当没有 */ }
  }
  return undefined;
}

/* 托盘图标：优先 32px PNG（缩放清晰），其次 ico（多尺寸），最后 256 PNG */
function trayImage() {
  for (const name of ['tray.png', 'icon.ico', 'icon.png']) {
    const p = iconPath(name);
    if (!p) continue;
    try {
      const img = nativeImage.createFromPath(p);
      if (img && !img.isEmpty()) return img;
    } catch { /* 换下一个 */ }
  }
  return null;
}

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) { createWindow(); return; }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function hideToTray(hint = true) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.hide();
  if (hint && !trayHintShown && tray) {
    trayHintShown = true;
    try {
      tray.displayBalloon({ title: '直播助手仍在运行', content: '窗口已收进托盘，单击托盘图标可重新打开（右键菜单可退出）。' });
    } catch { /* 部分系统不支持气泡提示 */ }
  }
}

/* 目标尺寸别超出当前显示器可用区域（笔记本 1366×768 上 1280×820 会顶出屏幕） */
function fitToWorkArea(size, reserve = 60) {
  try {
    const area = screen.getPrimaryDisplay().workAreaSize;
    return {
      width: Math.min(size.width, Math.max(MAIN_MIN.width, area.width - reserve)),
      height: Math.min(size.height, Math.max(MAIN_MIN.height, area.height - reserve)),
    };
  } catch {
    return { width: size.width, height: size.height };
  }
}

function createWindow(opts) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.show();
    mainWindow.focus();
    return mainWindow;
  }
  const boot = fitToWorkArea(MAIN_SIZE);
  mainWindow = new BrowserWindow({
    width: boot.width,
    height: boot.height,
    minWidth: MAIN_MIN.width,
    minHeight: MAIN_MIN.height,
    resizable: true,
    show: false,
    frame: false,
    backgroundColor: WINDOW_BG[prefs.theme] || WINDOW_BG.light,
    title: '直播助手',
    icon: iconPath('icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      nodeIntegration: false,
      contextIsolation: true,
      spellcheck: false,
    },
  });

  mainWindow.once('ready-to-show', () => {
    if (prefs.startMinimized) return; // 启动就收在托盘里
    mainWindow.center(); // 窗口居中显示（Windows 上构造参数 center 不生效）
    showMainWindow();
  });

  // 关闭按钮：「最小化到托盘」勾上时只隐藏主界面、托盘常驻（真正退出走托盘菜单 / window-quit）
  mainWindow.on('close', (e) => {
    if (quitting) return;
    if (!prefs.closeToTray) { quitting = true; app.quit(); return; }
    e.preventDefault();
    hideToTray();
  });

  // 系统级最小化（Win+D、标题栏右键、任务栏）也按「最小化到托盘」收进托盘
  mainWindow.on('minimize', () => {
    if (prefs.closeToTray) hideToTray(false);
  });
  mainWindow.on('closed', () => { mainWindow = null; });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    /* 只放行网页链接，一律 deny 新开窗口（绿幕/主界面都靠这个口）。
     * 以前不过滤就交 shell.openExternal：javascript: / file: / 自定义协议都会被
     * 丢给系统去处理，等于把「用系统程序打开任意东西」的入口交给页面内容。 */
    if (/^https?:\/\//i.test(String(url || ''))) void shell.openExternal(url);
    return { action: 'deny' };
  });

  /* 页面加载失败 / 渲染进程崩溃都记进 main.log：以前这些只会打在看不见的 stderr 上 */
  mainWindow.webContents.on('did-fail-load', (_e, code, desc, url) => {
    shellLog('[window] did-fail-load code=' + code + ' ' + desc + ' url=' + url);
  });
  mainWindow.webContents.on('render-process-gone', (_e, details) => {
    shellLog('[window] render-process-gone ' + JSON.stringify(details || {}));
  });
  mainWindow.webContents.on('preload-error', (_e, preloadPath, err) => {
    shellLog('[window] preload-error ' + preloadPath + ' ' + (err && err.message ? err.message : err));
  });

  if (opts && opts.splash) showBootPage('loading');
  else loadMainUrl();
  return mainWindow;
}

/* 主界面该连哪儿：开发连 vite，打包连本地服务；连不上退回 asar 里的 dist */
function loadMainUrl() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (isDev) {
    const devUrl = process.env.LIVESTREAM_DEV_URL || DEV_URL;
    mainWindow.loadURL(devUrl).catch((err) => {
      shellLog('[window] dev 服务器连不上：' + (err && err.message ? err.message : err));
      mainWindow.loadURL(APP_URL).catch((err2) => {
        shellLog('[window] 本地服务也连不上：' + (err2 && err2.message ? err2.message : err2));
      });
    });
    return;
  }
  shellLog('[window] loadURL ' + APP_URL);
  mainWindow.loadURL(APP_URL).catch((err) => {
    shellLog('[window] loadURL 失败：' + (err && err.message ? err.message : err));
    mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html')).catch((err2) => {
      shellLog('[window] 退回 asar 里的 dist 也失败：' + (err2 && err2.message ? err2.message : err2));
    });
  });
}

/* 启动页 / 启动失败页（2026-12-13）：
 * 以前是「先等本地服务起来再开窗」，服务慢或起不来时用户看到的就是「双击没反应」。
 * 现在窗口先出来，上面写着进度；服务起不来就把原因 + 日志路径 + 「重试」摆在窗口里。 */
function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function bootHtml(kind, detail) {
  const isError = kind === 'error';
  const title = isError ? '本地服务没有启动' : '直播助手 正在启动…';
  const sub = isError
    ? '可以按下面的「重试」再连一次；还不行就把这个窗口里的日志文件发给我们。'
    : '正在启动本地服务，首次启动可能要十几秒（杀毒软件会先扫一遍）。';
  const more = isError
    ? '<p class="err">' + escapeHtml(detail || '') + '</p>'
      + '<p class="log">日志：' + escapeHtml(SHELL_LOG_PATH) + '</p>'
      + '<p><a href="' + escapeHtml(APP_URL) + '">重试</a></p>'
    : '';
  return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>' + escapeHtml(title) + '</title>'
    + '<style>'
    + 'html,body{margin:0;height:100%;background:#111318;color:#e8e8ee;font:13px/1.7 "Microsoft YaHei",system-ui,sans-serif;}'
    + 'body{display:grid;place-items:center;}'
    + '.box{max-width:560px;padding:0 24px;text-align:center;}'
    + '.dot{width:26px;height:26px;margin:0 auto 14px;border-radius:50%;border:3px solid rgba(255,255,255,.14);border-top-color:#ff3b6b;animation:spin 1s linear infinite;}'
    + '@keyframes spin{to{transform:rotate(360deg)}}'
    + 'h1{margin:0 0 6px;font-size:16px;font-weight:600;}'
    + 'p{margin:0 0 8px;color:#9aa0aa;font-size:12.5px;}'
    + '.err{color:#ff8a8a;word-break:break-all;}'
    + '.log{color:#6f7681;word-break:break-all;font-size:11.5px;}'
    + 'a{color:#ff5b80;}'
    + (isError ? '' : '.dot{}')
    + '</style></head><body><div class="box">'
    + (isError ? '' : '<div class="dot"></div>')
    + '<h1>' + escapeHtml(title) + '</h1><p>' + escapeHtml(sub) + '</p>' + more
    + '<p class="log">版本 ' + escapeHtml(app.getVersion()) + ' · ' + escapeHtml(isDev ? '开发模式' : '打包版') + '</p>'
    + '</div></body></html>';
}

function showBootPage(kind, detail) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const html = bootHtml(kind, detail);
  mainWindow.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html)).then(() => {
    /* 「启动就收在托盘」的偏好也不能把错误页藏起来：出错了必须让人看见 */
    if (kind === 'error') showMainWindow();
  }).catch((err) => {
    shellLog('[window] 启动页加载失败：' + (err && err.message ? err.message : err));
  });
}

/* ───────────────────── 绿幕播放窗口（音画同步） ─────────────────────
 * 「音画同步」不再外挂 ffplay：播报念到某句时后端只记状态（GET /api/video/wall/state），
 * 画面与声音都由这个无边框子窗口里的 <video> 负责，音画同一个时钟，不会再漂。
 * 主播在直播伴侣里「窗口捕获」选中它（标题以「直播助手 - 」开头），再开色度抠像吸掉绿底。
 * 背景色跟着后端状态走（页面自己刷 body），这里只负责窗口身份、位置和置顶。
 */
const WALL_DEFAULT_SIZE = { width: 720, height: 480 };
const WALL_MIN = { width: 240, height: 180 };
const WALL_BG = '#00000000';

let wallWindow = null;

function wallState() {
  const open = !!(wallWindow && !wallWindow.isDestroyed());
  return {
    open,
    visible: open ? wallWindow.isVisible() : false,
    alwaysOnTop: open ? wallWindow.isAlwaysOnTop() : prefs.wallOnTop === true,
    bounds: open ? wallWindow.getBounds() : (prefs.wallBounds || null),
  };
}

function notifyWallClosed() {
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('video-wall-closed');
}

/* 藏 / 露绿幕窗口的唯一入口（2026-12 用户报障：「隐藏窗口后视频声音一直存在，再点显示
 * 窗口又多出一路声音」）。两件事一起做：
 *   1. 告诉页面（video-wall-visibility）：藏起来把视频暂停，露出来从 0 秒重播；
 *   2. 系统级静音兜底：页面万一没接住（老缓存 / 页面卡住），hide() 之后也不许出声。
 * 系统静音和页面里「静音」按钮不是一回事：那个按的是元素的 muted，露出来时放开系统静音
 * 不会把它解开。 */
function notifyWallVisibility(visible) {
  if (!wallWindow || wallWindow.isDestroyed()) return;
  try { wallWindow.webContents.send('video-wall-visibility', { visible: !!visible }); } catch { /* 正在销毁 */ }
}

function setWallVisible(visible) {
  if (!wallWindow || wallWindow.isDestroyed()) return;
  if (visible) {
    wallWindow.showInactive();
    try { wallWindow.webContents.setAudioMuted(false); } catch { /* 老 Electron 忽略 */ }
    notifyWallVisibility(true);
    return;
  }
  notifyWallVisibility(false);
  wallWindow.hide();
  /* hide 之后页面可能已经不跑了，系统静音是最后一道保险：声音立刻断 */
  try { wallWindow.webContents.setAudioMuted(true); } catch { /* 老 Electron 忽略 */ }
}

function saveWallBounds() {
  if (!wallWindow || wallWindow.isDestroyed()) return;
  try {
    prefs.wallBounds = wallWindow.getBounds();
    savePrefs();
  } catch { /* 窗口正在销毁 */ }
}

function applyWallOnTop(onTop) {
  prefs.wallOnTop = !!onTop;
  savePrefs();
  if (wallWindow && !wallWindow.isDestroyed()) wallWindow.setAlwaysOnTop(!!onTop, 'normal');
  return wallState();
}

/* ─────────────── 窗口比例锁（拖边 / 拖角都等比，不留透明边） ───────────────
 * 页面对视频做的是 contain 居中：窗口比例跟画布比例不一致，两侧（或上下）就必然露透明条，
 * 直播伴侣捕获出来就是黑边。窗口这边单边被拖窄时宽高比就跑了，页面没法挽回，
 * 所以在窗口层锁死比例：will-resize 里改写成「按画布比例的新 bounds」，
 * 画布比例来自「播放器 › 画面宽高」（前端 open / video-wall-set 会给 width,height），
 * 没有就给个兜底值存在 prefs.wallAspect 里（老配置 / 尺寸未知时也不至于乱缩）。
 * 页面里的 letterbox 逻辑保留当兜底（比如别人用浏览器直接开 /wall）。 */
function wallAspect() {
  const r = Number(prefs.wallAspect);
  return Number.isFinite(r) && r > 0.05 && r < 20 ? r : 0;
}

function setWallAspect(width, height) {
  const r = WallRatio.ratioOf({ width, height });
  if (!(r > 0)) return wallAspect();
  /* 四位小数足够（9:16 = 0.5625），也免得 prefs.json 里出现一长串浮点 */
  prefs.wallAspect = Math.round(r * 10000) / 10000;
  savePrefs();
  return prefs.wallAspect;
}

/* 窗口尺寸被外部改成非画布比例时（setBounds / 旧尺寸恢复 / DPI 换算取整）纠正一次。
 * 幂等：整数取整后再算一遍差值就是 0，不会和主播的拖动来回抢。 */
let wallFixingRatio = false;
function fixWallRatio() {
  if (wallFixingRatio || !wallWindow || wallWindow.isDestroyed()) return;
  const r = wallAspect();
  if (!(r > 0)) return;
  /* 万一被别的路子最大化了（maximizable:false 只挡住系统那几路），先退出最大化再锁比例 */
  try { if (wallWindow.isMaximized()) wallWindow.unmaximize(); } catch { /* 老版本忽略 */ }
  const b = wallWindow.getBounds();
  const want = WallRatio.fitSize(b.width, b.height, r, WALL_MIN, 'width');
  if (want.width === b.width && want.height === b.height) return;
  wallFixingRatio = true;
  try {
    wallWindow.setBounds({ x: b.x, y: b.y, width: want.width, height: want.height });
  } catch { /* 窗口正在销毁 */ }
  wallFixingRatio = false;
}

/* 把系统的「单边拖动结果」改写成等比结果：拖哪边锚哪边的对边。
 * will-resize 里 setBounds 不会再触发 will-resize（官方注释：只有手动缩放才发），不会递归。 */
function lockWallRatio(event, newBounds, edge) {
  if (!wallWindow || wallWindow.isDestroyed()) return;
  const r = wallAspect();
  if (!(r > 0)) return;
  const locked = WallRatio.lockBounds(wallWindow.getBounds(), newBounds, edge, r, WALL_MIN);
  const same = newBounds && locked.x === Math.round(newBounds.x || 0) &&
    locked.y === Math.round(newBounds.y || 0) &&
    locked.width === Math.round(newBounds.width || 0) &&
    locked.height === Math.round(newBounds.height || 0);
  if (same) return;                 // 已经在比例上：交给系统自己做，不打断拖动
  if (event && typeof event.preventDefault === 'function') event.preventDefault();
  try { wallWindow.setBounds(locked); } catch { /* 忽略 */ }
}

/* 打开（或聚焦）绿幕窗口。opts.onTop 可临时改置顶；opts.focus === false 只开不抢焦点；
 * opts.width / opts.height 是「播放器 › 画面宽高」里配的尺寸（配置在 cfg.video_sync.window_*），
 * 只在新开窗口时采用——已经开着的窗口不因为再点一次「打开画面」被改回配置尺寸，
 * 免得主播拖好的大小被重置。改配置时前端会直接调 video-wall-set{width,height}。 */
function createVideoWall(opts) {
  const want = opts && typeof opts === 'object' ? opts : {};
  if (wallWindow && !wallWindow.isDestroyed()) {
    if (typeof want.onTop === 'boolean') applyWallOnTop(want.onTop);
    /* 只预热 / 只改状态：不动可见性（已经在显示就继续显示） */
    if (want.visible === false) return wallState();
    setWallVisible(true);
    if (want.focus !== false) wallWindow.focus();
    return wallState();
  }
  const saved = prefs.wallBounds && typeof prefs.wallBounds === 'object' ? prefs.wallBounds : null;
  const fallback = fitToWorkArea(WALL_DEFAULT_SIZE);
  const wantSize = {
    width: Number(want.width) >= WALL_MIN.width ? Math.round(Number(want.width)) : 0,
    height: Number(want.height) >= WALL_MIN.height ? Math.round(Number(want.height)) : 0,
  };
  /* 尺寸取配置（主播是照着直播伴侣的画布定的），位置仍取上次拖动留下的 x / y。
   * 这里**不**做 fitToWorkArea：竖屏 720×1280 在 1080p 屏上会被裁成 1020 高，
   * 直播伴侣抠出来的人就变形了；真要超出屏幕，主播自己按屏幕大小改这个数。 */
  let sized = wantSize.width && wantSize.height ? wantSize : fallback;
  if (wantSize.width && wantSize.height) {
    /* 这个尺寸就是画布比例，后面拖边 / 拖角都锁在它上面 */
    setWallAspect(sized.width, sized.height);
  } else {
    /* 没带尺寸（老前端 / 只预热）：沿用上次记住的画布比例，别把 4:3 兜底值当成新比例 */
    const known = wallAspect();
    if (known > 0) sized = WallRatio.fitSize(sized.width, sized.height, known, WALL_MIN, 'width');
  }
  wallWindow = new BrowserWindow({
    width: sized.width,
    height: sized.height,
    x: saved && typeof saved.x === 'number' ? saved.x : undefined,
    y: saved && typeof saved.y === 'number' ? saved.y : undefined,
    minWidth: WALL_MIN.width,
    minHeight: WALL_MIN.height,
    show: false,
    frame: false,                     // 无边框：整块画面都是视频，边缘靠拖拽/双击/Esc 控制
    resizable: true,
    /* 不许最大化：Aero 贴顶 / 双击标题栏会把窗口撑成整屏，比例一跑画面又露透明边了
       （比例锁见 fixWallRatio / lockWallRatio）。主播要铺满就改「画面宽高」。 */
    maximizable: false,
    backgroundColor: WALL_BG,
    transparent: true,                // 默认透明：不设背景时直播伴侣直接叠在画面上
    hasShadow: false,
    title: '直播窗口',
    icon: iconPath('icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      nodeIntegration: false,
      contextIsolation: true,
      spellcheck: false,
      // 窗口被别的窗口挡住时 <video> 也要继续解码，不然直播伴侣捕获到的是冻帧
      backgroundThrottling: false,
    },
  });
  /* 双保险：部分 Electron/Windows 组合只认 setBackgroundColor；不设置时透明窗口
     会回落到主题色（白/黑），直播挂件就不是透明的了。 */
  try { wallWindow.setBackgroundColor('#00000000'); } catch (err) { /* 老 Electron 忽略 */ }
  wallWindow.setAlwaysOnTop(want.onTop === true || (want.onTop === undefined && prefs.wallOnTop === true), 'normal');
  wallWindow.once('ready-to-show', () => {
    /* visible:false = 后台预热（「直播间」页一打开就先把窗口建好、把数字人连上），先不显示；
       主播点「直播窗口」时再 show，首帧已经在里面了。 */
    if (wallWindow && !wallWindow.isDestroyed() && want.visible !== false) setWallVisible(true);
  });
  wallWindow.on('move', saveWallBounds);
  /* 缩放时两件事：存位置尺寸；把尺寸拉回画布比例（拖边 / 拖角时 will-resize 已经管住，
     这里兜的是 DPI 取整、程序 setBounds、系统把窗口塞回屏幕这些会顺带改宽高的路） */
  wallWindow.on('resize', () => { saveWallBounds(); fixWallRatio(); });
  wallWindow.on('will-resize', (event, newBounds, details) => {
    lockWallRatio(event, newBounds, details && details.edge);
  });
  wallWindow.on('closed', () => { wallWindow = null; notifyWallClosed(); });
  wallWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));

  /* 墙页面由后端托管（/wall）。开发模式的 vite dev server 没有这个路由，
   * 所以固定连后端端口；后端还没起来时每秒重试，最多 20 次（主播一般先看主界面再开它）。 */
  const url = 'http://' + HOST + ':' + PORT + '/wall';
  let tries = 0;
  const load = () => {
    if (!wallWindow || wallWindow.isDestroyed()) return;
    wallWindow.loadURL(url).catch((err) => {
      tries += 1;
      if (tries > 20) {
        console.warn('[wall] 绿幕页面一直加载不了：' + (err && err.message ? err.message : err));
        return;
      }
      setTimeout(load, 1000);
    });
  };
  load();
  return wallState();
}

function closeVideoWall() {
  if (wallWindow && !wallWindow.isDestroyed()) wallWindow.close();
}

/* ───────────────────── 屏幕区域选择层（2026-12 用户：「不是截图，是截住这块屏幕」）─────────────────────
 * 「画面捕捉 › 截屏」现在是**实时区域捕捉**：拖一块屏幕，画布和直播窗口一直显示这块区域。
 *   1. 主界面 + 直播窗口 hide()（否则选区被自己的窗口挡住，抓到的画面里也有自己）；
 *   2. 在这块显示器上盖一层**全透明**无边框置顶窗口（snip.html），主播看到的就是真实桌面；
 *   3. 拖框 / 拖把手调整，点「完成」→ 页面把选区（窗口 CSS 像素）发回来；
 *   4. 主进程换算成这块显示器的**相对坐标**（0~1），销毁覆盖层、恢复窗口，
 *      把 { displayId, rect } 交回渲染进程 → 加一层 screen 图层（captureMode='region'）；
 *   5. 画布预览和绿幕窗口抓到整屏后按 rect 裁出那一块（canvas 裁流，见
 *      lib/screenCapture.js 与 wall_page/media-source.js 的 cropRegionStream）。
 * 不再拍静态快照、不再有涂画标注（2026-12-13 用户：「不是截图，是截住这块屏幕」）。
 * Esc / 右键 = 取消；双击 = 整屏；Enter = 完成。浏览器版退回 MtSnipDialog（静态图）。 */
const SNIP_SETTLE_MS = 220;          /* hide() 之后等合成器把窗口撤下去，覆盖层才是真桌面 */

let snipWin = null;
let snipJob = null;                  /* { resolve, state, display } */

/* 拍哪块屏：给了 displayId 就用它，否则用鼠标所在的那块（主播刚点完「截屏」，指针就在本程序上） */
function snipDisplayOf(opts) {
  const id = Math.round(Number(opts && opts.displayId) || 0);
  const all = screen.getAllDisplays();
  if (id) {
    const hit = all.find((d) => Number(d.id) === id);
    if (hit) return hit;
  }
  return screen.getDisplayNearestPoint(screen.getCursorScreenPoint()) || screen.getPrimaryDisplay();
}

function hideForSnip() {
  const state = { main: false, wall: false };
  if (mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible()) {
    state.main = true;
    mainWindow.hide();
  }
  if (wallWindow && !wallWindow.isDestroyed() && wallWindow.isVisible()) {
    state.wall = true;
    wallWindow.hide();
  }
  return state;
}

function restoreAfterSnip(state) {
  if (!state) return;
  if (state.main && mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) {
    mainWindow.show();
    try { mainWindow.focus(); } catch (err) { /* 窗口正在销毁 */ }
  }
  if (state.wall && wallWindow && !wallWindow.isDestroyed() && !wallWindow.isVisible()) {
    wallWindow.showInactive();
  }
}

function showSnipWindow() {
  if (!snipWin || snipWin.isDestroyed()) return;
  if (snipWin.isVisible()) return;
  try {
    snipWin.show();
    snipWin.focus();
  } catch (err) { /* 窗口已经有问题了，closed 里会收摊 */ }
}

/* 收摊：只走这一个出口，保证「关窗口 / 恢复主界面 / 兑现 Promise」三件事不会各做一半 */
function finishSnip(result) {
  const job = snipJob;
  if (!job) return;
  snipJob = null;
  const win = snipWin;
  snipWin = null;
  if (win && !win.isDestroyed()) {
    try { win.destroy(); } catch (err) { /* 已经没了 */ }
  }
  restoreAfterSnip(job.state);
  try { job.resolve(result || { ok: false, canceled: true }); } catch (err) { /* 调用方已经走了 */ }
}

/* 选区和「直播窗口」重叠 = 画面会自己拍自己（套娃）。
 * 2026-12-13 用户贴图：「上图，全屏嵌套」——全屏抓的时候直播窗口就在画面里。
 * 处理：完成时如果直播窗口在选区里，把它挪到选区外（优先别的显示器），挪不开就标记 overlap，
 * 前端 toast 让主播自己挪。直播伴侣按窗口身份抓它，挪位置不影响捕获。 */
/* 全屏（整块显示器）采集时，如果直播窗口就在这块屏上，画面必然把它自己拍进去（套娃）。
 * 2026-12-13 用户问「全屏那个嵌套问题解决了吗」：单屏无解（物理自指），多屏可以把它挪到另一块屏。
 * 加全屏图层时调一次：能挪就挪，挪不开回 overlap 让前端明说。 */
function avoidWallOnDisplay(displayId) {
  if (!wallWindow || wallWindow.isDestroyed() || !wallWindow.isVisible()) return { overlap: false, moved: false };
  const target = screen.getAllDisplays().find((d) => Number(d.id) === Number(displayId));
  if (!target) return { overlap: false, moved: false };
  const wallDisplay = screen.getDisplayMatching(wallWindow.getBounds());
  if (!wallDisplay || wallDisplay.id !== target.id) return { overlap: false, moved: false };
  const b = wallWindow.getBounds();
  for (const d of screen.getAllDisplays()) {
    if (d.id === target.id) continue;
    const area = d.workArea;
    const cand = {
      x: Math.round(area.x + area.width - b.width - 24),
      y: Math.round(area.y + area.height - b.height - 24),
      width: b.width,
      height: b.height,
    };
    try {
      wallWindow.setBounds(cand);
      saveWallBounds();
      return { overlap: true, moved: true };
    } catch (err) { /* 换下一块 */ }
  }
  return { overlap: true, moved: false };
}

function rectsIntersect(a, b) {
  return !!a && !!b
    && a.x < b.x + b.width && b.x < a.x + a.width
    && a.y < b.y + b.height && b.y < a.y + a.height;
}

function avoidWallOverlap(regionRect) {
  if (!wallWindow || wallWindow.isDestroyed()) return { overlap: false, moved: false };
  /* 选区阶段直播窗口是藏起来的（hideForSnip），要看「藏之前是不是露着的」——
     露着的才会在恢复后挡在选区里 */
  if (!(snipJob && snipJob.state && snipJob.state.wall)) return { overlap: false, moved: false };
  const b = wallWindow.getBounds();
  if (!rectsIntersect(regionRect, b)) return { overlap: false, moved: false };
  const here = screen.getDisplayMatching(b) || screen.getPrimaryDisplay();
  const size = { width: b.width, height: b.height };
  const candidates = [];
  /* 先试别的显示器右下角 */
  for (const d of screen.getAllDisplays()) {
    if (d.id === here.id) continue;
    const area = d.workArea;
    candidates.push({ x: area.x + area.width - size.width - 24, y: area.y + area.height - size.height - 24 });
  }
  /* 再试本屏四个角 */
  const area = here.workArea;
  candidates.push(
    { x: area.x + 24, y: area.y + 24 },
    { x: area.x + area.width - size.width - 24, y: area.y + 24 },
    { x: area.x + 24, y: area.y + area.height - size.height - 24 },
    { x: area.x + area.width - size.width - 24, y: area.y + area.height - size.height - 24 },
  );
  for (const p of candidates) {
    const cand = { x: Math.round(p.x), y: Math.round(p.y), width: size.width, height: size.height };
    if (!rectsIntersect(regionRect, cand)) {
      try {
        wallWindow.setBounds(cand);
        saveWallBounds();
        return { overlap: true, moved: true };
      } catch (err) {
        return { overlap: true, moved: false };
      }
    }
  }
  /* 整屏都是选区（或哪儿都躲不开）：挪不了，交给前端提示 */
  return { overlap: true, moved: false };
}

async function startSnip(opts) {
  if (snipJob) return { ok: false, error: '正在选区域：先把这一次框完（Esc 取消）' };
  const display = snipDisplayOf(opts);
  const state = hideForSnip();
  /* 藏完等一帧：hide() 是同步返回的，屏幕上真正撤下去要等 DWM 合成 */
  await new Promise((r) => setTimeout(r, SNIP_SETTLE_MS));
  const bounds = display.bounds;
  let resolve = () => {};
  const done = new Promise((res) => { resolve = res; });
  let win = null;
  try {
    win = new BrowserWindow({
      x: bounds.x,
      y: bounds.y,
      width: bounds.width,
      height: bounds.height,
      show: false,
      frame: false,
      /* 全透明：不铺冻结图，主播看到的就是真实桌面（要框的那块屏幕是活的） */
      transparent: true,
      backgroundColor: '#00000000',
      resizable: false,
      movable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      alwaysOnTop: true,
      hasShadow: false,
      title: '选择屏幕区域',
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        nodeIntegration: false,
        contextIsolation: true,
        spellcheck: false,
        backgroundThrottling: false,
      },
    });
  } catch (err) {
    restoreAfterSnip(state);
    return { ok: false, error: '开不了区域选择窗口：' + (err && err.message ? err.message : String(err)) };
  }
  snipWin = win;
  snipJob = { resolve, state, display };
  try {
    win.setAlwaysOnTop(true, 'screen-saver');
    win.setSkipTaskbar(true);
  } catch (err) { /* 老 Electron 忽略 */ }
  win.once('ready-to-show', () => { showSnipWindow(); });
  win.on('closed', () => {
    if (snipWin === win) snipWin = null;
    if (snipJob) finishSnip({ ok: false, canceled: true });
  });
  win.loadFile(path.join(__dirname, 'snip.html')).catch((err) => {
    finishSnip({ ok: false, error: '区域选择页打不开：' + (err && err.message ? err.message : String(err)) });
  });
  return done;
}

/* 数据根目录：与后端 src/config/settings.py 的 _resolve_root() 用同一套优先级
 * （LIVESTREAM_DATA_DIR > portable 目录 > 安装目录（可写时）> %APPDATA%\LivestreamAssistant）。
 * 以前托盘「数据目录」和 app-info 都写死 %APPDATA%\LivestreamAssistant：打包版数据其实跟
 * 安装目录走，点开是个空文件夹，主播以为数据丢了。
 */
function dataRoot() {
  const envDir = String(process.env.LIVESTREAM_DATA_DIR || '').trim();
  if (envDir) return path.resolve(envDir);
  const portable = String(process.env.PORTABLE_EXECUTABLE_DIR || '').trim();
  if (portable) return path.resolve(portable);
  const writable = (dir) => {
    try { fs.mkdirSync(dir, { recursive: true }); fs.accessSync(dir, fs.constants.W_OK); return true; }
    catch { return false; }
  };
  if (!isDev) {
    const exeDir = path.dirname(app.getPath('exe'));
    if (writable(path.join(exeDir, 'data'))) return exeDir;
  }
  return path.join(app.getPath('appData'), 'LivestreamAssistant');
}

function dataDir() {
  return path.join(dataRoot(), 'data');
}

function trayMenuTemplate() {
  const visible = !!(mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible());
  return [
    { label: '显示界面', click: showMainWindow },
    { label: '隐藏到托盘', enabled: visible, click: () => hideToTray(false) },
    { type: 'separator' },
    { label: '最小化到托盘', type: 'checkbox', checked: prefs.closeToTray, click: (item) => setPrefs({ closeToTray: item.checked }) },
    { label: '启动时直接收到托盘', type: 'checkbox', checked: prefs.startMinimized, click: (item) => setPrefs({ startMinimized: item.checked }) },
    { type: 'separator' },
    { label: '数据目录', click: () => { void shell.openPath(dataDir()); } },
    { label: '退出', click: () => { quitting = true; app.quit(); } },
  ];
}

function refreshTrayMenu() {
  if (!tray) return;
  try { tray.setContextMenu(Menu.buildFromTemplate(trayMenuTemplate())); } catch (err) { console.warn('[tray] 菜单创建失败:', err); }
}

function createTray() {
  if (tray) return;
  const img = trayImage();
  console.log('[tray] 图标: ' + (iconPath('tray.png') || iconPath('icon.ico') || iconPath('icon.png') || '(未找到)'));
  if (!img) console.warn('[tray] 未找到托盘图标（build/tray.png / icon.ico），托盘将不可见');
  tray = new Tray(img || nativeImage.createEmpty());
  tray.setToolTip('直播助手');
  refreshTrayMenu();
  tray.on('click', () => {
    if (mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible() && !mainWindow.isMinimized()) hideToTray(false);
    else showMainWindow();
  });
  tray.on('double-click', showMainWindow);
}

/* ───────────────────────── IPC ───────────────────────── */

/* ───────── 画面捕捉：采集源队列（2026-12 用户：「增加一组 画面捕捉」）─────────
 * 渲染进程调 getDisplayMedia 之前先 capture-pick 说明「要哪一路」，这里按 target
 * （主界面 / 绿幕窗口，两个渲染进程）各存一条，主进程的 setDisplayMediaRequestHandler 消费它。
 * 12 秒过期：主播点开弹窗又取消时，别把下一轮「投屏」的请求也带到那个源上。
 * 放在模块顶层（不在 app.whenReady 的块里）是因为 registerIpc 里的 capture-pick 也要用它。 */
const CAPTURE_PICK_TTL = 12000;
let capturePicks = [];

function pushCapturePick(pick) {
  const p = pick && typeof pick === 'object' ? pick : {};
  const mode = p.mode === 'window' ? 'window' : (p.mode === 'screen' ? 'screen' : '');
  const id = String(p.id || '').trim().slice(0, 200);
  const name = String(p.name || '').trim().slice(0, 200);
  const displayId = Math.round(Number(p.displayId) || 0);
  const target = p.target === 'wall' ? 'wall' : 'app';
  if (!mode) return false;
  /* 选了窗口却没给 id 也没给标题：别塞进队列，否则下一次 getDisplayMedia 会被它带到主屏 */
  if (mode === 'window' && !id && !name) return false;
  const now = Date.now();
  capturePicks = capturePicks.filter((x) => now - x.ts < CAPTURE_PICK_TTL).slice(-7);
  capturePicks.push({ mode, id, name, displayId, target, ts: now });
  return true;
}

/* 队列里那一项 → desktopCapturer 的源。窗口 id 每次重启都会变，所以找不到 id 时按标题兜底。 */
async function resolveCapturePick(pick) {
  if (!pick) return null;
  const sources = await desktopCapturer.getSources({ types: ['screen', 'window'], thumbnailSize: { width: 0, height: 0 } });
  if (pick.mode === 'window') {
    const byId = pick.id ? sources.find((s) => String(s.id) === pick.id) : null;
    if (byId) return byId;
    if (pick.name) return sources.find((s) => String(s.name || '').trim() === pick.name) || null;
    return null;
  }
  const screens = sources.filter((s) => String(s.id).startsWith('screen:'));
  return screens.find((s) => String(s.display_id) === String(pick.displayId)) || screens[0] || sources[0] || null;
}

function registerIpc() {
  ipcMain.handle('window-minimize', () => {
    if (!mainWindow) return;
    if (prefs.closeToTray) hideToTray(false);
    else mainWindow.minimize();
  });
  ipcMain.handle('window-maximize', () => {
    if (!mainWindow) return false;
    if (mainWindow.isMaximized()) mainWindow.unmaximize();
    else mainWindow.maximize();
    return mainWindow.isMaximized();
  });
  ipcMain.handle('window-close', () => { if (mainWindow) mainWindow.close(); });
/* 渲染进程换主题时顺手记住并换掉窗口底色：下次开窗、缩放、最小化还原都不会闪白 */
ipcMain.handle('window-theme', (_e, theme) => {
  const name = theme === 'dark' ? 'dark' : 'light';
  prefs.theme = name;
  savePrefs();
  try {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.setBackgroundColor(WINDOW_BG[name]);
  } catch (err) {
    console.warn('[window-theme] 换窗口底色失败:', err);
  }
  return name;
});
  ipcMain.handle('window-quit', () => { quitting = true; app.quit(); });

  ipcMain.handle('select-directory', async () => {
    const res = await dialog.showOpenDialog(mainWindow || undefined, { properties: ['openDirectory'] });
    if (res.canceled || !res.filePaths.length) return null;
    return res.filePaths[0];
  });
  ipcMain.handle('select-files', async (_e, options) => {
    const opts = options && typeof options === 'object' ? options : {};
    const res = await dialog.showOpenDialog(mainWindow || undefined, {
      properties: ['openFile', 'multiSelections'],
      filters: Array.isArray(opts.filters) ? opts.filters : undefined,
    });
    if (res.canceled) return [];
    return res.filePaths;
  });
  ipcMain.handle('open-external', async (_e, url) => {
    if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return false;
    await shell.openExternal(url);
    return true;
  });
  /* ───────── 画面捕捉（全屏 / 窗口 / 截屏，2026-12 用户：「增加一组 画面捕捉」）─────────
   * 三个口子：
   *   capture-displays   显示器清单（id / 名字 / 物理分辨率 / 缩放 / 主屏），弹窗里列「显示器1 3840×2160」
   *   capture-windows    开着的窗口清单（desktopCapturer 的 window 源），弹窗里那个下拉框
   *   capture-pick       告诉下一次 getDisplayMedia 要哪一路（见 setupDisplayMedia 的队列）
   *   capture-screenshot 拍一张整屏静态图（截屏用），返回 dataURL + 物理宽高
   * 浏览器里没有这些接口，前端会退化成系统选择器（lib/screenCapture.js 里写着）。 */
  ipcMain.handle('capture-displays', () => {
    const primary = screen.getPrimaryDisplay();
    /* 分辨率按**物理像素**报（size 是 DIP，4K 屏 200% 缩放下只有 1920×1080）：
       主播截图里写的是 3840×2160，截屏拿到的也是物理像素，两边必须是同一个数。 */
    return screen.getAllDisplays().map((d, i) => {
      const sf = Number(d.scaleFactor) || 1;
      const w = Math.round(((d.size && d.size.width) || (d.bounds && d.bounds.width) || 0) * sf);
      const h = Math.round(((d.size && d.size.height) || (d.bounds && d.bounds.height) || 0) * sf);
      return {
        id: d.id,
        label: String(d.label || ''),
        width: Math.max(1, w),
        height: Math.max(1, h),
        scaleFactor: sf,
        primary: !!primary && d.id === primary.id,
        index: i,
      };
    });
  });
  ipcMain.handle('capture-windows', async () => {
    try {
      const sources = await desktopCapturer.getSources({ types: ['window'], thumbnailSize: { width: 0, height: 0 } });
      return sources
        .filter((s) => String(s.name || '').trim())
        .map((s) => ({ id: String(s.id), name: String(s.name).trim().slice(0, 120) }))
        .slice(0, 80);
    } catch (err) {
      console.warn('[capture] 列举窗口失败：' + (err && err.message ? err.message : err));
      return [];
    }
  });
  ipcMain.handle('capture-pick', (_e, pick) => pushCapturePick(pick));
  /* 「全屏」图层加好后问一句：直播窗口是不是就在这块屏上（是就挪到别的屏 / 告诉前端挪不开） */
  ipcMain.handle('capture-avoid-wall', (_e, displayId) => avoidWallOnDisplay(displayId));
  ipcMain.handle('capture-screenshot', async (_e, opts) => {
    const o = opts && typeof opts === 'object' ? opts : {};
    const displayId = Math.round(Number(o.displayId) || 0);
    /* 目标尺寸 = 该显示器的物理像素（缩放在 scaleFactor 里）；4K 屏一张 PNG 约几 MB，
       给个 4096 的硬上限防止某些虚拟显示器报出离谱的分辨率把内存吃光。 */
    const maxSide = 4096;
    let wantW = Math.max(1, Math.min(maxSide, Math.round(Number(o.width) || 0)));
    let wantH = Math.max(1, Math.min(maxSide, Math.round(Number(o.height) || 0)));
    if (!wantW || !wantH) {
      const d = screen.getAllDisplays().find((x) => x.id === displayId) || screen.getPrimaryDisplay();
      const sf = Number(d.scaleFactor) || 1;
      wantW = Math.max(1, Math.min(maxSide, Math.round(((d.size && d.size.width) || 1920) * sf)));
      wantH = Math.max(1, Math.min(maxSide, Math.round(((d.size && d.size.height) || 1080) * sf)));
    }
    try {
      const sources = await desktopCapturer.getSources({
        types: ['screen'],
        thumbnailSize: { width: wantW, height: wantH },
      });
      const hit = sources.find((s) => String(s.display_id) === String(displayId)) || sources[0];
      if (!hit || !hit.thumbnail || hit.thumbnail.isEmpty()) {
        return { ok: false, error: '没拍到屏幕画面（系统采集被拦住了）' };
      }
      const size = hit.thumbnail.getSize();
      return {
        ok: true,
        dataUrl: hit.thumbnail.toDataURL(),
        width: Math.max(1, Math.round(size.width || wantW)),
        height: Math.max(1, Math.round(size.height || wantH)),
      };
    } catch (err) {
      const msg = err && err.message ? err.message : String(err);
      console.warn('[capture] 截图失败：' + msg);
      return { ok: false, error: '截图失败：' + msg };
    }
  });

  /* 区域选择层（见 startSnip 上面的长注释）：start 等到主播框完 / 取消才返回。
   * confirm / cancel 只认覆盖层那个窗口发来的消息，主界面调用一律不接。 */
  ipcMain.handle('snip-start', async (e, opts) => {
    if (snipWin && !snipWin.isDestroyed() && e.sender === snipWin.webContents) return { ok: false, error: '正在选区域' };
    return startSnip(opts);
  });
  /* 完成：把窗口 CSS 像素的选区换算成这块显示器的相对坐标（0~1）交回去。
   * 用相对坐标是因为「抓到的流」在画布预览和绿幕窗口里分辨率可能不同（DPI / 缩放），
   * 相对坐标两边都能按自己拿到的 videoWidth/videoHeight 还原。 */
  ipcMain.handle('snip-confirm', (e, payload) => {
    if (!snipJob || !snipWin || snipWin.isDestroyed() || e.sender !== snipWin.webContents) return false;
    const p = payload && typeof payload === 'object' ? payload : {};
    const bounds = snipJob.display.bounds;
    const r = SnipGeom.clampRect(p, bounds.width, bounds.height);
    if (r.width < 6 || r.height < 6) return false;
    const rect = {
      x: Number((r.x / bounds.width).toFixed(5)),
      y: Number((r.y / bounds.height).toFixed(5)),
      w: Number((r.width / bounds.width).toFixed(5)),
      h: Number((r.height / bounds.height).toFixed(5)),
    };
    /* 选区和直播窗口重叠时把直播窗口挪开，别让它自己拍自己 */
    const avoid = avoidWallOverlap({
      x: bounds.x + r.x,
      y: bounds.y + r.y,
      width: r.width,
      height: r.height,
    });
    finishSnip({
      ok: true,
      mode: 'region',
      displayId: snipJob.display.id,
      rect,
      wallMoved: avoid.moved,
      wallOverlap: avoid.overlap,
      width: r.width,
      height: r.height,
    });
    return true;
  });
  ipcMain.handle('snip-cancel', (e) => {
    if (!snipJob || !snipWin || snipWin.isDestroyed() || e.sender !== snipWin.webContents) return false;
    finishSnip({ ok: false, canceled: true });
    return true;
  });

  ipcMain.handle('open-path', async (_e, target) => {
    if (typeof target !== 'string' || !target) return false;
    /* 只放行「数据目录里已经存在的路径」。渲染层现在没有任何地方调它（preload 里留着
     * livestream.openPath 只是备着），但一个不设边界的 open-path 等于给页面一个
     * 「用系统默认程序打开任意文件」的口子（能拉起 .exe / .bat / .lnk）。
     * 顺便把 shell.openPath 的返回值（空串=成功）如实回给调用方。 */
    const resolved = path.resolve(target);
    const root = dataRoot();
    if (!resolved.toLowerCase().startsWith(root.toLowerCase() + path.sep)) return false;
    if (!fs.existsSync(resolved)) return false;
    const err = await shell.openPath(resolved);
    if (err) console.warn('[livestream] 打开路径失败：', resolved, err);
    return err === '';
  });
  ipcMain.handle('backend-status', async () => ({
    running: await checkBackendRunning(),
    exe: getBackendExePath(),
    error: backendError,
    port: PORT,
    isDev,
  }));
  ipcMain.handle('start-backend', async () => {
    const started = await startBackend();
    if (!started) return { ok: false, error: backendError };
    const ready = await waitForBackend(20);
    return ready ? { ok: true } : { ok: false, error: backendError || '启动超时' };
  });
  /* 绿幕播放窗口：主界面的「打开/关闭绿幕窗口」和窗口自己的 Esc / 双击都走这几个口 */
  ipcMain.handle('video-wall-open', (_e, opts) => createVideoWall(opts));
  ipcMain.handle('video-wall-close', () => { closeVideoWall(); return wallState(); });
  ipcMain.handle('video-wall-status', () => wallState());
  ipcMain.handle('video-wall-set', (_e, patch) => {
    const p = patch && typeof patch === 'object' ? patch : {};
    if (typeof p.onTop === 'boolean') applyWallOnTop(p.onTop);
    /* visible=false 只是藏起来（hide），不销毁窗口——直播伴侣里那个「窗口捕获」源一销毁就掉了，
       主播回来还得重新选；再打开时 createVideoWall() 对已存在的窗口走 showInactive()，同一个源又回来 */
    if (wallWindow && !wallWindow.isDestroyed() && typeof p.visible === 'boolean') {
      setWallVisible(p.visible);
    }
    if (wallWindow && !wallWindow.isDestroyed() && p.bounds && typeof p.bounds === 'object') {
      try { wallWindow.setBounds(p.bounds); } catch { /* 非法的 bounds 忽略 */ }
    }
    /* 「播放器 › 画面宽高」：只改尺寸，位置不动（setSize 不碰 x / y）。
       这也是画布比例的唯一权威来源——换了横竖屏，比例锁跟着换。 */
    if (wallWindow && !wallWindow.isDestroyed()) {
      const w = Number(p.width);
      const h = Number(p.height);
      if (w >= WALL_MIN.width && h >= WALL_MIN.height) {
        setWallAspect(w, h);
        try { wallWindow.setSize(Math.round(w), Math.round(h)); } catch { /* 忽略非法尺寸 */ }
      }
      fixWallRatio();
    }
    return wallState();
  });

  ipcMain.handle('prefs-get', () => ({ ...prefs }));
  ipcMain.handle('prefs-set', (_e, patch) => setPrefs(patch));
  ipcMain.handle('app-info', () => ({
    version: app.getVersion(),
    isDev,
    platform: process.platform,
    dataDir: dataDir(),
  }));
}

/* ───────────────────────── 生命周期 ───────────────────────── */

if (!app.requestSingleInstanceLock()) {
  /* 第二个实例：不静默退出（2026-12-13「双击没反应」要能在日志里看出来） */
  shellLog('[start] 已有实例在运行（single instance lock 没拿到），本次启动退出；请从托盘图标打开旧窗口');
  app.quit();
} else {
  app.on('second-instance', () => { showMainWindow(); });

  /* 投屏 / 画面捕捉（getDisplayMedia）的源选择器（2026-12）：Electron 里 <video> 想拿屏幕画面，
   * 必须由主进程给一个 source，否则 getDisplayMedia 直接 NotAllowedError——「投屏素材在直播窗口
   * 一片黑」的根因就是这个。
   *
   * 画面捕捉（全屏 / 窗口）需要「抓主播指定的那一路」：渲染进程在调用 getDisplayMedia 之前
   * 先走 capture-pick 把源放进队列，这里取出队列里属于同一 target（主界面 / 绿幕窗口）的那一条；
   * 队列空（老的「投屏」图层、或主播直接点系统选择器）时退回「主屏」，保证素材至少能上播。
   * useSystemPicker 只在 macOS 15+ 生效（Electron 45 的文档口径），Windows 上这段一定被调用。 */
  function setupDisplayMedia() {
    try {
      const ses = session.defaultSession;
      if (!ses || typeof ses.setDisplayMediaRequestHandler !== 'function') return;
      ses.setDisplayMediaRequestHandler(async (request, callback) => {
        try {
          /* 绿幕窗口加载的是 /wall（另一个渲染进程）：主界面和它各开各的流，按 target 分发，
             否则「绿幕窗口重建场景」会把主界面刚 pick 的那一路吃掉。 */
          const url = String((request && request.frame && request.frame.url) || '');
          const target = url.indexOf('/wall') >= 0 ? 'wall' : 'app';
          const now = Date.now();
          capturePicks = capturePicks.filter((p) => now - p.ts < CAPTURE_PICK_TTL);
          const at = capturePicks.findIndex((p) => p.target === target);
          const pick = at >= 0 ? capturePicks.splice(at, 1)[0] : null;
          let chosen = null;
          if (pick) {
            try { chosen = await resolveCapturePick(pick); } catch (err) {
              console.warn('[capture] 指定的采集源不可用：' + (err && err.message ? err.message : err));
            }
          }
          if (!chosen) {
            const sources = await desktopCapturer.getSources({ types: ['screen', 'window'] });
            const mains = sources.filter((s) => String(s.id).startsWith('screen:'));
            chosen = mains[0] || sources[0];
          }
          if (!chosen) { callback({}); return; }
          callback({ video: chosen });
        } catch (err) {
          console.warn('[wall] 投屏源拿不到：' + (err && err.message ? err.message : err));
          callback({});
        }
      }, { useSystemPicker: true });
    } catch (err) {
      console.warn('[wall] 投屏选择器注册失败：' + (err && err.message ? err.message : err));
    }
  }

  app.whenReady().then(async () => {
    shellLog('[start] version=' + app.getVersion() + ' packaged=' + app.isPackaged + ' platform=' + process.platform);
    shellLog('[start] exe=' + process.execPath);
    shellLog('[start] resources=' + process.resourcesPath + ' userData=' + app.getPath('userData'));
    if (process.platform === 'win32') app.setAppUserModelId('com.livestream.live');
    Menu.setApplicationMenu(null);
    setupDisplayMedia();
    loadPrefs();
    await resolveAppUrl();   // 先定端口（打包版随机），spawn / 健康检查都依赖它
    registerIpc();
    const backendExe = getBackendExePath();
    shellLog('[start] port=' + PORT + ' backend=' + (backendExe || '(未找到 livestream-server.exe)'));
    /* 先把窗口开出来（启动页），别再让「服务还没起来」表现成「双击没反应」 */
    createWindow({ splash: !isDev });
    createTray();
    if (!isDev) {
      const spawned = await startBackend();
      shellLog('[start] backend spawn=' + spawned + (backendError ? ' (' + backendError + ')' : ''));
      const ready = await waitForBackend(40);
      shellLog('[start] backend ready=' + ready);
      if (ready) {
        loadMainUrl();
      } else {
        showBootPage('error', backendError || '本地服务在 60 秒内没有起来（端口 ' + PORT + '）');
      }
    }
    /* 开发模式：createWindow 里已经 loadURL(dev) 了，这里不再重复加载 */
    app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) createWindow(); });
  }).catch((err) => {
    shellLog('[start] FATAL ' + (err && err.stack ? err.stack : err));
    try {
      dialog.showErrorBox('直播助手启动失败', (err && err.message ? err.message : String(err))
        + '\n\n日志：' + SHELL_LOG_PATH);
    } catch (e2) { /* 对话框都弹不出来就只剩日志 */ }
  });

  app.on('window-all-closed', () => {
    // 托盘常驻：不因关窗退出（非 Windows 也保持一致，退出走托盘菜单）
  });

  /* 退出前先停播：只拦第一次，停完再 app.quit() 时这次进来直接放行。
   * 加 2 秒硬上限——后端卡死也不能让主播关不掉程序。 */
  let quitPlaybackStopped = false;
  app.on('before-quit', (event) => {
    quitting = true;
    if (quitPlaybackStopped) return;
    quitPlaybackStopped = true;
    event.preventDefault();
    const stop = Promise.race([
      stopPlaybackBeforeQuit(),
      new Promise((resolve) => setTimeout(resolve, 2000)),
    ]);
    stop.finally(() => app.quit());
  });

  app.on('will-quit', () => { stopBackend(); });
}
