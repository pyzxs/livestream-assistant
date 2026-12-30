<template>
  <div class="window">
    <!-- ======================= 标题栏（无边框窗口拖拽区） =======================
         启动等待态没有外部标题栏（见下面的启动等待卡片）；进入主界面后才换成带版本 /
         健康度 / 最小化 / 最大化的完整标题栏 -->
    <header v-if="inApp" class="titlebar">
      <span class="header-logo">播</span>
      <span class="header-title">{{ APP_TITLE }}</span>
      <span class="header-version">v{{ version }}</span>
      <span class="header-health">
        <span class="health-dot" :class="healthDot"></span>
        <span class="health-text">{{ healthText }}</span>
        <button v-if="healthState === 'err' && isElectron" class="health-start-btn" @click="startBackendService">启动服务</button>
      </span>
      <span class="header-spacer"></span>
      <div class="header-controls">
        <button class="header-btn" :title="isElectron ? '最小化到托盘' : '最小化'" @click="winMinimize" v-html="ICON.winMin"></button>
        <button class="header-btn" title="最大化 / 还原" @click="winMaximize" v-html="ICON.winMax"></button>
        <button class="header-btn close" :title="isElectron ? '关闭到托盘' : '关闭'" @click="winClose" v-html="ICON.winClose"></button>
      </div>
    </header>

    <!-- ======================= 启动等待（连接本地服务、加载配置期间显示） ======================= -->
    <div v-if="!inApp" class="boot-wrap">
      <button class="header-btn close boot-close" :title="isElectron ? '退出软件' : '关闭'" @click="winQuit" v-html="ICON.winClose"></button>
      <div class="boot-card">
        <span class="boot-logo">播</span>
        <div class="boot-title">{{ APP_TITLE }}</div>
        <div class="boot-text">{{ bootText }}</div>
        <div class="boot-bar"><i></i></div>
        <div v-if="bootSlow" class="boot-actions">
          <button class="btn" @click="startBackendService">启动本地服务</button>
        </div>
      </div>
    </div>

    <!-- ======================= 主窗口 ======================= -->
    <template v-else>
      <div class="main">
        <!-- 单列菜单：图标在上、文字在下，不分组（2026-12 用户要求去掉分组与折叠） -->
        <aside class="sidebar">
          <div
            v-for="t in NAV_TABS"
            :key="t.key"
            class="nav-item"
            :class="{ active: state.tab === t.key }"
            :title="t.label"
            @click="switchTab(t.key)"
          >
            <span class="ico" v-html="t.icon"></span>
            <span class="txt">{{ t.label }}</span>
          </div>
        </aside>

        <!-- 工作区 -->
        <section class="workspace">
          <div class="topbar">
            <div class="page-title">
              <span class="t">{{ pageTitle }}</span>
              <span class="s">{{ pageSub }}</span>
            </div>
            <span class="spacer"></span>

            <span class="divider"></span>

            <span class="badge live" :class="broadcastAny ? 'ok' : 'mute'" :title="'播报状态：' + broadcastStatusText">
              {{ broadcastStatusText }}
            </span>
            <!-- 一颗「开始直播 / 停止直播」（2026-12 用户要求把「开始语音播报」「开始视频播报」合成一个）：
                 模式只看「启用视频直播」勾选——勾上 = 视频直播并自动显示直播窗口；
                 没勾 = 语音直播，不自动碰窗口（要看画面由旁边「显示窗口」手动打开）。
                 2026-12 用户：「开启启动视频直播，点击开始直播就是视频直播，不开启就是语音直播」。
                 话术轮播不跟着起来，要另点「实时话术」页的开始轮播。 -->
            <button
              class="btn"
              :class="liveOn ? 'danger' : 'primary'"
              :disabled="busyBroadcast"
              :aria-label="liveOn ? '停止直播' : '开始直播'"
              :title="liveOn ? '停止直播：播报器、回复任务、视频队列一起停，挂件窗口收起（窗口不销毁）' : '开始直播：勾选「启用视频直播」= 视频直播并自动显示直播窗口；没勾 = 语音直播，不自动开窗（要看画面请点「显示窗口」）'"
              @click="toggleLive"
            >
              <span v-html="liveOn ? ICON.stop : ICON.play"></span>
              {{ busyBroadcast ? '处理中…' : liveOn ? '停止直播' : '开始直播' }}
            </button>
            <!-- 2026-12 用户（截图圈住「开始直播」后面）：「把显示/隐藏窗口，移动到开始直播按钮后面」——
                 原来长在「直播间」卡片头，可那窗口是全软件共用的，放在顶栏才随时够得着。
                 隐藏走 hideWallWindow()（hide 不是 close：关掉直播伴侣的「窗口捕获」源就掉了）。 -->
            <button
              class="btn wall-toggle"
              :class="{ on: wallShown }"
              :disabled="busyWall"
              :aria-pressed="!!wallShown"
              :title="wallShown
                ? '点一下隐藏直播窗口（只是隐藏，直播伴侣里「窗口捕获」抓的还是它）'
                : '显示直播窗口（绿幕窗口）：看到什么就播什么'"
              @click="toggleWallWindow"
            >
              <span v-html="ICON.screen"></span>
              {{ wallShown ? '隐藏窗口' : '显示窗口' }}
            </button>
            <!-- 2026-12 用户要求去掉「停止当前声音」：顶栏喇叭、中控按钮都不再保留；要停用「暂停播放」 -->
            <span class="divider"></span>
            <button
              class="icon-btn theme-toggle"
              :title="theme === 'dark' ? '当前深色 · 切换到白天模式' : '当前浅色 · 切换到夜间模式'"
              @click="toggleTheme"
              v-html="theme === 'dark' ? ICON.sun : ICON.moon"
            ></button>
            <!-- 刷新界面（2026-12 用户截图：箭头指着主题图标，「在箭头图标后增加一个刷新图标，能够刷新当前界面」）：
                 先把没落盘的配置存掉，再整页重载。页签记在 localStorage.livestream.tab，重载后 enterApp() 会切回来，
                 所以刷新完还停在当前页；播报 / 监听 / 绿幕窗口在后端与独立窗口里，重载不会停它们。 -->
            <button
              class="icon-btn refresh-page"
              :disabled="refreshing"
              title="刷新界面：重新加载当前页面（会先保存未落盘的配置）"
              aria-label="刷新界面"
              @click="refreshPage"
              v-html="ICON.refresh"
            ></button>
            <!-- 恢复出厂（2026-12 用户要求：主题图标后面再加一个）：清本机配置/关键词/缓存/礼物动作/播报回复，
                 连同素材库的图片视频与直播场次一起清，配置回到出厂默认；克隆音色、备份保留。
                 破坏性且不可撤销，所以点了还要打字二次确认。 -->
            <button
              class="icon-btn factory-reset"
              :disabled="resetting"
              title="恢复出厂：清空配置、素材、缓存与直播场次"
              aria-label="恢复出厂"
              @click="factoryReset"
              v-html="ICON.factory"
            ></button>
          </div>

          <div class="tab-body">
            <!-- 2026-12 用户：「直播间数字人或直播窗口，或数字人管理中，数字人视频，进入页面都要等几秒
                 才能显示，显示后点击别的界面回来还是存在，一直显示」。
                 这两页里各嵌着 /wall 的 iframe（数字人实时画面）。KeepAlive 反激活会把子 DOM 挪进
                 游离容器，iframe 一脱离文档就被卸载 → WebRTC 断开；回来只能重新 load /wall、重新
                 做一次 offer 握手，那几秒就是它。所以「带视频的页」不走 KeepAlive，而是首次进去之后
                 常驻，切页只切显隐（v-show）：iframe 一直在文档里，会话不断，切回来就是现成的画面。
                 其余页照旧 KeepAlive —— ConsoleView / PlatformView / RealtimeView 等靠 onActivated /
                 onDeactivated 干活，全局改 v-show 会把它们弄退化（见 PINNED_TABS 的注释）。 -->
            <section
              v-for="p in PINNED_TABS"
              :key="'pin-' + p.key"
              v-show="state.tab === p.key"
              class="tab-pane"
            >
              <!-- 没进来过就不挂载：开机时不该为你没打开的页去建 LiveTalking 会话、预热绿幕窗口 -->
              <component :is="p.comp" v-if="pinnedOpened[p.key]" />
            </section>
            <!-- KeepAlive 里的 key 必须显式给（注释放外面：KeepAlive 只允许一个子节点，放里面会编译报错）：
                 模板编译会给 `v-if` 里的 <component :is> 自动补一个固定的 `key: 0`，而 KeepAlive
                 的缓存键就是 vnode.key（非空就用它，空才退回组件类型），于是所有页签共用同一个缓存键 0
                 —— 切到另一个页签时会命中上一个页签的缓存条目，把别的组件实例塞进新 vnode；
                 activate 里 patch(n1=旧页 vnode, n2=新页 vnode) 类型不一致 → unmount(n1, 旧页实例)，
                 旧页实例不是 KeepAlive、没有 ctx.deactivate → 控制台报
                 "t.ctx.deactivate is not a function"，DOM 跟着半截，再报一串
                 "Cannot set properties of null (setting 'textContent')"。
                 用页签名当 key：一页一条缓存，切走再切回还是同一个实例（KeepAlive 的本意）。 -->
            <KeepAlive>
              <component :is="currentView" :key="state.tab" v-if="!isPinnedTab(state.tab)" />
            </KeepAlive>
          </div>

          <div class="statusbar">
            <span class="cell clickable" title="打开中控台" @click="switchTab('console')">
              <span class="dot" :class="state.light.queueSize ? 'ok' : ''"></span>播报队列 <b>{{ state.light.queueSize || 0 }}</b>
            </span>
            <span class="cell clickable" :class="saveStatus.cls" :title="saveStatus.tip" @click="saveNowFromBar">
              <span class="dot" :class="saveStatus.dot"></span>{{ saveStatus.text }}
            </span>
            <span class="cell grow">{{ clockText }}</span>
          </div>
        </section>
      </div>
    </template>

    <!-- toast：同一条消息只占一行，重复出现时右侧显示 ×N（见 store.js 的 toast） -->
    <div id="toast-area">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="t.kind" title="点击关闭" @click="dismissToast(t.id)">
        <span class="toast-msg">{{ t.msg }}</span>
        <span v-if="t.count > 1" class="toast-count">×{{ t.count }}</span>
      </div>
    </div>

    <!-- modal -->
    <div v-if="modalState.current" class="modal-mask">
      <div class="modal" :style="{ width: (modalState.current.width || 440) + 'px' }">
        <div class="modal-head">
          {{ modalState.current.title || '提示' }}
          <button class="close" title="关闭" @click="modalClose(null)">×</button>
        </div>
        <div class="modal-body">
          <div v-if="modalState.current.text" class="hint" style="white-space: pre-wrap">{{ modalState.current.text }}</div>
          <!-- 字段可以有 when(值) 谓词：没选中的分支不渲染，但它的初值仍留在 values 里（比如切类型时别把已填的文本丢掉） -->
          <template v-for="(f, i) in modalState.current.fields || []" :key="i">
            <div v-if="modalFieldVisible(f)" class="row" style="display: block">
              <template v-if="f.type === 'check'">
                <label class="check"><input v-model="modalState.values[f.key]" type="checkbox" />{{ f.label || '' }}</label>
              </template>
              <template v-else-if="f.type === 'radio'">
                <div class="hint" style="margin-bottom: 4px">{{ f.label || '' }}</div>
                <div class="row" style="gap: 16px">
                  <label v-for="o in f.options || []" :key="optValue(o)" class="check">
                    <input
                      v-model="modalState.values[f.key]"
                      type="radio"
                      :name="'modal-radio-' + f.key"
                      :value="optValue(o)"
                    />{{ optLabel(o) }}
                  </label>
                </div>
                <div v-if="f.tip" class="hint" style="margin-top: 4px">{{ f.tip }}</div>
              </template>
              <!-- media：素材下拉 + 就地「上传语音 / 上传视频」；上传成功把新文件塞进下拉并选中 -->
              <template v-else-if="f.type === 'media'">
                <div class="hint" style="margin-bottom: 4px">{{ f.label || '' }}</div>
                <div class="row" style="gap: 6px">
                  <select v-model="modalState.values[f.key]" style="flex: 1 1 auto; min-width: 0">
                    <option v-for="o in f.options || []" :key="optValue(o)" :value="optValue(o)">{{ optLabel(o) }}</option>
                  </select>
                  <button
                    v-for="k in mediaKinds(f)"
                    :key="k"
                    class="btn small"
                    :disabled="modalMediaBusy"
                    @click="pickModalMedia(f, k)"
                  >
                    {{ k === 'video' ? '上传视频' : '上传语音' }}
                  </button>
                </div>
                <div v-if="f.tip" class="hint" style="margin-top: 4px">{{ f.tip }}</div>
              </template>
              <template v-else>
                <div class="hint" style="margin-bottom: 4px">{{ f.label || '' }}</div>
                <select v-if="f.type === 'select'" v-model="modalState.values[f.key]" :disabled="!!f.disabled" style="width: 100%">
                  <option v-for="o in f.options || []" :key="optValue(o)" :value="optValue(o)">{{ optLabel(o) }}</option>
                </select>
                <textarea v-else-if="f.type === 'textarea'" v-model="modalState.values[f.key]" :rows="f.rows || 6" :disabled="!!f.disabled" style="width: 100%"></textarea>
                <input
                  v-else
                  v-model="modalState.values[f.key]"
                  :type="f.type || 'text'"
                  :placeholder="f.placeholder || ''"
                  :disabled="!!f.disabled"
                  style="width: 100%"
                  @keydown.enter="modalClose({ ...modalState.values })"
                />
                <div v-if="f.tip" class="hint" style="margin-top: 4px">{{ f.tip }}</div>
              </template>
            </div>
          </template>
        </div>
        <input ref="modalMediaInput" type="file" style="display:none" @change="onModalMediaUpload" />
        <div class="modal-foot">
          <button v-if="modalState.current.cancel !== false" class="btn" @click="modalClose(null)">取消</button>
          <button class="btn primary" @click="modalClose({ ...modalState.values })">{{ modalState.current.okText || '确定' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef, watch } from 'vue';
import { api } from './lib/http';
import {
  closeWs,
  connectWs,
  dismissToast,
  flushSave,
  installAutoSave,
  loadConfig,
  modal,
  modalClose,
  modalState,
  refreshLight,
  refreshStatus,
  saveState,
  state,
  toast,
  toasts,
} from './lib/store';

import { GOTO_EVENT, clockOf } from './lib/util';
import { hideWallWindow, openWallWindow, startWallPoll, stopVideoForAudio, stopWallPoll, videoQueueOn, wallShown } from './lib/videoWall';

import PlatformView from './views/PlatformView.vue';
import LiveSetupView from './views/LiveSetupView.vue';
import ConsoleView from './views/ConsoleView.vue';
import RealtimeView from './views/RealtimeView.vue';
import DigitalHumanView from './views/DigitalHumanView.vue';
import SettingsView from './views/SettingsView.vue';
import BackupView from './views/BackupView.vue';

/* ───────────── 图标（内联 SVG，避免引入图标库） ───────────── */
const svg = (d) =>
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
  d +
  '</svg>';
const ICON = {
  platform: svg('<rect x="2.5" y="4" width="19" height="13" rx="2.5"/><path d="M8 21h8M12 17v4"/>'),
  setup: svg('<rect x="4.5" y="3.5" width="15" height="17" rx="2.5"/><path d="M8.5 9h7M8.5 12.5h7M8.5 16h4"/>'),
  ai: svg('<path d="M12 3.2 13.9 8l4.8 1.9-4.8 1.9L12 16.6l-1.9-4.8L5.3 10 10.1 8z"/><path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>'),
  tts: svg('<path d="M4 10v4M8 6v12M12 8.5v7M16 5v14M20 10v4"/>'),
  console: svg('<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2.2"/><circle cx="9" cy="17" r="2.2"/>'),
  realtime: svg('<path d="M20.5 12a7.5 7.5 0 0 1-10.9 6.7L4.5 20l1.3-5.1A7.5 7.5 0 1 1 20.5 12z"/><path d="M9 11h6M9 14h4"/>'),
  broadcast: svg('<path d="M4 10v4a2 2 0 0 0 2 2h2l6 4V4L8 8H6a2 2 0 0 0-2 2z"/><path d="M18 9a4 4 0 0 1 0 6"/>'),
  digital: svg('<circle cx="12" cy="8.6" r="3.6"/><path d="M5 20.5a7 7 0 0 1 14 0"/><path d="M10.6 8.6h2.8"/>'),
  media: svg('<circle cx="7" cy="17" r="3"/><circle cx="18" cy="15" r="3"/><path d="M10 17V8l11-2v9"/>'),
  backup: svg('<path d="M12 4v10M8.5 10.5 12 14l3.5-3.5"/><path d="M4.5 16.5V19a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2.5"/>'),
  settings: svg('<circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M18.5 5.5l-1.7 1.7M7.2 16.8l-1.7 1.7"/>'),
  refresh: svg('<path d="M20 11.5a8 8 0 1 0-2.6 6"/><path d="M20 5v6h-6"/>'),
  /* 恢复出厂：逆时针回卷箭头 + 中间一点，表示「回到最初的样子」（别跟 refresh 用同一个，两个图标并排会认错） */
  factory: svg('<path d="M3.6 12a8.4 8.4 0 1 1 2.5 5.9"/><path d="M3.6 6.8v5.2h5.2"/><circle cx="12" cy="12" r="1.9"/>'),
  /* 视频播报（绿幕画面窗口）开关：显示器图标 */
  screen: svg('<rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M9 20.5h6M12 16.5v4"/>'),
  sun: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.1 5.1l1.4 1.4M17.5 17.5l1.4 1.4M18.9 5.1l-1.4 1.4M6.5 17.5l-1.4 1.4"/>'),
  moon: svg('<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>'),
  play: svg('<path d="M8 5.5v13l11-6.5z"/>'),
  stop: svg('<rect x="6.5" y="6.5" width="11" height="11" rx="2"/>'),
  mute: svg('<path d="M4 9.5v5h3l4 3.5V6L7 9.5z"/><path d="M15.5 9.5 20 14M20 9.5 15.5 14"/>'),
  winMin: svg('<path d="M5 12h14"/>'),
  winMax: svg('<rect x="5.5" y="5.5" width="13" height="13" rx="1.5"/>'),
  winClose: svg('<path d="M6 6l12 12M18 6 6 18"/>'),
};

/* 侧栏分组：数组顺序 = 界面从上到下的顺序，Ctrl+数字 就是第几个，不另设映射。
 * 2026-11 按用户要求重排（四条一起改的，别再单改其中一条）：
 *  1)「中控台」挪到「直播平台」正下方——开播后第一件事就是看中控台；
 *  2)「开播准备」留在「实时话术」正上方（话术和回复都吃这里的配置，必须先配好）；
 *  3)分组「开播」改名「直播中」，因为里面只剩直播平台 + 中控台两件开播时的事；
 *  4)分组「直播中」改名「直播设置」，因为里面是开播前要先定好的话术 / 播报配置。
 * 「AI 回复」「AI 语音」并进「系统设置」的子页签之后，「回复设置」又整块搬进「开播准备」，
 * 系统设置现在只剩模型 / 克隆管理 / 数字人管理 / 音频 / 缓存；「音频话术」并进「实时话术」，「音频管理」已下线。
 * 侧栏从 10 个减到 6 个，现在是 7 个（备份还原单独一页）。 */
const TABS = [
  // 直播中：开播后要盯的两件事
  { key: 'platform', label: '直播平台', icon: ICON.platform, comp: PlatformView, sub: '选择平台、填入直播间地址，接入弹幕' },
  { key: 'console', label: '中控台', icon: ICON.console, comp: ConsoleView, sub: '音频设备、队列、运行状态与日志' },
  // 直播设置：开播前要先定好的（播报回复按用户要求从「语音」并过来，语音分组随之取消）
  { key: 'live', label: '开播准备', icon: ICON.setup, comp: LiveSetupView, sub: '人设 · 本场商品 · 回复设置 · 礼物管理：开播前一次定好' },
  { key: 'realtime', label: '实时话术', icon: ICON.realtime, comp: RealtimeView, sub: '轮播池与音频话术库，统一生成 / 合成 / 播放' },
  // 「播报回复」页已按用户要求并进「开播准备 › 回复设置」（回复设置 + 礼物管理合成一页），不单列
  // 数字人（用户要求单独一个菜单）：2026-12 起只管画面（视频 / 挂件 / 预览）；
  // 连接与服务商（LiveTalking 本地 / Vidu 云端）搬到「系统设置 › 数字人管理」
  { key: 'digital', label: '直播间', icon: ICON.digital, comp: DigitalHumanView, sub: '直播间画面、挂件与预览（连接配置在系统设置 › 数字人管理）' },
  { key: 'settings', label: '系统设置', icon: ICON.settings, comp: SettingsView, sub: '模型 / 克隆管理 / 数字人管理 / 音频 / 缓存' },
  // 备份还原：整页独立成一项（个人中心已去掉）
  { key: 'backup', label: '备份还原', icon: ICON.backup, comp: BackupView, sub: '配置、话术、素材的备份与还原' },
];

/* 侧栏菜单 = TABS 全部项，单列直排、不分组（2026-12 用户要求「不分组，直接显示为 1 列」）。 */
const NAV_TABS = TABS;

/* 「带数字人实时画面的页」：直播间（画布上的 /wall 预览）和系统设置（数字人管理右栏的 /wall 预览）。
 * 2026-12 用户：「进入页面都要等几秒才能显示，显示后点击别的界面回来还是存在，一直显示」——
 * 这两页首次进来之后就不再卸载，切页只切 display（模板里 .tab-pane + v-show），这样 iframe 里的
 * WebRTC 会话不会因为切页被拆掉，回来直接有画面。代价是隐藏期间它们仍占着 LiveTalking 的预览会话
 * （服务端一条 WebRTC = 一个会话，最多 5 个），所以只钉这两页，别的页照旧走 KeepAlive。
 * 以后再有页面嵌 /wall iframe，把它加进这张表就行。 */
const PINNED_TABS = TABS.filter((t) => t.key === 'digital' || t.key === 'settings');
/* 已经进来过的常驻页：没进来过不挂载（开机时不替你建会话 / 预热窗口） */
const pinnedOpened = reactive({});
function isPinnedTab(key) {
  return PINNED_TABS.some((t) => t.key === key);
}

const inApp = ref(false);
/* 启动等待：连接本地服务 / 加载配置期间显示等待卡片 */
const bootSlow = ref(false);
const bootText = ref('正在连接本地服务…');
const busyBroadcast = ref(false);

/* ───────────── 外观（主题 / 字号） ───────────── */
/* 真身存在配置里（cfg.ui_settings.theme / font_size，落 livestream.db），localStorage 只做首屏缓存，
 * 这样换浏览器、清缓存、重装后外观还在；配置没写时用缓存兜底避免一闪。 */
const FONT_MIN = 8;
const FONT_MAX = 14;
/* 默认浅色（对齐 video-capture 界面），用户切到深色后记住 */
const theme = ref(localStorage.getItem('livestreamTheme') === 'dark' ? 'dark' : 'light');
/* 字号在顶栏下拉里调（10 = 100%），真身同样落 cfg.ui_settings.font_size */
const fontSize = ref(clampFont(localStorage.getItem('livestreamFont')));

function applyTheme(next) {
  const name = next === 'light' ? 'light' : 'dark';
  theme.value = name;
  document.documentElement.setAttribute('data-theme', name);
  localStorage.setItem('livestreamTheme', name);
  const ui = state.cfg && state.cfg.ui_settings;
  if (ui && ui.theme !== name) ui.theme = name; // 交给 installAutoSave 防抖落盘
}

function clampFont(raw) {
  const n = parseInt(raw, 10);
  return Number.isNaN(n) ? 10 : Math.min(FONT_MAX, Math.max(FONT_MIN, n));
}

/* 字号用 zoom 缩放整个界面：比逐个改 px 可靠，10 = 100% */
function applyFontSize(size) {
  const n = clampFont(size);
  fontSize.value = n;
  const scale = Math.round((n / 10) * 100) / 100;
  document.documentElement.style.zoom = scale === 1 ? '' : String(scale);
}

function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark');
}

/* 配置一到就按库里的外观设置覆盖（含其它窗口改过的情形） */
watch(
  () => [state.cfg && state.cfg.ui_settings ? state.cfg.ui_settings.theme : '', state.cfg && state.cfg.ui_settings ? state.cfg.ui_settings.font_size : ''],
  ([th, fs]) => {
    if (th) applyTheme(th);
    if (fs) applyFontSize(fs);
  },
  { immediate: true }
);

/* ───────────── 底栏时钟 ───────────── */
const now = ref(new Date());
const clockText = computed(() => {
  const d = now.value;
  const p = (n) => (n < 10 ? '0' : '') + n;
  const w = '日一二三四五六'[d.getDay()];
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) + ' · 周' + w;
});

/* ───────────── 底栏保存状态（所有「自动保存 / 未保存」都只在这里说） ───────────── */
/* 视图里不再各放一个「已自动保存」徽标：状态统一由 store.js 的 saveState 驱动，
   多了第三方的保存流程就用 saveState.note 借这一格显示。点这一格 = 立即保存。 */
const saveStatus = computed(() => {
  const s = saveState;
  if (s.saving) return { text: '保存中…', cls: 'warn', dot: 'warn', tip: '正在写入本机配置…' };
  if (s.dirty) return { text: '有改动待保存', cls: 'warn', dot: 'warn', tip: '点这里立即保存到本机配置（平时也会自动保存）' };
  if (s.note) return { text: s.note, cls: 'ok', dot: 'ok', tip: '点这里立即保存（平时也会自动保存）' };
  if (!s.at) return { text: '已加载', cls: 'mute', dot: '', tip: '配置已从本机读取，改动会自动保存' };
  return { text: '已自动保存 ' + clockOf(s.at / 1000), cls: 'ok', dot: 'ok', tip: '最近一次自动保存的时间；点这里立即保存' };
});
async function saveNowFromBar() {
  if (!saveState.dirty || saveState.saving) return;
  try {
    await flushSave();
    toast('已保存到本机配置', 'ok');
  } catch (err) {
    toast('保存失败：' + err.message, 'err');
  }
}

const currentTab = computed(() => TABS.find((t) => t.key === state.tab) || TABS[0]);
/* 顶栏状态：语音播报或视频播报只要有一个在跑就不算「已停止」。
 * 2026-12-25 用户：「开启和关闭窗口和前面视频播报中和停止的提示无关，开启和关闭仅仅是显示或隐藏
 * 直播窗口」——状态只看播报器是否在跑（videoQueueOn = broadcasting && mode=video），
 * 不能拿 wallShown（窗口可见性）当视频播报状态：隐藏窗口后直播还在播，状态不能变「已停止」。 */
const audioOn = computed(() => !!(state.light.broadcasting && state.light.broadcastMode !== 'video'));
const broadcastAny = computed(() => !!(audioOn.value || videoQueueOn.value));
/* 单颗「开始直播 / 停止直播」的状态：播报器在跑（音频或视频模式）就是直播中 */
const liveOn = computed(() => !!(state.light.broadcasting));
const broadcastStatusText = computed(() => {
  const audio = !!audioOn.value;
  const video = !!videoQueueOn.value;
  if (audio && video) return '播报中';
  if (audio) return '语音播报中';
  if (video) return '视频播报中';
  return '已停止';
});
const pageTitle = computed(() => currentTab.value.label);
const pageSub = computed(() => currentTab.value.sub);
/* 软件标题：标题栏、启动卡片统一用它，别再各自硬编码 */
const APP_TITLE = '直播助手';
const version = computed(() => state.meta.version || '1.0.0');

const currentView = shallowRef(PlatformView);
const viewCache = {};

let pollTimer = null;
let clockTimer = null;
/* 心跳：整个主界面只有这一条定时器在问后端（/status/light 已经把绿幕播放状态和
 * 数字人快照并进来了，见 lib/store.js 的 refreshLight）。3 秒一拍：播报 / 队列 / 采集源
 * 这些变化后端本来就会通过 WS 推过来，定时器只当兜底。
 * 窗口藏起来（最小化到托盘 / 切到别的应用）就不再问，露出来立刻补一拍。 */
const HEARTBEAT_MS = 3000;
let hbInFlight = false;

/* 打开「系统设置」的某个子页签：model（模型）/ tts（克隆管理）/ audio（音频设备）/ cache（缓存）/ sessions（直播场次）。
 * 状态放 store 的 state.settingsTab，顶栏状态栏（模型 / 音色）和设置页自己都读它。 */
function openSettings(tabKey) {
  if (tabKey) state.settingsTab = tabKey;
  switchTab('settings');
}

function switchTab(name) {
  /* 先校验再落状态：已下线的页签（如旧的 media）直接忽略，不写进 state / localStorage */
  const entry = TABS.find((t) => t.key === name);
  if (!entry) return;
  state.tab = name;
  /* 记住上次停留的页签，刷新/重开回到同一页 */
  try {
    localStorage.setItem('livestream.tab', name);
  } catch (err) {
    /* 隐私模式下 localStorage 可能不可用 */
  }
  flushSave();
  if (!viewCache[name]) viewCache[name] = entry.comp;
  currentView.value = viewCache[name];
  /* 常驻页：第一次进来就把组件挂上，之后只切显隐（再也不会卸载） */
  if (isPinnedTab(name)) pinnedOpened[name] = true;
  if (name === 'console') {
    refreshLight();
    refreshStatus();
  }
}

/* 2026-12 用户：「这个搜索功能去掉」——顶栏放大镜 + 命令面板（页面 / 操作搜索）整块删除；
   原来挂在面板里的动作映射表 ACTIONS 也一起没了，顶栏和状态栏各自的按钮照旧。 */


/* ── 音画同步的绿幕窗口 ──
 * 2026-11-29 用户标注「直播音频，不用打开直播视频挂件」：以前语音播报、视频开播、数字人状态变化
 * 都会替主播把绿幕窗口叫出来（数字人还要靠它建 WebRTC 会话），做纯音频直播时窗口会自己弹出来。
 * 现在一律不自动开：要画面就点顶栏「视频播报」（数字人页也有「打开画面」按钮），
 * 窗口开不开由主播自己决定；数字人没连窗口时会在「数字人」页提示。 */
/* ───────────── 进入主界面 ───────────── */
async function enterApp() {
  // 配置已经在 bootApp() 里拿到：再渲染主界面，各页签都直接读 state.cfg.xxx
  inApp.value = true;
  connectWs();
  noteHealth(true); // 配置都拉到了，本地服务肯定活着
  refreshStatus();
  startHeartbeat();
  if (!enterApp.installed) {
    enterApp.installed = true;
    installAutoSave();
  }
  /* 上次停的页签：'ai' 是「AI 回复」独立页的旧值——那页已拆成「开播准备 › 回复设置」（人设留在主播设置）；
   * 'tts' 并进系统设置的克隆管理；'script' / 'media' 并进实时话术（「音频管理」页已下线）。
   * 一律搬到对应位置，别掉回直播平台。 */
  const savedTab = localStorage.getItem('livestream.tab');
  const legacy = { ai: ['live', 'reply'], tts: ['settings', 'tts'], script: ['realtime'], media: ['realtime'],
    broadcast: ['live', 'reply'], profile: ['backup'] }[savedTab];
  if (legacy) {
    const [name, sub] = legacy;
    if (name === 'settings') openSettings(sub);
    else {
      if (sub) state.liveTab = sub;
      switchTab(name);
    }
  } else switchTab(TABS.some((t) => t.key === savedTab) ? savedTab : state.tab || 'platform');
}

/* 一颗按钮开 / 停整场直播（2026-12 用户要求：顶栏两个播报按钮合成一个「开始直播」）。
 *
 * 启动模式只看「启用视频直播」勾选（video_sync.enabled）：
 *   勾上 = 视频直播（POST /broadcast/start {mode:'video'}），自动显示绿幕挂件窗口（focus:false）；
 *   没勾 = 语音直播（mode:'audio'），不自动碰窗口（要看画面由旁边「显示窗口」手动打开）。
 * 2026-12 用户：「开启启动视频直播，点击开始直播就是视频直播，不开启就是语音直播」——
 * 不再按画布有没有数字人素材、digital_human 是否启用、服务是否在线 / 会话是否连得上来改模式；
 * 也不再等待会话、失败回落语音。
 * 视频模式下若 digital_human 总闸关着但已有启用服务商，仍顺手打开总闸（只改配置，不影响本次模式）。
 * 停止：播报器 / 回复任务 / 视频队列一起停，挂件窗口收起（hide 而不是 close，直播伴侣的捕获源保留）。
 *
 * 话术轮播不跟着起来：只有「实时话术 › 轮播控制 › 启动」（realtime_script.auto_start）
 * 开着时，开播才按上次的来源把轮播池跑起来。这里「停止直播」是真停，下次开播不会把
 * 上一场的轮播接回来——只有中控台的「暂停播放」/「继续播放」（/broadcast/stop
 * {keepScript:true}）才接（2026-12-04 用户反馈：启动开关关着，点开播却还是念了
 * 实时话术轮播池）。 */
async function toggleLive() {
  if (busyBroadcast.value) return;
  busyBroadcast.value = true;
  const wasOn = !!liveOn.value;
  try {
    await flushSave();
    if (wasOn) {
      await api('POST', '/broadcast/stop');
      /* 真停：告诉中控台它那个「继续播放」作废（队列不会接回来） */
      state.broadcastStopSeq = (state.broadcastStopSeq || 0) + 1;
      await stopVideoForAudio();
      toast('直播已停止', 'warn');
      return;
    }
    const vs = (state.cfg && state.cfg.video_sync) || {};
    const videoWanted = !!vs.enabled;
    if (videoWanted) {
      const dh = (state.cfg && state.cfg.digital_human) || {};
      if (!dh.enabled) {
        const services = dh.services || {};
        if (Object.values(services).some((s) => s && s.enabled)) {
          if (!state.cfg.digital_human) state.cfg.digital_human = dh;
          dh.enabled = true;
          await flushSave();
        }
      }
    }
    /* 视频直播才自动显示窗口；没勾视频不碰窗口 */
    if (videoWanted && !wallShown.value) {
      const opened = await openWallWindow({ focus: false });
      if (!opened) toast('挂件窗口没打开：浏览器可能拦截了弹窗，请在桌面应用里用', 'warn');
    }
    await api('POST', '/broadcast/start', { mode: videoWanted ? 'video' : 'audio' });
    if (videoWanted) toast('直播已开始：视频播报', 'ok');
    else toast('直播已开始：语音播报（实时话术轮播未启动）', 'ok');
  } catch (err) {
    toast((wasOn ? '停止直播' : '开始直播') + '失败：' + err.message, 'err');
  } finally {
    busyBroadcast.value = false;
    refreshLight();
  }
}

/* 顶栏「显示窗口 / 隐藏窗口」（2026-12 用户：「把显示/隐藏窗口，移动到开始直播按钮后面」）：
 * 绿幕窗口是全软件共用的一扇窗，不是「直播间」页的私产——放在开始直播旁边，任何页签都够得着。
 * 隐藏必须走 hide（不是 close）：窗口一销毁，直播伴侣里「窗口捕获」的源就掉了。 */
const busyWall = ref(false);
async function toggleWallWindow() {
  if (busyWall.value) return;
  busyWall.value = true;
  try {
    if (wallShown.value) {
      await hideWallWindow();
      toast('直播窗口已隐藏（直播伴侣的捕获源还在）', 'ok');
      return;
    }
    if (!(await openWallWindow({ focus: true }))) {
      toast('浏览器拦了新窗口：允许弹窗后再点一次', 'warn');
    }
  } catch (err) {
    toast('直播窗口操作失败：' + ((err && err.message) || err), 'err');
  } finally {
    busyWall.value = false;
  }
}

/* 顶栏「刷新界面」（2026-12 用户截图：箭头指着主题图标，「在箭头图标后增加一个刷新图标，能够刷新当前界面」）。
 * 和「恢复出厂」清完重载走同一条路：window.location.reload()。
 *  1) 先 flushSave()：页面上 v-model 改的东西可能还在 700ms 防抖里，不存一次重载就丢了；
 *  2) 页签记在 localStorage.livestream.tab，重载后 enterApp() 会切回同一页，所以刷新完还停在当前界面；
 *  3) 后端进程与绿幕挂件窗口不受影响：播报 / 监听 / 数字人会话照常跑，重载只把界面重新拉一遍。
 * 存盘失败也照常刷新——不能让一次网络错误把「刷新」按钮卡死（后端那份是上一次成功保存的配置）。 */
const refreshing = ref(false);
async function refreshPage() {
  if (refreshing.value) return;
  refreshing.value = true;
  try {
    await flushSave();
  } catch (err) {
    /* 已保存的那份仍然有效，刷新后照常读得到 */
  }
  window.location.reload();
}

/* 顶栏右侧「恢复出厂」：清空本机内容并把配置换回出厂默认（POST /factory-reset）。
 *
 * 这是不可撤销的破坏性操作，所以不是点「确定」就动手，而是要在弹窗里
 * 原样打出「恢复出厂设置」才放行（后端也校验这串 confirm，误调的脚本同样清不掉东西）。
 * 清完让界面重载：路由/页签里到处是已经失效的旧配置，与其逐个刷新不如整页重来。 */
const resetting = ref(false);
const FACTORY_CONFIRM = '恢复出厂设置';
async function factoryReset() {
  if (resetting.value) return;
  const res = await modal({
    title: '恢复出厂',
    text: '会把下面这些全部清空，清完无法撤销：\n'
      + '· 系统设置与配置（直播平台、开播准备、数字人、语音、播报与回复…）\n'
      + '· 关键词回复\n'
      + '· 播报回复与直播话术（含话术素材文件）\n'
      + '· 礼物配置的动作\n'
      + '· 素材库（图片 / 视频：背景图、商品图、贴片、初始视频）\n'
      + '· 音频 / 视频缓存（合成语音、数字人录像）\n'
      + '· 直播场次与历史统计（弹幕、播报记录、每日统计）\n'
      + '· 备份文件（data/备份 里的整包备份）\n\n'
      + '会保留：克隆音色、浏览器登录状态。\n\n'
      + '确认请在下面输入「' + FACTORY_CONFIRM + '」：',
    okText: '清空并恢复出厂',
    fields: [{ key: 'confirm', placeholder: FACTORY_CONFIRM, tip: '输入不对不会清掉任何数据' }],
  });
  if (!res) return;
  if (String(res.confirm || '').trim() !== FACTORY_CONFIRM) {
    toast('没有输入「' + FACTORY_CONFIRM + '」，已取消', 'warn');
    return;
  }
  resetting.value = true;
  try {
    /* 先把还在排队的配置存盘，免得自动保存的定时器在清空之后又把旧配置写回去 */
    await flushSave();
    const out = await api('POST', '/factory-reset', { confirm: FACTORY_CONFIRM });
    const r = (out && out.result) || {};
    const sum = (obj) => Object.keys(obj || {}).reduce((acc, key) => acc + (Number(obj[key]) || 0), 0);
    const cleared = sum(r.tables);
    const parts = ['配置 / 播报回复 / 话术 / 关键词 / 礼物动作共 ' + cleared + ' 条'];
    if (sum(r.history)) parts.push('直播场次与记录 ' + sum(r.history) + ' 条');
    if (r.libraryFiles) parts.push('音频素材 ' + r.libraryFiles + ' 个');
    if (r.mediaFiles) parts.push('图片视频 ' + r.mediaFiles + ' 个');
    if (r.cacheFiles) parts.push('缓存文件 ' + r.cacheFiles + ' 个');
    if (r.backupFiles) parts.push('备份文件 ' + r.backupFiles + ' 个');
    toast('已恢复出厂：清空 ' + parts.join('、') + '，界面即将重载', 'ok');
    /* 等提示看一眼再重载（不重载的话界面上还是旧的配置） */
    setTimeout(() => window.location.reload(), 1200);
  } catch (err) {
    toast('恢复出厂失败：' + err.message, 'err');
  } finally {
    resetting.value = false;
  }
}

/* 页面内跳转钩子：任意页签调用 util.goto('settings') 派发 livestream:goto，这里统一切页签。
 * 写 'settings:tts' 这种带冒号的形式可以直接落到系统设置的某个子页签。 */
function onGoto(e) {
  const raw = e && e.detail;
  if (typeof raw !== 'string') return;
  const [name, sub] = raw.split(':');
  if (!TABS.some((t) => t.key === name)) return;
  if (name === 'settings' && sub) {
    openSettings(sub);
    return;
  }
  // 开播准备的页内 tab 存在 state.liveTab 上（host / reply / gift；'material'、'product' 是老值，都落到主播设置）。
  // 2026-12 商品设置并入主播设置后，'live:product' 仍然可用：落到主播设置并滚到商品设置那一段。
  if (name === 'live' && sub) {
    const focusProduct = sub === 'product';
    state.liveTab = (sub === 'material' || focusProduct) ? 'host' : sub;
    switchTab(name);
    if (focusProduct) {
      nextTick(() => {
        const el = document.querySelector('.page.active .ls-prod-head');
        if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    }
    return;
  }
  switchTab(name);
}

function optValue(o) {
  return typeof o === 'string' ? o : o.value;
}
function optLabel(o) {
  return typeof o === 'string' ? o : o.label;
}

/* ── 模态框里带条件的字段（关键词回复的「类型」就靠它：选文本只出文本框、选语音/视频只出素材栏） ──
 * 谓词只决定渲染，不管取值：values 一开始就有所有字段的初值，所以切类型再切回来，
 * 原来填的文本 / 选好的素材都还在。 */
function modalFieldVisible(f) {
  if (!f || typeof f.when !== 'function') return true;
  try {
    return !!f.when(modalState.values);
  } catch (err) {
    return true;
  }
}

/* 模态框里的素材上传：一个隐藏 input 复用，先把当前字段记进 modalMediaField */
const modalMediaInput = ref(null);
const modalMediaField = ref(null);
const modalMediaBusy = ref(false);

/* 一个素材字段可以只收音频 / 只收视频，也可以两种都收（kinds: ['audio','video']）：
 * 礼物映射的「音频 / 视频素材」就是两种都收，省得为选错类型再退出去上传（用户 2026-12 要求）。 */
function mediaKinds(f) {
  if (Array.isArray(f && f.kinds) && f.kinds.length) return f.kinds;
  return [f && f.kind === 'video' ? 'video' : 'audio'];
}

function pickModalMedia(f, kind) {
  if (!f || modalMediaBusy.value) return;
  const k = kind || mediaKinds(f)[0];
  modalMediaField.value = { field: f, kind: k };
  const el = modalMediaInput.value;
  if (!el) return;
  el.accept = k === 'video'
    ? '.mp4,.mov,.mkv,.avi,.webm,.flv'
    : '.mp3,.wav,.m4a,.flac,.ogg';
  el.click();
}

/* 上传接口是「原始字节直传 + query 参数」，不能用 api()（它会带 JSON Content-Type） */
async function onModalMediaUpload(ev) {
  const input = ev && ev.target ? ev.target : modalMediaInput.value;
  const file = input && input.files ? input.files[0] : null;
  const picked = modalMediaField.value;
  const f = picked && picked.field ? picked.field : picked;
  const kind = picked && picked.kind ? picked.kind : (f && f.kind === 'video' ? 'video' : 'audio');
  modalMediaField.value = null;
  if (input) input.value = '';
  if (!f || !file) return;
  modalMediaBusy.value = true;
  try {
    const url = '/api/media/upload?name=' + encodeURIComponent(file.name);
    const res = await fetch(url, { method: 'POST', body: file });
    if (!res.ok) {
      let detail = 'HTTP ' + res.status;
      try {
        const data = await res.json();
        detail = (data && (data.detail || data.error)) || detail;
      } catch (e) {
        /* 非 JSON 响应，保留状态码 */
      }
      throw new Error(detail);
    }
    const data = await res.json();
    const rel = data && data.rel ? String(data.rel) : '';
    if (!rel) throw new Error('服务器没有返回素材路径');
    const opts = f.options || (f.options = []);
    if (!opts.some((o) => optValue(o) === rel)) {
      opts.push({ value: rel, label: (kind === 'video' ? '视频 · ' : '音频 · ') + rel });
    }
    modalState.values[f.key] = rel;
    toast('已上传：' + rel, 'ok');
  } catch (err) {
    toast('上传失败：' + err.message, 'err');
  } finally {
    modalMediaBusy.value = false;
  }
}

/* 冷启动时本地服务要几秒才就绪：重试几次再判定失败，别一上来就报连不上 */
async function bootApp(tries = 12) {
  for (let i = 0; i < tries; i += 1) {
    try {
      await loadConfig();
      return;
    } catch (err) {
      bootText.value = i < 2 ? '正在连接本地服务…' : '本地服务启动较慢，正在重试…';
      if (i === 3 && electronAPI && electronAPI.startBackend) {
        try { await electronAPI.startBackend(); } catch (e) { /* 交给下一轮重试 */ }
      }
      if (i === tries - 1) throw err;
      await new Promise((r) => setTimeout(r, 500 + i * 120));
    }
  }
}

/* 启动流程：连上本地服务并拿到配置后进入主界面；失败就停在启动等待卡片上，
 * 点「启动本地服务」或等后端就绪后重试。 */
async function startApp() {
  bootText.value = '正在连接本地服务…';
  try {
    await bootApp();
  } catch (err) {
    bootText.value = '无法连接本地服务：' + err.message;
    bootSlow.value = true;
    return;
  }
  await enterApp();
}

onMounted(async () => {
  applyTheme(theme.value);
  applyFontSize(fontSize.value);
  /* 顶栏「视频播报 / 停止视频播报」：2 秒轮询一次窗口状态（和中控台那颗按钮共用计数） */
  startWallPoll();
  window.addEventListener(GOTO_EVENT, onGoto);
  now.value = new Date();
  clockTimer = setInterval(() => {
    now.value = new Date();
  }, 1000);
  /* 等待太久才把「启动本地服务」按钮亮出来，避免刚开始就吓人 */
  const slowTimer = setTimeout(() => { bootSlow.value = true; }, 6000);
  try {
    await startApp();
  } finally {
    clearTimeout(slowTimer);
  }
});

onUnmounted(() => {
  window.removeEventListener(GOTO_EVENT, onGoto);
  stopHeartbeat();
  if (clockTimer) clearInterval(clockTimer);
  stopWallPoll();
  closeWs();
});

/* ───────────── Electron 外壳 / 本地服务健康 ─────────────
 * 浏览器里 window.electronAPI 不存在：窗口按钮退化为空操作。
 * 「本地服务」健康点不单独轮询 /health：直接跟 3 秒一次的心跳 /status/light 走
 * （见下面的 noteHealth）。/health 仍然保留给 Electron 外壳判断后端是否已启动、
 * 以及 install.py 打包后的冒烟测试，渲染进程不再打它。 */
const electronAPI = typeof window !== 'undefined' ? window.electronAPI || null : null;
const isElectron = !!(electronAPI && electronAPI.isElectron);
const healthState = ref('checking'); // checking | ok | err | starting
const healthDetail = ref('');

const healthDot = computed(() => {
  if (healthState.value === 'ok') return 'ok';
  if (healthState.value === 'starting' || healthState.value === 'checking') return 'warn';
  return 'err';
});
const healthText = computed(() => {
  if (healthState.value === 'checking') return '正在检测本地服务…';
  if (healthState.value === 'starting') return '正在启动本地服务…';
  if (healthState.value === 'ok') return '本地服务已连接';
  return healthDetail.value || '本地服务未连接';
});

/* 顶栏健康点：alive 来自 /status/light 的应答（有 status 码就算活着）。
 * 启动服务过程中（starting）不覆盖文案，避免刚点「启动服务」就被轮询改回「未连接」。 */
function noteHealth(alive) {
  if (healthState.value === 'starting') return;
  if (alive) {
    healthState.value = 'ok';
    healthDetail.value = '';
    return;
  }
  healthState.value = 'err';
  healthDetail.value = isElectron ? '本地服务未连接' : '本地服务未连接（请先启动后端）';
}

/* 心跳调度：可见才跑 + 同一时刻只飞一个请求（慢后端不会越积越多）。 */
async function heartbeatTick(force) {
  if (hbInFlight) return;
  if (!force && typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
  hbInFlight = true;
  try {
    noteHealth(await refreshLight());
  } finally {
    hbInFlight = false;
  }
}

function onHeartbeatVisibility() {
  if (document.visibilityState === 'visible') heartbeatTick(true);
}

function startHeartbeat() {
  stopHeartbeat();
  heartbeatTick(true);
  pollTimer = setInterval(() => heartbeatTick(false), HEARTBEAT_MS);
  document.addEventListener('visibilitychange', onHeartbeatVisibility);
}

function stopHeartbeat() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  document.removeEventListener('visibilitychange', onHeartbeatVisibility);
}

async function startBackendService() {
  if (!electronAPI || !electronAPI.startBackend) {
    toast('浏览器开发模式请手动启动后端：start.bat', 'warn');
    return;
  }
  healthState.value = 'starting';
  try {
    const res = await electronAPI.startBackend();
    if (res && res.ok) {
      healthState.value = 'ok';
      toast('本地服务已启动', 'ok');
      if (!inApp.value) {
        /* 启动等待态点了「启动本地服务」：后端起来后接着走启动流程 */
        bootSlow.value = false;
        await startApp();
      } else {
        refreshLight();
        refreshStatus();
      }
    } else {
      healthState.value = 'err';
      healthDetail.value = (res && res.error) || '启动失败';
      toast(healthDetail.value, 'err');
    }
  } catch (err) {
    healthState.value = 'err';
    healthDetail.value = String((err && err.message) || err);
    toast(healthDetail.value, 'err');
  }
}

function winMinimize() {
  if (electronAPI && electronAPI.minimize) electronAPI.minimize();
}
function winMaximize() {
  if (electronAPI && electronAPI.maximize) electronAPI.maximize();
}
function winClose() {
  // 主界面标题栏 ×：默认收进托盘（真正退出走托盘菜单），见 main.cjs 的 window-close / closeToTray
  if (electronAPI && electronAPI.close) electronAPI.close();
}
/* 启动等待态右上角 ×：直接退出软件（走 window-quit → quitting = true + app.quit()），
 * 而不是收进托盘常驻。 */
function winQuit() {
  if (electronAPI && electronAPI.quit) {
    electronAPI.quit();
    return;
  }
  if (electronAPI && electronAPI.close) electronAPI.close();
}

</script>
