/* 渲染进程桥：contextIsolation=true，只暴露必要能力 */
'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  isElectron: true,
  platform: process.platform,

  // 窗口
  minimize: () => ipcRenderer.invoke('window-minimize'),
  maximize: () => ipcRenderer.invoke('window-maximize'),
  close: () => ipcRenderer.invoke('window-close'),
  /* 'light' | 'dark'：只换无边框窗口的底色（和界面主题保持一致，避免开窗白闪） */
  setWindowTheme: (theme) => ipcRenderer.invoke('window-theme', theme),
  quit: () => ipcRenderer.invoke('window-quit'),

  // 系统能力
  selectDirectory: () => ipcRenderer.invoke('select-directory'),
  selectFiles: (options) => ipcRenderer.invoke('select-files', options),
  openExternal: (url) => ipcRenderer.invoke('open-external', url),
  openPath: (target) => ipcRenderer.invoke('open-path', target),

  // 外壳偏好（最小化到托盘：关窗/最小化隐藏到托盘 / 启动最小化）
  getPrefs: () => ipcRenderer.invoke('prefs-get'),
  setPrefs: (patch) => ipcRenderer.invoke('prefs-set', patch),

  /* 绿幕播放窗口（音画同步）：独立无边框窗口，直播伴侣用「窗口捕获 + 色度抠像」抓它。
   * open(opts) 的 opts.onTop 改置顶、opts.focus === false 只开不抢焦点；返回 { open, visible, alwaysOnTop, bounds }。
   * onClosed(fn) 是窗口被关掉（Esc / 双击 / 系统关闭）时的回调，返回取消订阅函数。 */
  videoWall: {
    open: (opts) => ipcRenderer.invoke('video-wall-open', opts),
    close: () => ipcRenderer.invoke('video-wall-close'),
    status: () => ipcRenderer.invoke('video-wall-status'),
    set: (patch) => ipcRenderer.invoke('video-wall-set', patch),
    onClosed: (fn) => {
      const handler = () => { try { fn(); } catch { /* 渲染进程自己处理异常 */ } };
      ipcRenderer.on('video-wall-closed', handler);
      return () => ipcRenderer.removeListener('video-wall-closed', handler);
    },
    /* 窗口被藏 / 被露：页面收到 visible=false 就把视频暂停（否则声音继续放），
     * 收到 true 再从 0 秒重播（用户要求「重新显示窗口要重新开始播放」）。 */
    onVisibility: (fn) => {
      const handler = (_e, payload) => {
        try { fn(!(payload && payload.visible === false)); } catch { /* 渲染进程自己处理异常 */ }
      };
      ipcRenderer.on('video-wall-visibility', handler);
      return () => ipcRenderer.removeListener('video-wall-visibility', handler);
    },
  },

  /* 画面捕捉（2026-12 用户：「添加素材弹窗中，增加一组，画面捕捉」）：
   *   displays()      显示器清单（id / 名字 / 物理分辨率 / 缩放 / 是否主屏）
   *   windows()       开着的窗口清单（{ id, name }）
   *   pick(source)    告诉主进程「下一次 getDisplayMedia 要哪一路」——主进程的
   *                   setDisplayMediaRequestHandler 才能给出指定的那个源
   *   screenshot(opts) 拍一张整屏静态图：{ displayId, width, height } → { dataUrl, width, height }
   * 浏览器里没有 electronAPI，前端会退化成系统选择器（见 src/lib/screenCapture.js）。 */
  capture: {
    displays: () => ipcRenderer.invoke('capture-displays'),
    windows: () => ipcRenderer.invoke('capture-windows'),
    pick: (source) => ipcRenderer.invoke('capture-pick', source),
    screenshot: (opts) => ipcRenderer.invoke('capture-screenshot', opts),
    /* 全屏图层加好后：直播窗口如果就在这块屏上，能挪就挪到另一块屏，挪不开回 { overlap:true, moved:false } */
    avoidWall: (displayId) => ipcRenderer.invoke('capture-avoid-wall', displayId),
  },

  /* 屏幕区域选择（2026-12 用户：「不是截图，是截住这块屏幕」）：
   * 主进程先把本程序的窗口藏起来，再盖一层**全透明**的覆盖层，主播框一块屏幕；
   * 点「完成」后返回这块显示器的相对坐标，前端据此加一层实时区域捕捉（captureMode='region'）。
   * start() 一直等到主播点「完成」（或取消）才返回：
   *   { ok:true, mode:'region', displayId, rect:{x,y,w,h}（0~1）, width, height } /
   *   { ok:false, canceled:true } / { ok:false, error }
   * 覆盖层页面只用 confirm / cancel，主界面只用 start。 */
  snip: {
    start: (opts) => ipcRenderer.invoke('snip-start', opts),
    /* 交上去的是窗口 CSS 像素的选区；主进程换算成 0~1 的相对坐标 */
    confirm: (payload) => ipcRenderer.invoke('snip-confirm', payload),
    cancel: () => ipcRenderer.invoke('snip-cancel'),
  },

  // 内置服务
  backendStatus: () => ipcRenderer.invoke('backend-status'),
  startBackend: () => ipcRenderer.invoke('start-backend'),
  appInfo: () => ipcRenderer.invoke('app-info'),
});
