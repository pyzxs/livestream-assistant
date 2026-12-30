/* 生产构建：node scripts/build.mjs */
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..');
process.chdir(root);

// 先确认前端依赖在不在。没装 node_modules 时，下面那句 import('vite') 只会抛
// ERR_MODULE_NOT_FOUND，看不出真正原因。这里提前判掉，给一条能直接照抄的命令。
const REQUIRED = ['vite', '@vitejs/plugin-vue', 'terser'];
const missing = REQUIRED.filter((name) => {
  try {
    createRequire(import.meta.url).resolve(name);
    return false;
  } catch (err) {
    return true;
  }
});
if (missing.length) {
  console.error('[build] 前端依赖没装：' + missing.join(', '));
  console.error('        在 ' + root + ' 下执行一次：npm install --ignore-scripts');
  process.exit(1);
}

const { build } = await import('vite');

await build({
  root,
  configFile: path.join(root, 'vite.config.js'),
  configLoader: 'runner',
  logLevel: 'info',
});

console.log('[build] 完成：' + path.join(root, 'dist'));
