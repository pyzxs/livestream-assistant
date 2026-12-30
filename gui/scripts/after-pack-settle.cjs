/* electron-builder 的 afterPack 钩子：等 LivestreamAssistant.exe「刚被写过」的那段时间过去。
 *
 * 2026-12-05 现场：electron-builder 在打包末尾要跑 rcedit 给 exe 写图标/版本信息
 *（--set-icon + --set-version-string），而那之前 asar 完整性那一步刚把同一个 exe
 * 整文件重写过。这台机器上「exe 被写过之后的约 12 秒内」rcedit 会报
 *     Fatal error: Unable to commit changes
 *（EndUpdateResource 提交时被文件过滤驱动/扫描挡住），electron-builder 只在 1 秒内
 * 连试 4 次就放弃，于是整条打包失败。
 *
 * 实测（对本机 win-unpacked\LivestreamAssistant.exe，连做 3 轮）：
 *   写完 1 字节后 rcedit 立刻跑 → 失败；1s 一次重试 → 第 6 次（约 11.8s）成功，
 *   三轮分别 11.76s / 11.89s / 11.82s，非常稳定。普通 CreateFile 在 0.01s 就能
 *   独占打开，所以没法用「能不能打开」来判断，只能按「距上次写入多久」等。
 *
 * 这里在 afterPack（electron-builder 的 rcedit 就在它之后）按 exe 的 mtime 补齐
 * 15s 静默期：asar 写完到 afterPack 之间已经过去了大半（还要拷 backend/），
 * 通常只多等几秒；exe 是旧的（重跑、增量）就一秒都不等。
 */
'use strict';

const fs = require('fs');
const path = require('path');

/** 距上次写入至少静默这么久再让 rcedit 动手（实测窗口 11.8s，留 3s 余量）。 */
const SETTLE_MS = 15000;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** 还要等多少毫秒；负数/已过期返回 0。 */
function settleDelayMs(mtimeMs, nowMs = Date.now(), settleMs = SETTLE_MS) {
  return Math.max(0, settleMs - (nowMs - mtimeMs));
}

async function afterPack(context) {
  if (process.platform !== 'win32') {
    return;
  }
  const productName = context.packager.appInfo.productFilename;
  const exe = path.join(context.appOutDir, productName + '.exe');
  let mtimeMs;
  try {
    mtimeMs = fs.statSync(exe).mtimeMs;
  } catch (err) {
    console.warn('  ! afterPack：找不到 ' + exe + '（' + err.code + '），跳过写入静默期');
    return;
  }
  const wait = settleDelayMs(mtimeMs, Date.now());
  if (wait <= 0) {
    return;
  }
  console.log('  * ' + productName + '.exe 刚被写过，等 ' + (wait / 1000).toFixed(1) + 's 让文件过滤驱动放行（rcedit 否则报 Unable to commit changes）');
  await sleep(wait);
}

module.exports = afterPack;
module.exports.SETTLE_MS = SETTLE_MS;
module.exports.settleDelayMs = settleDelayMs;