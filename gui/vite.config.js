import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

// 开发：/api、/ws、/health 代理到本地 18765 的 Python 服务（Electron 开发模式也连这个端口）。
// 生产：Electron 直接用 http://127.0.0.1:18765 加载页面，页面由 Python 后端托管 dist/。
// base './' 让产物里资源走相对路径，直接 file:// 打开也能跑。
export default defineConfig({
  plugins: [vue()],
  base: './',
  // Vue 的 esm-bundler 构建要靠 bundler 注入这三个编译期开关；不注入的话运行时会打印
  // 「Feature flags ... are not explicitly defined」并且无法 tree-shake 掉调试分支。
  define: {
    __VUE_OPTIONS_API__: 'true',
    __VUE_PROD_DEVTOOLS__: 'false',
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false',
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    minify: 'terser',
    chunkSizeWarningLimit: 1500,
  },
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      '/api': { target: 'http://127.0.0.1:18765', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:18765', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:18765', ws: true },
    },
  },
});
