#!/usr/bin/env node
/* 拉起 Electron 外壳（`npm run electron` / `npm run electron:dev` 的实际入口）。
 *
 * 为什么要有这一层：部分宿主终端会把 ELECTRON_RUN_AS_NODE=1 继承给子进程
 *（Electron 应用的内嵌终端、某些 IDE / CI 包装器都会这么干）。此时 electron.exe 退化成 Node：
 *   require('electron') 解析到 npm 包（只导出一个 electron.exe 路径字符串）→ app 为 undefined
 *   → 主进程在 `const isDev = !app.isPackaged` 处崩：
 *     TypeError: Cannot read properties of undefined (reading 'isPackaged')
 * 这里显式删掉这个变量再 spawn，保证一定是真正的 Electron 主进程；同时把被忽略的变量打出来，
 * 方便发现到底是哪个宿主在污染环境（main.cjs 顶部的守卫也还在，两道防线）。
 */
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const guiRoot = path.resolve(here, '..');
const require = createRequire(import.meta.url);

let electronPath;
try {
  electronPath = require('electron'); // CommonJS 包：导出 electron.exe 的绝对路径
} catch (err) {
  console.error('[launch] 读取 electron 包或下载二进制失败：' + err.message);
  console.error('         cd gui && npm install --ignore-scripts');
  console.error('         再执行 node node_modules\\electron\\install.js（国内可先设 ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/）');
  process.exit(1);
}
if (typeof electronPath !== 'string' || !existsSync(electronPath)) {
  console.error('[launch] electron 二进制缺失（Electron 42+ 不再在 npm install 时自动下载）：' + electronPath);
  console.error('         cd gui && node node_modules/electron/install.js');
  console.error('         下载失败可设 ELECTRON_MIRROR（例如 https://npmmirror.com/mirrors/electron/）');
  process.exit(1);
}

const env = { ...process.env };
const ignored = [];
for (const key of ['ELECTRON_RUN_AS_NODE']) {
  if (env[key] !== undefined) {
    ignored.push(key + '=' + env[key]);
    delete env[key];
  }
}
if (ignored.length) {
  console.warn('[launch] 已忽略继承来的环境变量：' + ignored.join('、') + '（否则 electron 会退化成 Node 模式）');
}

// 额外参数：npm run electron -- --inspect=9229
const args = process.argv.slice(2);
const target = args.length ? args : [guiRoot];

const child = spawn(electronPath, target, { stdio: 'inherit', windowsHide: false, cwd: guiRoot, env });
child.on('error', (err) => {
  console.error('[launch] 启动 electron 失败：' + err.message);
  process.exit(1);
});
child.on('close', (code, signal) => {
  if (signal) {
    console.error('[launch] electron 被信号终止：' + signal);
    process.exit(1);
  }
  process.exit(code === null ? 1 : code);
});
for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, () => { if (!child.killed) child.kill(sig); });
}