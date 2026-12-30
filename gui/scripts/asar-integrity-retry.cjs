/* electron-builder 在 Windows 上会「刚解压出来就整文件重写」那个 ~180 MB 的
 * LivestreamAssistant.exe：readFile → resedit 加 INTEGRITY/ELECTRONASAR 资源 → writeFile 覆盖。
 * 机器上有文件过滤驱动（杀软、Windows 搜索索引器、云盘同步）或 NTFS 写缓存还没刷完时，
 * 这次 open 会失败成
 *     x UNKNOWN: unknown error, open '...\win-unpacked\LivestreamAssistant.exe'
 * —— libuv 没映射的 Win32 错误码只报 UNKNOWN，看着像打包工具坏了，其实隔几秒同样的
 * 写入是成功的（2026-12-05 现场：构建失败后立刻手工 open r+ 就成功）。
 *
 * electron-builder 26.x 虽有 disableAsarIntegrity 开关，但关掉就会跳过 exe 的 asar 完整性
 * 资源写入、削弱防篡改；本项目仍保留完整性，并用预加载垫一层退避重试：只对 .exe 的
 * read/write、只对瞬时错误码重试；正常路径只多一次分支判断，行为不变。
 *
 * 用法：node -r <本文件> node_modules/electron-builder/cli.js ...（install.py 已接好）
 */
'use strict';

const fsp = require('fs/promises');

/** 这些错误码都可能是「别人正短暂占着这个文件」，等一下再来通常就好。 */
const TRANSIENT = new Set(['UNKNOWN', 'EBUSY', 'EACCES', 'EPERM', 'ETXTBSY', 'EAGAIN']);

/** 累计约 30s：过滤驱动扫描一般 1~5s，索引器/同步盘偶尔要十几秒。 */
const DELAYS = [1000, 2000, 4000, 8000, 15000];

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function isTransient(err) {
  return Boolean(err) && TRANSIENT.has(err.code);
}

function isExePath(path) {
  return typeof path === 'string' && path.toLowerCase().endsWith('.exe');
}

/**
 * 跑 fn，遇到瞬时错误按 delays 退避后重跑；非瞬时错误立刻抛，重试用完抛最后一个。
 * 注入 delays/sleep/log 是为了单测不真等 30 秒。
 */
async function retryAsync(fn, label, opts = {}) {
  const delays = opts.delays || DELAYS;
  const wait = opts.sleep || sleep;
  const log = opts.log || ((msg) => process.stderr.write(msg + '\n'));
  for (let i = 0; ; i += 1) {
    try {
      return await fn();
    } catch (err) {
      if (!isTransient(err) || i >= delays.length) {
        throw err;
      }
      log('  ! ' + label + ' 失败（' + err.code + '），' + delays[i] + 'ms 后重试（' + (i + 1) + '/' + delays.length + '）：' + err.message);
      await wait(delays[i]);
    }
  }
}

/** 把 fs/promises 的 readFile/writeFile 换成带重试的版本（对 .exe 才生效）。 */
function install() {
  for (const name of ['readFile', 'writeFile']) {
    const original = fsp[name];
    if (typeof original !== 'function' || original.__livestreamRetry) {
      continue;
    }
    const wrapped = function patched(path, ...rest) {
      if (!isExePath(path)) {
        return original.call(this, path, ...rest);
      }
      return retryAsync(() => original.call(this, path, ...rest), name);
    };
    wrapped.__livestreamRetry = true;
    fsp[name] = wrapped;
  }
}

install();

module.exports = { DELAYS, TRANSIENT, install, isExePath, isTransient, retryAsync };
