/* 打包版「用户数据」落点：<安装目录>\gui，不再往 %APPDATA%\livestream-assistant-gui 写。
 *
 * Electron 默认把 userData 放在 %APPDATA%\<package.json name>（本项目是 livestream-assistant-gui），
 * 里面是 Chromium 的 Cache / Local Storage / Preferences 和外壳的 prefs.json。装一次软件
 * 就在 C 盘用户目录里凭空多一个目录，而且拷走整个安装目录也带不走窗口记忆、登录态。
 * 这里把它改成跟 data\、backend\ 一样挂在安装目录下，安装目录整体拷走就换机器。
 *
 * 只读安装位置（Program Files 之类）没法写，退回 %APPDATA%\LivestreamAssistant\gui ——
 * 和后端 src/config/settings.py 的回退根是同一个（LivestreamAssistant），不再多出一个目录名。
 *
 * 纯函数 + fs（main.cjs 里 require('electron')，
 * 测试进程里没法加载）。
 */
'use strict';

const fs = require('fs');
const path = require('path');

const GUI_DIR_NAME = 'gui';             // <安装目录>\gui
const LEGACY_ROOT_NAME = 'LivestreamAssistant'; // 只读安装目录时的回退根：%APPDATA%\LivestreamAssistant

/* 真往目录里写一个探针文件再删——只看 access(W_OK) 不够：Program Files 这类位置
 * 目录本身可读、提权后才可写，探针才是唯一可靠的判断（与 settings._writable_dir 同款）。 */
function isWritableDir(dir) {
  try {
    fs.mkdirSync(dir, { recursive: true });
    const probe = path.join(dir, '.livestream-write-test');
    fs.writeFileSync(probe, '');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}

/* 算 userData 该放哪儿。返回 null 表示「别动，用 Electron 默认」——开发模式
 * （npm run electron）不把 profile 塞进源码树，仍旧用 %APPDATA%\livestream-assistant-gui。
 *
 * 打包版优先级：portable 单文件 exe 所在目录 > 安装目录（可写时）> %APPDATA%\LivestreamAssistant。
 * portable 必须单独处理：它的主程序每次解包到 %TEMP% 再跑，profile 跟着临时目录走等于
 * 每次启动都是新机器（窗口位置、缓存全丢），要用启动器设的 PORTABLE_EXECUTABLE_DIR。
 */
function shellDataDir(opts, writable = isWritableDir) {
  const options = opts || {};
  if (!options.isPackaged) return null;
  const candidates = [];
  const portable = String(options.portableDir || '').trim();
  if (portable) candidates.push(path.join(path.resolve(portable), GUI_DIR_NAME));
  const exePath = String(options.exePath || '').trim();
  if (exePath) candidates.push(path.join(path.dirname(exePath), GUI_DIR_NAME));
  for (const dir of candidates) {
    if (writable(dir)) return dir;
  }
  const appData = String(options.appDataDir || '').trim();
  return path.join(appData, LEGACY_ROOT_NAME, GUI_DIR_NAME);
}

function samePath(a, b) {
  const norm = (p) => path.resolve(p).replace(/[\\/]+$/, '').toLowerCase();
  return norm(a) === norm(b);
}

/* 目录里有没有东西。只看 existsSync 不够：shellDataDir() 的可写性探测会先把
 * <安装目录>\gui 建出来（空目录），上次搬迁失败后它就一直空着——把它当成
 * 「新 profile 已存在」就永远不会再搬了。 */
function hasEntries(dir) {
  try {
    return fs.readdirSync(dir).length > 0;
  } catch {
    return false;
  }
}

/* 老版本的 profile 在 %APPDATA%\livestream-assistant-gui：第一次启动新版时整个搬过来，
 * 搬完 C 盘那个目录就没了（主播要的「不要在 C 盘产生文件」）。
 *
 * 返回：moved / copied / kept（新目录里已经有东西，不覆盖）/ absent / same / failed。
 * 搬不动（旧版本还开着、文件被锁）就原样留着走新目录，绝不让启动失败。
 */
function adoptLegacyProfile(legacyDir, targetDir) {
  try {
    if (!legacyDir || !targetDir || samePath(legacyDir, targetDir)) return 'same';
    if (!fs.existsSync(legacyDir)) return 'absent';
    if (hasEntries(targetDir)) return 'kept';
    // 目标是个空目录（可写性探测建出来的 / 上次搬迁失败留下的）：删掉给搬迁让位
    try { fs.rmdirSync(targetDir); } catch { /* 不存在或删不掉，下面 rename 会自己报错 */ }
    fs.mkdirSync(path.dirname(targetDir), { recursive: true });
    try {
      fs.renameSync(legacyDir, targetDir);
      return 'moved';
    } catch {
      /* 跨盘符（安装目录在 D:）或文件被占用：复制一遍再删旧的 */
    }
    /* 先复制到临时目录、整目录 rename 到位：半途失败不会留下一个「看起来已迁移」的空壳
     * （空壳会让下一次启动直接走 kept 分支，把旧 profile 彻底丢掉）。 */
    const staging = targetDir + '.migrating';
    fs.rmSync(staging, { recursive: true, force: true });
    fs.cpSync(legacyDir, staging, { recursive: true });
    fs.renameSync(staging, targetDir);
    try {
      fs.rmSync(legacyDir, { recursive: true, force: true });
    } catch {
      /* 旧目录删不掉就留着，不影响使用 */
    }
    return 'copied';
  } catch {
    try { fs.rmSync(targetDir + '.migrating', { recursive: true, force: true }); } catch { /* ignore */ }
    return 'failed';
  }
}

module.exports = {
  GUI_DIR_NAME,
  LEGACY_ROOT_NAME,
  isWritableDir,
  shellDataDir,
  adoptLegacyProfile,
};
