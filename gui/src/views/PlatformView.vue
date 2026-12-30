<template>
  <div class="page active">
    <!-- 顶部状态速览 -->
    <div class="stat-grid">
      <div class="stat" :class="sourceConnected ? 'ok' : 'warn'">
        <div class="k">连接状态</div>
        <div class="v">{{ sourceWord }}</div>
        <div class="sub">{{ stateTextShort }}</div>
      </div>
      <div class="stat accent">
        <div class="k">当前平台</div>
        <div class="v small">{{ platformLabel }}</div>
        <div class="sub">{{ sourceModeText }}</div>
      </div>
      <div class="stat">
        <div class="k">观看 / 在线</div>
        <div class="v small">{{ viewersShown }} / {{ onlineShown }}</div>
        <div class="sub">平台实时统计</div>
      </div>
      <div class="stat">
        <div class="k">本次消息</div>
        <div class="v">{{ msgs.length }}</div>
        <div class="sub">最多保留 {{ maxRows }} 条</div>
      </div>
    </div>

    <!-- 直播平台 + 接入设置：标题栏右侧可整块折叠，折叠后只留平台名 + 连接徽章 -->
    <div class="panel" :class="{ 'access-collapsed': !accessOpen }">
      <span class="panel-title">
        直播平台接入
        <span class="actions">
          <span v-if="!accessOpen" class="hint access-summary">{{ platformLabel }} · {{ stateTextShort }}</span>
          <span class="badge" :class="sourceRunning ? (src.connected === false ? 'warn' : 'ok') : 'err'">{{ globalWord }}</span>
          <button
            class="btn small access-toggle"
            :title="accessOpen ? '收起直播平台接入' : '展开直播平台接入'"
            :aria-expanded="accessOpen ? 'true' : 'false'"
            @click="toggleAccess"
          >
            <span class="ico" v-html="accessOpen ? ICON.chevUp : ICON.chevDown"></span>
            {{ accessOpen ? '收起' : '展开' }}
          </button>
        </span>
      </span>
      <div v-show="accessOpen" class="access-body">
        <div class="row">
          <button
            v-for="p in PLATFORMS"
            :key="p.key"
            class="chip"
            :class="{ on: platform === p.key }"
            :title="'切换到' + p.label"
            @click="onPlatformChange(p.key)"
          >
            <span class="dot"></span>{{ p.label }}
          </button>
          <span class="grow"></span>
          <span class="hint">{{ stateTextShort }}</span>
        </div>

        <!-- 这层 panel-section 里除了「直播间地址」表单，还装着下面的外部推送卡片、
             报错行、开始/停止监听按钮和「启动行为」——所以推送模式下只能藏标题，绝不能整层藏，
             否则整块接入设置会一起消失（2026-12 已踩过这个坑）。 -->
        <div class="panel-section">
          <!-- 外部推送没有直播间地址可填（hasLiveField=false），留个空标题只会把「接收地址」往下推一屏 -->
          <div v-if="platform !== 'push'" class="sec-title">
            直播间地址
            <!-- 常驻的那句提示收这里了：点 ? 才展开，不占按钮行的地方 -->
            <button
              type="button"
              class="tip-btn"
              :class="{ on: tipOpen }"
              :title="tipOpen ? '收起说明' : '直播间怎么填、连不上先看什么'"
              @click.stop="toggleTip"
            >
              <span class="ico" v-html="ICON.help"></span>
            </button>
            <div v-if="tipOpen" class="tip-pop" @click.stop>
              <div class="tip-pop-hd">直播间地址怎么填</div>
              <div class="tip-pop-bd">{{ liveHint }}</div>
              <button type="button" class="tip-pop-x" @click="closeTip">知道了</button>
            </div>
          </div>
          <!-- 「通信方式」放最前面：它是先决条件（选哪条线路决定下面要填什么、要不要 Cookie），
               所以抖音/视频号一进来先看到线路，再填直播间和 Cookie。其余字段各占一整行。 -->
          <div class="info-grid">
            <!-- 抖音/视频号把多条线路合并成一个入口在这选，配置分别落在 sources.douyin / sources.shipinhao -->
            <div v-if="hasModeField" class="field span2">
              <span class="lbl">通信方式</span>
              <!-- 线路说明不再常驻（用户：圈起来的这种提示文本去掉）：改成悬停 title，想看再看 -->
              <select
                :value="listenMode"
                :title="listenModeHint"
                @change="onListenModeChange($event.target.value)"
              >
                <option v-for="m in currentModes" :key="m.key" :value="m.key">{{ m.label }}</option>
              </select>
            </div>
            <div v-if="hasCookieField" class="field span2">
              <!-- 标题行右侧那个开关：取到登录 Cookie 后要不要留着浏览器窗口
                   （用户 2026-12：「登录cookie后增加一个开关按钮，是否关闭浏览器」）。
                   只对能自动取 Cookie 的平台显示，手填 Cookie 的平台用不上 -->
              <div class="lbl cookie-lbl">
                <span class="lbl-main">
                  登录 Cookie
                  <span v-if="isLoginPlatform" class="badge" :class="loginBadge.cls">{{ loginBadge.text }}</span>
                </span>
                <label
                  v-if="isLoginPlatform"
                  class="switch cookie-keep"
                  title="打开：扫码/自动获取到 Cookie 后不关这个浏览器窗口，方便接着在里面看后台或换号；关闭：取到就关（默认）。超时、失败、点「停止」仍会关窗。"
                >
                  <input v-model="keepLoginBrowser" type="checkbox" />
                  <span class="track"></span>取到 Cookie 后保留浏览器
                </label>
              </div>
              <!-- Cookie 是整段很长的 name=value 串，但只占一行：从浏览器复制来的换行由 onCookieInput
                   统一折成 "k1=v1; k2=v2" 再存，输入框本身不必变高去显示多行 -->
              <input
                type="text"
                class="mono cookie-input"
                spellcheck="false"
                autocomplete="off"
                placeholder="网页类平台需要登录 Cookie，整段粘进来即可（粘贴多行会自动折成一行）"
                :value="cookieDraft"
                @input="onCookieInput($event.target.value)"
                @paste="onCookiePaste"
              />
              <div class="hint tip">{{ cookieTip }}</div>
              <!-- 游客身份收不到礼物：抖音只给登录用户推礼物消息。这句必须写在 Cookie 框下面，
                   否则主播只看到「礼物 0」，会以为解码/解析坏了（2026-12 排查了一整天） -->
              <div v-if="giftGuestHint" class="hint tip gift-warn">
                <b>礼物收不到：</b>{{ giftGuestHint }}
              </div>
            </div>
            <!-- 房间号和链接合并成一个输入框：填号填链接都行，按内容判断存哪一份 -->
            <div v-if="hasLiveField" class="field span2">
              <span class="lbl">直播间（房间号或链接）</span>
              <input
                type="text"
                class="mono"
                spellcheck="false"
                :placeholder="liveFieldPlaceholder"
                :value="liveDraft"
                @input="onLiveInput($event.target.value)"
              />
            </div>
            <div v-if="fieldTip" class="hint tip span2">{{ fieldTip }}</div>
          </div>
          <!-- 线路3/线路4 用的「直播伴侣」栏：伴侣自己没有可改的设置，调试端口只能由启动参数给，
               所以这里直接把「选 exe → 填端口 → 带端口启动」做成一行，省得主播手改快捷方式 -->
          <div v-if="isCompanionMode" class="panel-section companion-box">
            <div class="sec-title">直播伴侣{{ listenMode === 'companion_hook' ? ' · 页面 Hook' : ' · 调试端口' }}</div>
            <div class="info-grid">
              <!-- 组件一：伴侣本体在哪（线路3 必须由我们带端口拉起它；线路4 也要它来兜底启动/提示版本封锁） -->
              <div class="field span2">
                <span class="lbl">直播伴侣路径</span>
                <div class="row">
                  <input
                    class="mono grow"
                    spellcheck="false"
                    placeholder="留空=自动探测；也可以点「选择」指定 直播伴侣.exe"
                    :value="companionPath"
                    @input="onCompanionPathInput($event.target.value)"
                  />
                  <button class="btn small" :disabled="companionBusy" title="在本机挑出 直播伴侣.exe（不是 Launcher）" @click="pickCompanion">
                    选择…
                  </button>
                  <button class="btn small" :disabled="companionBusy" title="重新探测安装位置、版本和调试端口" @click="refreshCompanion">
                    检测
                  </button>
                  <button
                    v-if="companionBlocked"
                    class="btn small"
                    :disabled="companionBusy"
                    title="请求管理员权限，一键解锁这版直播伴侣的调试端口，并带着当前端口启动它（只需做一次，伴侣升级后可能要重做）"
                    @click="unlockCompanion"
                  >
                    {{ companionUnlockText }}
                  </button>
                </div>
                <!-- 常驻的「点检测看结果」提示去掉，只保留真正探测出来的结论 -->
                <div v-if="companionDetectText" class="hint tip">{{ companionDetectText }}</div>
              </div>
              <!-- 组件二：调试端口。启动按钮不在这里——主播要在同一处先拉起伴侣、再开始监听，
                   所以那颗按钮挪到底下的按钮行、紧挨「开始监听」（用户：启动直播伴侣调试按钮放到这里） -->
              <div class="field span2">
                <span class="lbl">调试端口</span>
                <div class="row">
                  <!-- 端口下面那段「点启动…再点开始监听…」的说明按用户要求去掉，改挂在这里的 title 上 -->
                  <input
                    type="number"
                    min="1"
                    max="65535"
                    class="mono companion-port"
                    :title="companionModeTip"
                    :value="companionPort"
                    @input="onCompanionPortInput($event.target.value)"
                  />
                </div>
              </div>
              <div v-if="companionMsg" class="hint span2" :class="{ 'err-line': !companionOk }">{{ companionMsg }}</div>
              <div v-if="companionBlocked" class="hint span2 err-line">{{ companionBlockedHint }}</div>
            </div>
          </div>
          <PlatformPushPanel v-if="platform === 'push'" />
          <!-- 报错贴在按钮上方、整行左对齐：原来挂在按钮行最右边只有半行宽，
               伴侣那种长文案（路径 + WinError 740）会被折成窄窄一列，等于看不见 -->
          <div v-if="sourceError" class="hint err-line source-error">
            <b>采集没有连上：</b>{{ sourceError }}
          </div>
          <div class="btnrow" style="margin-top: 10px">
            <!-- 线路3/4：伴侣要先带调试端口起来，「开始监听」才有东西可连，所以这颗排在最前；
                 路径和端口在上一栏「直播伴侣」里填，这里只负责按当前端口拉起它 -->
            <button
              v-if="isCompanionMode"
              class="btn"
              :disabled="companionBusy"
              :title="'用调试端口 ' + companionPort + ' 启动直播伴侣（伴侣正在运行时是单实例，要先从托盘完全退出）'"
              @click="launchCompanion"
            >{{ companionBusy ? '启动中…' : companionLaunchText }}</button>
            <!-- 开始 / 停止合成一个按钮：未连接时是「开始监听」，连接成功后变成「停止监听」，停止后变回来 -->
            <button
              class="btn"
              :class="runningThis ? 'danger' : 'primary'"
              :disabled="starting || stopping"
              :title="listenBtnTitle"
              @click="toggleListen"
            >{{ listenBtnText }}</button>
            <!-- 「自动获取Cookie」只对配置里真有 cookie 的平台显示：演示数据 / 外部推送不读 Cookie，别给主播一个没用的按钮 -->
            <button
              v-if="hasCookieField"
              class="btn"
              :disabled="cookieBusy"
              :title="cookieBtnTitle"
              @click="onCookieBtn"
            >{{ cookieBtnText }}</button>
            <!-- 「清除 Cookie」所有能登录的平台都放在「自动获取Cookie」后面（抖音/视频号/B站/淘宝/快手/小红书/京东），
                 还没存过 Cookie 时置灰但仍显示，别让主播换到别的 tab 就找不到这颗按钮 -->
            <button
              v-if="hasCookieField && isLoginPlatform"
              class="btn small"
              :disabled="cookieBusy || !hasCookie"
              title="清空这个平台保存的登录 Cookie（换号或 Cookie 失效时用）"
              @click="clearCookie"
            >
              清除 Cookie
            </button>
          </div>

          <PlatformMockPanel v-if="platform === 'mock'" />
        </div>
      </div>
    </div>

    <!-- 实时消息流 -->
    <div class="panel" style="flex: 1; display: flex; flex-direction: column; min-height: 0">
      <span class="panel-title">
        实时消息流
        <!-- 2026-11-29 用户：条数 / 清空 / 全部显示 三个操作挨在一起放右上角。
             「启用 AI 回复」开关按用户 2026-12 要求从这里去掉：总闸只留在
             「开播准备 › 回复设置」，一个开关省得两处状态打架 -->
        <span class="actions msg-actions">
          <!-- 直播中才出现（2026-12 用户圈着「停止直播」说「在开始直播后见」）：收起 / 放回直播窗口。
               隐藏走窗口 hide 而不是 close —— 直播伴侣里选好的「窗口捕获」源不能掉，
               所以再点一下「显示窗口」回到的是同一个窗口，画面接着播。 -->
          <button
            v-if="liveOn"
            class="btn small wall-toggle"
            :class="{ on: wallShown }"
            type="button"
            :title="wallShown
              ? '隐藏直播窗口（绿幕窗口）：只收起不关闭，直播伴侣里的「窗口捕获」源不会掉，再点一下就显示回来'
              : '显示直播窗口（绿幕窗口）：直播伴侣抓的就是它，显示出来才知道现在播的是什么'"
            @click="toggleWall"
          >
            <span class="dot"></span>{{ wallShown ? '隐藏窗口' : '显示窗口' }}
          </button>
          <span class="hint">{{ msgs.length }} 条</span>
          <!-- 行数上限让用户自己改（2026-12：问完「超过 1000 条会不会吃 CPU/内存」紧跟着问「上限能不能自己改」）：
               只影响这张表显示多少行，平台连接 / 落库 / 播报完全不受影响 -->
          <span class="hint rows-set" :title="`实时消息流最多保留多少行（${ROWS_MIN}–${ROWS_MAX}）：只影响这张表显示的行数，不影响平台连接、落库和播报`">
            最多保留
            <input
              class="rows-input mono"
              type="number"
              :min="ROWS_MIN"
              :max="ROWS_MAX"
              step="50"
              :value="maxRows"
              @change="onRowsChange"
            />
            条
          </span>
          <button class="btn small" title="清空消息流（只清列表，不影响平台连接）" @click="clearMsgs">清空</button>
          <button v-if="aiReply && aiError" class="chip err" :title="'AI 调用失败：' + aiError.message" @click="openReplySettings">
            AI 调用失败
          </button>
          <button class="chip" :title="allFiltersOn ? '关闭全部消息显示' : '显示全部消息类型'" @click="toggleAllFilters">
            {{ allFiltersOn ? '全部隐藏' : '全部显示' }}
          </button>
        </span>
      </span>
      <div class="row" style="margin-bottom: 8px">
        <!-- 每条 chip 后面挂「这次会话收到多少条」：0 条也显示，
             免得主播点了「礼物」看到没变化，以为界面坏了（2026-12 反馈） -->
        <button class="chip" :class="{ on: filterChat }" :title="chipTip('chat')" @click="filterChat = !filterChat"><span class="dot"></span>聊天<span class="n" :class="{ zero: !cnt('chat') }">{{ cnt('chat') }}</span></button>
        <button class="chip" :class="{ on: filterGift }" :title="chipTip('gift')" @click="filterGift = !filterGift"><span class="dot"></span>礼物<span class="n" :class="{ zero: !cnt('gift') }">{{ cnt('gift') }}</span></button>
        <button class="chip" :class="{ on: filterLike }" :title="chipTip('like')" @click="filterLike = !filterLike"><span class="dot"></span>点赞<span class="n" :class="{ zero: !cnt('like') }">{{ cnt('like') }}</span></button>
        <button class="chip" :class="{ on: filterSocial }" :title="chipTip('social')" @click="filterSocial = !filterSocial"><span class="dot"></span>关注<span class="n" :class="{ zero: !cnt('social') }">{{ cnt('social') }}</span></button>
        <button class="chip" :class="{ on: filterMember }" :title="chipTip('member')" @click="filterMember = !filterMember"><span class="dot"></span>进场<span class="n" :class="{ zero: !cnt('member') }">{{ cnt('member') }}</span></button>
        <button class="chip" :class="{ on: filterFansclub }" :title="chipTip('fansclub')" @click="filterFansclub = !filterFansclub"><span class="dot"></span>粉丝团<span class="n" :class="{ zero: !cnt('fansclub') }">{{ cnt('fansclub') }}</span></button>
        <button class="chip" :class="{ on: filterStats }" @click="filterStats = !filterStats"><span class="dot"></span>观看统计</button>
        <button class="chip" :class="{ on: filterOnline }" @click="filterOnline = !filterOnline"><span class="dot"></span>在线人数</button>
        <button class="chip" :class="{ on: filterEmoji }" @click="filterEmoji = !filterEmoji"><span class="dot"></span>表情/进场特效</button>
      </div>
      <div ref="msgWrap" class="table-wrap" style="flex: 1 1 auto; min-height: 160px; max-height: max(220px, calc(100vh - 320px))">
        <div v-if="!msgs.length" class="empty">
          <div class="ico" v-html="ICON.chat"></div>
          <div class="t">还没有收到消息</div>
          <div class="s">选择平台并点击「{{ startBtnText }}」后，弹幕会实时出现在这里</div>
        </div>
        <table v-else class="grid">
          <thead>
            <tr>
              <th class="center" style="width: 52px">序号</th>
              <th style="width: 64px">时间</th>
              <th style="width: 120px">用户</th>
              <th style="width: 74px">事件</th>
              <th>内容</th>
              <th style="width: 40%">AI 回复</th>
            </tr>
          </thead>
          <tbody>
            <!-- v-memo：一条新弹幕进来时，其余几百行内容没变，不必逐格 patch。
                 依赖只列会变的字段（id / 正文 / 回复 / 回复类型 / 是否已播报）；
                 用户 / 时间 / 事件类型建行后不再变，别加进来白占比较成本。 -->
            <tr
              v-for="m in msgs"
              :key="m.id"
              v-memo="[m.id, m.text, m.reply, m.replyMedia, m.replySpoken]"
              :class="'msg-' + m.kind"
            >
              <td class="center">{{ m.seq }}</td>
              <td>{{ m.time }}</td>
              <td>{{ m.user }}</td>
              <td><span class="ev" :class="'ev-' + m.kind">{{ kindName(m.kind) }}</span></td>
              <td>{{ m.text }}</td>
              <td class="cell-reply" :title="replyTitle(m)">
                <span class="reply-text" :class="{ 'reply-media': !!REPLY_MEDIA_LABEL[m.replyMedia] }">{{ replyLabel(m) }}</span>
                <span v-if="m.reply && m.replySpoken === false" class="reply-tag" title="这条回复只展示、没有进入播报队列">未播报</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 直播平台页：平台单选 / 接入设置 / 抖音 Cookie 自动获取 / 开始-停止监听 / 实时消息流。
 * 与旧前端 旧的 web/app.js（已移除） 的 initPlatform + captureDouyinCookie + appendEvent 一一对应。 */
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { usePlatformCompanion } from '../lib/platform-companion.js';
import { usePlatformMessages } from '../lib/platform-messages.js';
import { state, toast, modal, onEvent, reloadConfigQuiet, flushSave } from '../lib/store.js';
import { GOTO_EVENT, getPath, setPath, clockOf } from '../lib/util.js';
/* 直播窗口（绿幕挂件窗口）的显示 / 隐藏：状态和外壳接口都在 lib/videoWall.js，
 * 顶栏、中控台、直播间页共用同一份，别在这里另建一套。 */
import { hideWallWindow, openWallWindow, videoQueueOn, wallShown } from '../lib/videoWall.js';
import PlatformPushPanel from '../components/PlatformPushPanel.vue';
import PlatformMockPanel from '../components/PlatformMockPanel.vue';

/* 平台列表与后端 utils/sources/manager.py 的 ORDER 一一对应，全部可直接选：
 * 没接真实平台时，「演示数据」能跑通采集→播报整条链路，「外部推送」由外部程序 POST /api/live/push。 */
const PLATFORMS = [
  /* 抖音只剩一个入口：「抖音」和「抖音（网页）」两个 tab 已合并，
   * 四条线路（页面 JS Hook / 网页 WSS / 伴侣调试端口 / 伴侣页面 Hook）在「通信方式」里选 */
  { key: 'douyin', label: '抖音' },
  { key: 'shipinhao', label: '视频号' },
  /* B站走官方 web 弹幕协议（免 Cookie 也能听），不给它线路选择：一条路，直接连 */
  { key: 'bilibili', label: 'B站' },
  { key: 'taobao', label: '淘宝' },
  { key: 'meituan', label: '美团' },
  /* 快手能填快手号（拼 live.kuaishou.com/u/<号>），也可以直接填直播间链接 */
  { key: 'kuaishou', label: '快手' },
  /* 小红书 / 京东 复用网页采集（web_base.py）：只填直播间链接，登录靠「自动获取Cookie」 */
  { key: 'xiaohongshu', label: '小红书' },
  { key: 'jd', label: '京东' },
  { key: 'push', label: '外部推送' },
  { key: 'mock', label: '演示数据' },
];
const PLATFORM_LABELS = {};
PLATFORMS.forEach((p) => {
  PLATFORM_LABELS[p.key] = p.label;
});
/* 老配置里抖音可能还叫 douyin_web（原来的「抖音（网页）」tab）：显示与比对一律折回 douyin */
const PLATFORM_ALIAS = { douyin_web: 'douyin', kspdd: 'kuaishou' };
function canonPlatform(name) {
  return PLATFORM_ALIAS[name] || name;
}
// 网页采集类平台叫「接入」，协议直连（抖音）叫「监听」，与同类直播助手文案一致
const WEB_PLATFORMS = ['shipinhao', 'taobao', 'meituan', 'kuaishou', 'xiaohongshu', 'jd'];
/* 能扫码登录的平台：后端 cookie_capture.LOGIN_SPECS，几个平台共用 /platform/cookie 接口
 * （B站登录只为了拿更稳的弹幕 token，游客态也能听，所以它同时出现在这里和「协议直连」里；
 *  快手也走同一条链路，不再只是「贴 Cookie」的按钮） */
// 美团直播弹幕不需要登录（pike / pullmsg 匿名可取），不在扫码登录平台里，
// 界面上的 Cookie 框和「自动获取Cookie」按钮也不会显示。
const LOGIN_PLATFORMS = ['douyin', 'shipinhao', 'bilibili', 'taobao', 'kuaishou', 'xiaohongshu', 'jd'];
const DEFAULT_HINT = '连接失败时优先检查直播间是否已开播，以及输入的房间 ID 是否正确。';
const COOKIE_POLL_MS = 1500;

/* 直播中才有「显示 / 隐藏直播窗口」这颗按钮：窗口是「开始直播」时打开的，停止直播后收拾起来，
 * 按钮跟着消失（2026-12 用户：截图圈着右上角「停止直播」说「在开始直播后见」）。 */
const liveOn = computed(() => !!(state.light && state.light.broadcasting));

const platform = ref('douyin');
const isWeb = computed(() => WEB_PLATFORMS.indexOf(platform.value) >= 0);
const platformLabel = computed(() => PLATFORM_LABELS[platform.value] || platform.value);
const startBtnText = computed(() => (isWeb.value ? '开始接入' : '开始监听'));
/* 取到登录 Cookie 后是否留着浏览器窗口（sources.keep_login_browser）：
 * 抓取器全局就一份，所以开关放在 sources 根上，不按平台分；store.js 对 state.cfg
 * 有深监听防抖自动落盘，改完不用手动保存（后端 PlatformLogin.start 读这个值传给抓取器）。 */
const keepLoginBrowser = computed({
  get: () => getPath(state.cfg, 'sources.keep_login_browser') === true,
  set: (v) => setPath(state.cfg, 'sources.keep_login_browser', !!v),
});


const sourceModeText = computed(() => {
  if (platform.value === 'push') return '外部程序推送接入';
  if (platform.value === 'mock') return '本地演示数据生成';
  /* 抖音 / 视频号的采集方式看「通信方式」选的是哪一条，别写死 */
  if (hasModeField.value) return currentModeLabel.value || '网页采集接入';
  return isWeb.value ? '网页采集接入' : '协议直连监听';
});

/* 采集源真实状态：/api/status 的 source 段（后端 manager.status()）。
 * running=true 只表示采集任务在跑；connected=false 表示正在退避重试（例如浏览器内核起不来、
 * 直播间打不开），此时界面必须显示「采集中断」+ 具体原因，不能显示已连接。 */
const src = ref({});
/* 当前正在跑的源的名字：换源时必须把上一条源的观看/在线人数清掉 */
const liveSourceName = ref('');
/* 「观看 / 在线」是直播源推过来的实时统计，任何时候都可能没有。
 * 切换平台 / 停止采集时必须清零：协议直连（抖音）不发统计事件，
 * 不清的话界面会一直挂着上一条源（尤其「演示数据」）的假人数。 */
function clearLiveStats() {
  state.online = 0;
  state.viewers = 0;
}
const sourceRunning = computed(() => !!src.value.running);
/* 正在跑的源（换 tab 时 onPlatformChange 会清掉 src.name，所以优先用 liveSourceName） */
const runningName = computed(() => String(liveSourceName.value || (src.value && src.value.name) || ''));
const runningLabel = computed(() => {
  const name = canonPlatform(runningName.value);
  return PLATFORM_LABELS[name] || name || '';
});
/* 按钮 / 「连接状态」卡只看当前 tab 自己的源：别的 tab 在监听时，这里必须是「开始接入」，
 * 不能因为后台有一个源在跑就把每个 tab 都显示成「停止接入」。 */
const runningThis = computed(() => sourceRunning.value && canonPlatform(runningName.value) === platform.value);
const runningElsewhere = computed(() => sourceRunning.value && !runningThis.value);
const sourceConnected = computed(() => runningThis.value && src.value.connected !== false);
/* 面板标题栏的徽章仍显示全局状态（折叠后也能一眼看到有没有在采集） */
const globalWord = computed(() => {
  if (!sourceRunning.value) return '未连接';
  if (src.value.connected === false) return '采集中断';
  return '已连接' + (runningLabel.value ? ' · ' + runningLabel.value : '');
});
/* 开始 / 停止合成一个按钮：只作用于当前 tab。
 *  - 当前 tab 没在跑：「开始监听」（网页采集类平台叫「开始接入」）
 *  - 当前 tab 正在跑：「停止监听 / 停止接入」
 * 别的 tab 在跑时，这里显示「开始…」，点了会先停掉那边再接入当前平台。 */
const starting = ref(false);
const stopping = ref(false);
const listenBtnText = computed(() => {
  if (starting.value) return isWeb.value ? '正在接入…' : '正在连接…';
  if (stopping.value) return '正在停止…';
  if (runningThis.value) return WEB_PLATFORMS.indexOf(canonPlatform(runningName.value)) >= 0 ? '停止接入' : '停止监听';
  return isWeb.value ? '开始接入' : '开始监听';
});
const listenBtnTitle = computed(() => {
  if (runningThis.value) return '断开当前采集，回到未连接状态';
  if (runningElsewhere.value) return '开始当前平台的采集（会先停掉正在监听的 ' + runningLabel.value + '）';
  return '连接当前平台的直播源，开始接收弹幕';
});
/* 抖音两个入口合并后，后端一些现成的文案还带着旧名字（「抖音（网页 · 线路1）」），
 * 界面统一折成「抖音 · 线路1」，免得看着像还有两个入口。老/新后端文案都能处理。 */
const LEGACY_TEXT = [
  ['抖音（网页 · 线路1）', '抖音 · 线路1'],
  ['抖音（网页 · 线路2）', '抖音 · 线路2'],
  ['抖音（伴侣 · 线路3）', '抖音 · 线路3'],
  ['抖音（伴侣 · 线路4）', '抖音 · 线路4'],
  ['抖音（网页）', '抖音'],
];
function tidySourceText(raw) {
  let text = String(raw || '');
  LEGACY_TEXT.forEach((pair) => {
    text = text.split(pair[0]).join(pair[1]);
  });
  return text;
}
/* 「采集没有连上」只显示当前选中那个源的错误：切到别的平台时，上一个源的历史错误不能再挂在这里 */
const sourceError = computed(() => {
  const st = src.value || {};
  /* 后端会说这条错误是哪个源留下的（errorSource）；拿不到时退回用 name。
   * 切到别的平台后，上一家的连接失败不该挂在当前平台上。 */
  const who = String(st.errorSource || st.name || '');
  if (who && canonPlatform(who) !== platform.value) return '';
  return tidySourceText(st.error || '');
});
/* 直播间信息下面这一行：各平台「怎么填」的说明（线路说明已按用户要求从选择框下面撤掉，改成 select 的 title） */
const fieldTip = computed(() => {
  const parts = [];
  if (platform.value === 'kuaishou') {
    parts.push('快手填快手号即可（会拼成 live.kuaishou.com/u/<号>），也可以直接填直播间链接。');
  }
  if (platform.value === 'bilibili') {
    parts.push('B站直接填房间号或直播间链接即可：弹幕走官方协议，游客态也能听，登录只是让连接更稳。');
  }
  if (platform.value === 'xiaohongshu') {
    parts.push('小红书必须填直播间链接（直播页或蒲公英/方舟中控台的完整地址，地址里带直播间 ID），弹幕靠浏览器打开直播页后拦截 websocket 帧，建议先点「自动获取Cookie」登录。');
  }
  if (platform.value === 'jd') {
    parts.push('京东填直播场次 ID 或直播间链接均可（场次 ID 会拼成 lives.jd.com/#/<ID>），弹幕靠拦截直播页的 websocket 帧，建议先点「自动获取Cookie」登录。');
  }
  if (platform.value === 'shipinhao') {
    if (listenMode.value === 'http') {
      parts.push('视频号 HTTP 直连（备用）不打开浏览器：链接可留空；必须已开播，且登录 Cookie 有效（失效要重新扫码）。');
    } else {
      parts.push('视频号中控台接口旁路（推荐）会打开中控台：链接留空直接开中控台；旁路读取 live/msg 接口，DOM 只做兜底；需要先点「自动获取Cookie」登录，未开播会跳回首页；无头被拦时自动切可见浏览器。');
    }
  }
  return parts.join(' ');
});
/* Cookie 框下面的说明：能扫码登录的说登录状态，不能的就说一声「只注入不上传」 */
const cookieTip = computed(() =>
  isLoginPlatform.value ? loginHint.value : '整段粘进来即可；Cookie 只在打开直播页时注入，不上传。'
);
const sourceWord = computed(() => {
  if (!runningThis.value) return '未连接';
  return sourceConnected.value ? '已连接' : '采集中断';
});
/* 人数是「正在跑的源」推过来的：当前 tab 没在采集时不要拿别的平台的数据充数 */
const viewersShown = computed(() => (runningElsewhere.value ? '—' : state.viewers || '—'));
const onlineShown = computed(() => (runningElsewhere.value ? '—' : state.online || '—'));

/* 表单按平台能力显示：除演示 / 外部推送外都要一个「直播间」框（房间号和链接合在一起填），
 * Cookie 只有后端配置里真有 cookie 字段的平台（抖音、视频号）才显示 */
const hasLiveField = computed(() => ['mock', 'push'].indexOf(platform.value) < 0);
/* 「通信方式」下拉对每个平台入口都只有一个配置键：sources.<平台>.listen_mode。
 * 有可选道道的是：抖音（4 条线路）、视频号（中控台 / HTTP）、B站（登录态 / 游客）、
 * 淘宝 / 美团 / 快手 / 小红书 / 京东（无头 / 可见浏览器）。其余平台只有一条路，不显示这个下拉。 */
const MODE_PLATFORMS = ['douyin', 'shipinhao', 'bilibili', 'taobao', 'meituan', 'kuaishou', 'xiaohongshu', 'jd'];
const hasModeField = computed(() => MODE_PLATFORMS.indexOf(platform.value) >= 0);
/* 抖音四种方式与 douyin_companion / douyin / douyin_web 三条实现对应：
 * 线路1 = 网页里注入 JS Hook（douyin_web 的默认方式）
 * 线路2 = 旁路直播间 websocket 解 protobuf（douyin 的默认方式）
 * 线路3 = 自己拉起直播伴侣的调试端口，从 CDP 抓 websocket 帧
 * 线路4 = 连已就绪的调试端口，在伴侣页面上注入 JS Hook */
const DOUYIN_MODES = [
  { key: 'hook', label: '线路1 · 页面 JS Hook' },
  { key: 'wss', label: '线路2 · 网页 WSS 拦截' },
  { key: 'companion', label: '线路3 · 直播伴侣调试端口' },
  { key: 'companion_hook', label: '线路4 · 直播伴侣页面 Hook' },
];
/* 视频号两种方式：web 是推荐的中控台接口旁路（浏览器里旁路 live/msg），http 是备用直连（用 Cookie 请求接口，不占浏览器） */
const SHIPINHAO_MODES = [
  { key: 'web', label: '中控台接口旁路 · 推荐' },
  { key: 'http', label: 'HTTP 直连 · 备用' },
];
/* 淘宝 / 美团 / 快手 / 小红书 / 京东 共用一套网页采集（utils/sources/web_base.py），差别只有浏览器有没有窗口。
 * 无头省资源、是默认；被拦（滑块 / 验证码）时就换可见浏览器，人能在窗口里自己过一遍。
 * 登录态要在「自动获取Cookie」的窗口里完成（那套 Cookie 会写回配置）；在接入后弹出的直播页里直接登录不会被保存。 */
const WEB_MODES = [
  { key: 'web', label: '网页采集 · 无头浏览器' },
  { key: 'visible', label: '网页采集 · 可见浏览器' },
];
/* 美团不再把“无头/可见浏览器”当通信方式；直接列三条真实采集通道（后端 MeituanSource._collect 按此强制走）。
 * 浏览器通道的窗口仍由 sources.meituan.headless 决定（默认无头）。 */
const MEITUAN_MODES = [
  { key: 'pike', label: 'pike 直连 · 不占浏览器' },
  { key: 'browser', label: '浏览器 · DOM 采集' },
  { key: 'pullmsg', label: 'pullmsg 轮询 · H5 兜底接口' },
];
const MEITUAN_LEGACY_MODES = { web: 'pike', visible: 'browser' };
/* B站走官方 web 弹幕协议，根本不开浏览器：ws = 用登录 Cookie 鉴权，guest = 全程游客（忽略 Cookie）。
 * 游客这条是给「Cookie 还在但一连就被踢（连上→鉴权→断开」死循环）时用的。 */
const BILIBILI_MODES = [
  { key: 'ws', label: '协议直连 · 官方 WebSocket' },
  { key: 'guest', label: '协议直连 · 游客模式（忽略 Cookie）' },
];
const MODES_BY_PLATFORM = {
  douyin: DOUYIN_MODES,
  shipinhao: SHIPINHAO_MODES,
  bilibili: BILIBILI_MODES,
  taobao: WEB_MODES,
  meituan: MEITUAN_MODES,
  kuaishou: WEB_MODES,
  xiaohongshu: WEB_MODES,
  jd: WEB_MODES,
};
const currentModes = computed(() => MODES_BY_PLATFORM[platform.value] || []);
const currentModeLabel = computed(() => {
  const hit = currentModes.value.find((m) => m.key === listenMode.value);
  return hit ? hit.label : '';
});
/* 老配置里的 listen_mode 取值（web / desktop / companion_patch）统一折到四种之一 */
const LEGACY_MODES = { web: 'hook', desktop: 'companion_hook', companion_patch: 'companion_hook' };
const listenMode = computed(() => {
  const modes = currentModes.value;
  const raw = String(getPath(state.cfg, 'sources.' + confKeyOf(platform.value) + '.listen_mode') || '')
    .trim()
    .toLowerCase();
  if (platform.value === 'shipinhao') return raw === 'http' ? 'http' : 'web';
  if (platform.value === 'douyin') {
    const key = LEGACY_MODES[raw] || raw;
    /* 没选过：默认线路2（旁路 WSS，也就是原来「抖音」tab 的老行为） */
    return DOUYIN_MODES.some((m) => m.key === key) ? key : 'wss';
  }
  if (platform.value === 'meituan') {
    /* 老配置的 web（无头浏览器）/ visible（可见浏览器）折成新通道；没选过默认 pike */
    const key = MEITUAN_LEGACY_MODES[raw] || raw;
    return MEITUAN_MODES.some((m) => m.key === key) ? key : 'pike';
  }
  /* 其余平台没选过就用第一条（B站 官方 WebSocket / 网页采集 无头浏览器） */
  if (!modes.length) return '';
  return modes.some((m) => m.key === raw) ? raw : modes[0].key;
});
function onListenModeChange(key) {
  if (!currentModes.value.some((m) => m.key === key)) return;
  setPath(state.cfg, 'sources.' + confKeyOf(platform.value) + '.listen_mode', key);
}
const listenModeHint = computed(() => {
  if (platform.value === 'shipinhao') {
    if (listenMode.value === 'http') {
      return 'HTTP 直连（备用）：不启动浏览器，用登录 Cookie 直接请求视频号中控台 live/msg 接口；需要主播已开播，Cookie 失效要重新扫码。';
    }
    return '中控台接口旁路（推荐）：无头浏览器打开视频号中控台，旁路 live/msg 接口采集（DOM 兜底）；无头被拦时会自动切一次可见浏览器。';
  }
  if (platform.value === 'bilibili') {
    if (listenMode.value === 'guest') return '强制游客鉴权，完全不用上面那份 Cookie：Cookie 被风控、连上就被踢时切这条。';
    return '官方 web 弹幕协议，不开浏览器；有 Cookie 就走登录鉴权，没有也能以游客身份听。';
  }
  if (platform.value === 'meituan') {
    if (listenMode.value === 'pike') {
      return 'pike IM 直连：不启浏览器，用 livegeneralinfo 的 alias 登录 pike 拉实时弹幕；需直播间正在直播。';
    }
    if (listenMode.value === 'pullmsg') {
      return 'H5 自己的 pullmsg HTTP 轮询兜底：不是主通道，会话无效或直播间安静时可能拿不到；建议优先 pike / 浏览器。';
    }
    return '浏览器打开美团 H5 观看页：同时解析 pike WebSocket 帧和 .message-item DOM；窗口是否显示由 headless 决定。';
  }
  if (['taobao', 'kuaishou', 'xiaohongshu', 'jd'].indexOf(platform.value) >= 0) {
    if (listenMode.value === 'visible') return '会弹出浏览器窗口：无头被拦（滑块 / 验证码）时用这条，在窗口里过一遍再采集。要登录请点上面的「自动获取Cookie」——只有那个窗口的登录 Cookie 会被保存，在这个直播页里直接登录不会保存。';
    return '无头浏览器采集，不弹窗口、省资源；被拦了就换成「可见浏览器」。';
  }
  if (listenMode.value === 'hook') return '在网页直播间里注入脚本直接读弹幕，需要登录 Cookie。';
  if (listenMode.value === 'wss') return '旁路拦截直播间的 websocket 帧解 protobuf，需要登录 Cookie。';
  if (listenMode.value === 'companion') return '自己以调试端口启动直播伴侣，抓它的 websocket 帧；不需要登录，启动前要先退出正在运行的伴侣。';
  return '连上已开着调试端口的直播伴侣，在伴侣页面上注入脚本读弹幕；不需要登录。';
});
const { COMPANION_MODES, DEFAULT_COMPANION_PORT, isCompanionMode, companionPath, companionPort, companionInfo,
  companionBusy, companionMsg, companionOk, companionBlocked, companionBlockedHint, companionUnlockText,
  companionDetectText, companionLaunchText, companionModeTip, onCompanionPathInput, onCompanionPortInput, refreshCompanion,
  pickCompanion, unlockCompanion, launchCompanion } = usePlatformCompanion({ platform, listenMode, state, getPath, setPath, api, toast });


/* Cookie 只对靠浏览器读弹幕的线路有意义（线路1/线路2 都要登录态）；
 * 线路3/4 抓的是直播伴侣的调试端口，不需要 Cookie，别让主播填一个用不上的框。
 * 「自动获取Cookie」按钮跟 hasCookieField 同一个开关，否则会留下一个点了就报错的按钮。
 * 抖音/视频号读 listenMode（别的平台没有通信方式可选），别被它们的线路值挡住。 */
const hasCookieField = computed(() => {
  if (!('cookie' in srcBox(platform.value))) return false;
  /* 美团直播的弹幕（pike 直连 / pullmsg）匿名就能取，不用登录也不用 Cookie，
   * 这个 tab 下不显示 Cookie 输入框和「自动获取Cookie」按钮（用户 2026-12 要求去掉）。 */
  if (platform.value === 'meituan') return false;
  /* 抖音只有线路3/4 不吃 Cookie（抓的是直播伴侣的调试端口）；
   * 视频号 / B站 / 网页采集平台的每种方式都要登录态（B站游客模式填了也不生效，但别把框藏掉：
   * 从游客切回官方 WebSocket 时还得能看到原来那份 Cookie）。 */
  if (platform.value !== 'douyin') return true;
  return ['hook', 'wss'].indexOf(listenMode.value) >= 0;
});

/* 状态行文案 */
const stateText = ref('状态: 等待连接');
const liveHint = ref(DEFAULT_HINT);
/* 顶部状态卡只显示状态词，去掉后端文案里的「状态:」前缀 */
const stateTextShort = computed(() => {
  if (runningElsewhere.value) return '未连接 · 正在监听 ' + runningLabel.value;
  return String(stateText.value || '').replace(/^状态[:：]\s*/, '') || '等待连接';
});

const ICON = {
  chat:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M20.5 12a7.5 7.5 0 0 1-10.9 6.7L4.5 20l1.3-5.1A7.5 7.5 0 1 1 20.5 12z"/><path d="M9 11h6M9 14h4"/></svg>',
  /* 面板折叠按钮的上下箭头：展开时朝上（表示点一下收起来） */
  chevUp:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M6 15l6-6 6 6"/></svg>',
  chevDown:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M6 9l6 6 6-6"/></svg>',
  /* 「直播间信息」标题后面那个 ? ：点开才展开说明（原本常驻在按钮行右边） */
  help:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
    '<circle cx="12" cy="12" r="8.6"/><path d="M9.7 9.4a2.4 2.4 0 1 1 3.1 2.3c-.6.2-.9.7-.9 1.3v.5"/>'
    + '<path d="M12 16.9h.01"/></svg>',
};

/* 「直播平台接入」整块的展开 / 折叠：折叠后只留标题栏（平台名 + 连接徽章 + 展开按钮），
 * 把高度让给下面的实时消息流。状态记在 localStorage，重启客户端后保持上次的样子。 */
const ACCESS_KEY = 'livestream.platform.accessOpen';
function readAccessOpen() {
  try {
    return localStorage.getItem(ACCESS_KEY) !== '0';
  } catch (err) {
    return true; // localStorage 不可用时默认展开
  }
}
const accessOpen = ref(readAccessOpen());
function toggleAccess() {
  accessOpen.value = !accessOpen.value;
  try {
    localStorage.setItem(ACCESS_KEY, accessOpen.value ? '1' : '0');
  } catch (err) {
    /* 记不住就算了，不影响折叠本身 */
  }
}

/* 输入框草稿：旧前端把这几项按当前平台映射到 cfg.sources.<平台>.xxx，切换平台时重新同步
 * liveDraft 是「直播间」那一个合并框（房间号和链接共用一个输入框） */
const liveDraft = ref('');
/* 合并框的占位文案按平台说清「填什么」 */
const liveFieldPlaceholder = computed(() => {
  if (platform.value === 'meituan') return '门店直播 ID 或直播间链接';
  if (platform.value === 'kuaishou') return '快手号或直播间链接，例如 3x9abc / https://live.kuaishou.com/u/3x9abc';
  if (platform.value === 'shipinhao') {
    if (listenMode.value === 'http') return 'HTTP 直连不需要直播间链接（可留空）';
    return '视频号直播间链接（留空则直接打开中控台）';
  }
  if (platform.value === 'bilibili') return 'B站房间号或直播间链接，例如 22637261 / https://live.bilibili.com/22637261';
  if (platform.value === 'taobao') return '淘宝直播间链接';
  if (platform.value === 'xiaohongshu') return '小红书直播间链接（必须完整链接，不能只填号）';
  if (platform.value === 'jd') return '京东直播场次 ID 或直播间链接，例如 123456 / https://lives.jd.com/#/123456';
  return '房间号或直播间链接，例如 12345678 / https://live.douyin.com/12345678';
});
const cookieDraft = ref('');

/* 老配置里的 douyin_web 源一直读 sources.douyin 这个配置节（后端 douyin_web.py 的
 * CONF_KEY 就是 "douyin"）：界面统一按同一份配置读写，免得再出现「存不进去」的老问题。 */
function confKeyOf(name) {
  return name === 'douyin_web' ? 'douyin' : name;
}

function srcBox(name) {
  const box = getPath(state.cfg, 'sources.' + confKeyOf(name));
  return box && typeof box === 'object' ? box : {};
}

function syncPlatformFields() {
  const name = platform.value;
  const box = srcBox(name);
  cookieDraft.value = oneLineCookie(box.cookie || '');
  /* 一个框两用：存过链接就显示链接，否则显示房间号 */
  const link = String(box.live_url || '').trim();
  if (link) {
    liveDraft.value = link;
  } else if (name === 'meituan') {
    liveDraft.value = box.live_id || getPath(state.cfg, 'meituan.live_id') || '';
  } else if (name === 'douyin' || name === 'douyin_web') {
    liveDraft.value = box.live_room_id || getPath(state.cfg, 'live_room_id') || '';
  } else if (
    ['kuaishou', 'bilibili', 'xiaohongshu', 'jd'].indexOf(name) >= 0
  ) {
    liveDraft.value = box.live_room_id || '';
  } else {
    liveDraft.value = '';
  }
}

/* 按钮下面那行提示：默认就是「连接失败时优先检查…」，只有推送/演示两个源需要换文案。
 * 线路1/2/3 的说明放在顶部状态卡（sourceModeText），别再堆到这里。 */
function resetHint() {
  const name = platform.value;
  if (name === 'push') {
    liveHint.value = '外部推送：由外部抓取程序 POST /api/live/push 把弹幕推进来。';
  } else if (name === 'mock') {
    liveHint.value = '演示数据：本地造弹幕验证播报链路；弹幕按「开播准备 › 主播设置」里的禁止事项关键词来问（如「主推化妆品」就问化妆品），先填好提示词演示才对路。';
  } else {
    liveHint.value = DEFAULT_HINT;
  }
}

/* 「直播间信息」标题后面的 ? 浮层：点开才显示这段说明（原来它常驻在
 * 按钮行右边，白占一行宽度）。再点图标 / 点浮层外面 / 切平台都会收起来。 */
const tipOpen = ref(false);
function toggleTip() {
  tipOpen.value = !tipOpen.value;
}
function closeTip() {
  tipOpen.value = false;
}
function onDocClick(e) {
  if (!tipOpen.value) return;
  const t = e.target;
  if (t && typeof t.closest === 'function' && t.closest('.tip-pop, .tip-btn')) return;
  tipOpen.value = false;
}

function onPlatformChange(name) {
  platform.value = name;
  setPath(state.cfg, 'sources.current', name);
  syncPlatformFields();
  resetHint();
  closeTip();
  refreshLoginStatus();
  /* 切平台时上一条源（尤其刚连接失败留下的）的错误不能再挂到新平台上：
   * 只保留「正在跑的源就是当前选中的源」那种情况。 */
  const who = String((src.value || {}).name || '');
  if (who !== name) {
    src.value = Object.assign({}, src.value, { name: '', error: '' });
  }
  if (!sourceRunning.value) stateText.value = '状态: 等待连接';
}

/* 房间号：抖音/抖音网页都写 sources.douyin.live_room_id（后端两个源都从这里读），
 * 美团写 sources.meituan.live_id（MeituanSource 实读的字段），同时保留旧的顶层字段兼容老配置 */
function writeRoom(v) {
  setPath(state.cfg, 'live_room_id', v);
  if (platform.value === 'douyin' || platform.value === 'douyin_web') setPath(state.cfg, 'sources.douyin.live_room_id', v);
  if (platform.value === 'meituan') {
    setPath(state.cfg, 'meituan.live_id', v);
    setPath(state.cfg, 'sources.meituan.live_id', v);
  }
  /* 快手写自己的配置节（后端 KuaishouSource 的 CONF_KEY 就是 kuaishou） */
  if (platform.value === 'kuaishou') setPath(state.cfg, 'sources.kuaishou.live_room_id', v);
  /* B站只认 sources.bilibili.live_room_id（后端 BilibiliSource.room_input 从这里读，也接受整条链接） */
  if (platform.value === 'bilibili') setPath(state.cfg, 'sources.bilibili.live_room_id', v);
  /* 小红书 / 京东 各写自己的配置节（后端 CONF_KEY 就是平台名） */
  if (['xiaohongshu', 'jd'].indexOf(platform.value) >= 0) {
    setPath(state.cfg, 'sources.' + platform.value + '.live_room_id', v);
  }
}

/* 直播间链接：写当前平台真正读的那个配置节（抖音（网页）也写 sources.douyin） */
function writeUrl(v) {
  setPath(state.cfg, 'sources.' + confKeyOf(platform.value) + '.live_url', v);
}

/* 填的是链接还是房间号：带协议头、带域名点号 + 斜杠、或者干脆含斜杠，都算链接 */
function looksLikeLink(text) {
  return /^https?:\/\//i.test(text) || /^\/\//.test(text) || text.indexOf('/') >= 0;
}

/* 合并后的「直播间」输入框：一个框同时喂 live_url 和 live_room_id，
 * 填链接就存链接（顺手抠出里面的房间号），填号就存号（并把旧链接清掉）。 */
function onLiveInput(raw) {
  const text = String(raw || '').trim();
  liveDraft.value = raw;
  if (!text) {
    writeUrl('');
    writeRoom('');
    return;
  }
  if (looksLikeLink(text)) {
    writeUrl(text);
    const hit = text.match(/\d{3,}/);
    writeRoom(hit ? hit[0] : '');
    return;
  }
  writeUrl('');
  writeRoom(text);
}

/* 单行输入框只显示一行：老配置里带换行的 Cookie 在显示时先折成 "k1=v1; k2=v2"（不像
 * normalizeCookie 那样剥尾部分号，否则打字打到 "; " 时会被吃掉一个字符） */
function oneLineCookie(raw) {
  return String(raw || '')
    .split(/\r\n|\r|\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .join('; ');
}

/* Cookie 输入框是单行，但浏览器里复制出来的 Cookie 经常一行一个 name=value（粘贴进单行框时
 * 换行可能被保留也可能被吞掉，扫码回填/历史配置里也可能带换行）。
 * 存配置前统一折成 "k1=v1; k2=v2" 单行：后端 _cookie_items / cookie_pairs 都按 ";" 切，
 * 中间夹着换行时后半段会被当成前一个 cookie 的值，注入到浏览器里就失效了。 */
function normalizeCookie(raw) {
  return String(raw || '')
    .split(/\r\n|\r|\n/)
    .map((line) => line.trim().replace(/;+$/, '').trim())
    .filter(Boolean)
    .join('; ');
}

function onCookieInput(v) {
  cookieDraft.value = v;
  // 一律按「源真正读的那个配置节」写：抖音（网页）写到 sources.douyin.cookie
  setPath(state.cfg, 'sources.' + confKeyOf(platform.value) + '.cookie', normalizeCookie(v));
}

/* 单行输入框里粘贴多行 Cookie 时，浏览器会把换行直接吞掉（"a=1\nb=2" 变成 "a=1b=2"），
 * 事后再折就找不回边界了。所以在 paste 阶段先接住剪贴板原文，折成 "; " 一行插到光标处，
 * 剩下的照旧交给 onCookieInput 落盘。单行粘贴不插手，走浏览器默认行为。 */
function onCookiePaste(e) {
  const dt = e.clipboardData || (typeof window !== 'undefined' ? window.clipboardData : null);
  const raw = dt ? dt.getData('text/plain') || dt.getData('text') || '' : '';
  if (!raw || !/[\r\n]/.test(raw)) return;
  const folded = normalizeCookie(raw);
  if (!folded) return;
  e.preventDefault();
  const el = e.target;
  if (!el || typeof el.selectionStart !== 'number') return;
  const start = el.selectionStart;
  const end = el.selectionEnd == null ? start : el.selectionEnd;
  /* 拼接前把两端多余的分号吃掉，免得粘成 "a=1; ; b=2" */
  const before = el.value.slice(0, start).replace(/\s*;\s*$/, '');
  const after = el.value.slice(end).replace(/^\s*;\s*/, '');
  let next = folded;
  if (before) next = before + '; ' + next;
  if (after) next = next + '; ' + after;
  onCookieInput(next);
  /* 光标停在刚粘进来的这一段末尾（.value 没变，Vue 不会重设 value，光标就不会跳回行尾） */
  el.value = next;
  const caret = (before ? before.length + 2 : 0) + folded.length;
  try { el.setSelectionRange(caret, caret); } catch (err) { /* 无焦点环境不支持，忽略 */ }
}

/* ───────────── 开始 / 停止 ───────────── */
/* 顶栏那一个按钮：在跑就停，没跑就开始（忙碌时忽略重复点击） */
async function toggleListen() {
  if (starting.value || stopping.value) return;
  if (runningThis.value) await stopSource();
  else await startSource();
}

async function startSource() {
  const name = platform.value;
  if (!name) {
    toast('请先选择直播平台', 'warn');
    return;
  }
  await nextTick();
  await flushSave();
  starting.value = true;
  /* 重连/换平台时先把上一次的人数清掉，等新源的统计事件回来再填 */
  clearLiveStats();
  stateText.value = '状态: 正在连接...';
  try {
    const r = await api('POST', '/source/start', { name: name });
    toast((isWeb.value ? '已开始接入：' : '已开始监听：') + (PLATFORM_LABELS[name] || name), 'ok');
    if (r && r.status) {
      renderSourceStatus(r.status);
    } else {
      /* 老接口没带 status 时也把按钮切过去，别让主播连点两次「开始监听」 */
      src.value = { name: name, running: true, connected: false };
    }
  } catch (err) {
    // 后端 400 的 detail 是可读原因（缺地址、未知平台、依赖缺失），直接留在界面上。
    // 带上 name：切到别的平台时 sourceError 会按平台过滤，不会把这条错误挂在别的源头上。
    toast('连接失败：' + err.message, 'err');
    src.value = { name: name, running: false, connected: false, error: String(err.message || '') };
    stateText.value = '状态: 连接失败';
  } finally {
    starting.value = false;
  }
}

async function stopSource() {
  if (stopping.value) return;
  stopping.value = true;
  try {
    const r = await api('POST', '/source/stop');
    clearLiveStats();
    if (r && r.status) renderSourceStatus(r.status);
    else src.value = { ...(src.value || {}), running: false, connected: false };
    stateText.value = '状态: 已停止';
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    stopping.value = false;
  }
}

/* 后端 status.source 是唯一真源：running/connected/error 三个字段决定界面文案 */
function renderSourceStatus(st) {
  if (!st) return;
  const name = String(st.name || '');
  /* 停了采集，或换了一个源：上一条源的在线人数不能留在界面上 */
  if (!st.running || (name && liveSourceName.value && name !== liveSourceName.value)) clearLiveStats();
  if (name) liveSourceName.value = name;
  src.value = st;
  if (st.running) {
    /* note 是源自己给的一句说明（B站未开播时是「直播间未开播，等待开播中」），
     * 有 note 就顶替「采集中断」，不然主播以为是自己把链接填错了 */
    const note = String(st.note || '').trim();
    if (st.connected === false) stateText.value = '状态: ' + (note || '采集中断，正在重试');
    /* 视频号连上了中控台但还没找到弹幕列表时也会给 note：这时别报「已连接」，直接说在找什么 */
    else if (note) stateText.value = '状态: ' + note;
    else stateText.value = '状态: 已连接 · ' + (st.label || st.name || '');
  } else {
    stateText.value = String(st.error || '').trim() ? '状态: 连接失败' : '状态: 未连接';
  }
}

/* ───────────── 扫码登录 / 连接状态（抖音 + 视频号 + B站 + 淘宝 + 快手 + 小红书 + 京东；美团免登录） ───────────── */
const cookieBusy = ref(false);
let captureToken = 0;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/* 登录状态一律来自后端 /platform/cookie：status = none / pending / ok / expired，
 * 判定依据是「配置里有没有 cookie + 最近登录时间 + cookie 过期时间」，前端不自己猜。 */
const isLoginPlatform = computed(() => LOGIN_PLATFORMS.indexOf(platform.value) >= 0);
const cookieBtnText = computed(() => {
  if (cookieBusy.value) return '等待登录…';
  // 所有能登录的平台按钮统一叫「自动获取Cookie」（2026-12 用户要求）：
  // 抖音/视频号/B站/淘宝/快手/小红书/京东走的是同一套浏览器登录取 Cookie，别再按平台换按钮名。
  return '自动获取Cookie';
});
/* 按钮 hover 说明：主播最常问的就是「点了会不会让我自己复制 Cookie」。
 * 能扫码的平台一律说清「登录成功后自动保存」，不能扫码的如实说只能手工粘贴。 */
const cookieBtnTitle = computed(() => {
  if (!isLoginPlatform.value) {
    return platformLabel.value + ' 暂不支持自动获取，请手工粘贴 Cookie';
  }
  return '点开浏览器登录一次，登录成功后 Cookie 会自动保存到配置（不用手工复制）';
});
const loginStatus = ref({});
const hasCookie = computed(() => String(cookieDraft.value || '').trim().length > 0);
const loginBadge = computed(() => {
  const st = loginStatus.value || {};
  const status = String(st.status || 'none');
  if (status === 'pending') return { text: '等待扫码', cls: 'warn' };
  if (status === 'ok') {
    return st.has_login ? { text: '已连接', cls: 'ok' } : { text: '已连接 · 未识别登录态', cls: 'warn' };
  }
  if (status === 'expired') return { text: '已过期', cls: 'warn' };
  return { text: '未连接', cls: 'mute' };
});
/* 抖音只给登录用户推礼物消息：游客身份下聊天/点赞/进场/粉丝团都正常，礼物一条都不来。
 * 判定用后端的 has_login（/platform/cookie），前端不自己猜 cookie 里有没有 sessionid；
 * 线路3/4（直播伴侣）自带登录态，不提示。 */
const giftGuestHint = computed(() => {
  if (platform.value !== 'douyin') return '';
  if (COMPANION_MODES.indexOf(listenMode.value) >= 0) return '';
  const st = loginStatus.value || {};
  if (st.has_login) return '';
  return (
    '抖音只给登录用户推礼物消息：现在是游客身份，聊天/点赞/进场/粉丝团都正常，' +
    '但礼物一条都收不到。点「自动获取Cookie」扫码登录后再重启监听。'
  );
});
const loginHint = computed(() => {
  const st = loginStatus.value || {};
  const bits = [];
  if (st.message) bits.push(st.message);
  if (st.login_at) bits.push('最近登录：' + st.login_at);
  if (st.expires_at) bits.push((st.expiry_estimated ? '预计过期：' : '过期时间：') + st.expires_at);
  // 按钮名统一是「自动获取Cookie」，别写死「扫码登录」——界面上没有这个按钮
  return bits.join(' · ') || '点「' + cookieBtnText.value + '」打开浏览器登录一次，Cookie 会自动保存到配置。';
});

async function refreshLoginStatus() {
  if (!isLoginPlatform.value) {
    loginStatus.value = {};
    return;
  }
  try {
    const r = await api('GET', '/platform/cookie?source=' + encodeURIComponent(platform.value));
    loginStatus.value = r || {};
  } catch (err) {
    // 老版本后端没有这个接口时保持「未连接」，不影响采集
    loginStatus.value = {};
  }
}

async function onCookieBtn() {
  if (cookieBusy.value) return;
  if (!isLoginPlatform.value) {
    toast(
      platform.value === 'push'
        ? '外部推送不需要 Cookie：由抓取程序直接 POST /api/live/push 推进弹幕。'
        : hasCookieField.value
          ? platformLabel.value + ' 暂不支持扫码获取，请点下面的 Cookie 文本框手工粘贴整段 Cookie。'
          : platformLabel.value + ' 的采集不读 Cookie 配置，不需要填写。',
      'warn'
    );
    return;
  }
  if (platform.value === 'douyin') {
    if (await captureDouyinCookie()) return;
  } else if (await capturePlatformCookie()) {
    return;
  }
  await manualCookie();
}

/* 视频号 / B站 / 淘宝 / 快手 / 小红书 / 京东：同一套扫码流程，平台差异全在后端 LOGIN_SPECS 里 */
async function capturePlatformCookie() {
  const token = ++captureToken;
  const name = platform.value;
  let st = null;
  try {
    st = await api('POST', '/platform/cookie/capture', { source: name });
  } catch (err) {
    toast('无法打开浏览器：' + err.message, 'err');
    return false;
  }
  cookieBusy.value = true;
  loginStatus.value = st || {};
  liveHint.value = platformLabel.value + '：浏览器已打开，请在弹出的窗口里扫码或登录，登录成功后 Cookie 会自动保存并重新接入。';
  toast('已打开浏览器，请在里面登录' + platformLabel.value, 'ok');
  const deadline = Date.now() + 5 * 60 * 1000;
  try {
    while (Date.now() < deadline && token === captureToken) {
      await sleep(COOKIE_POLL_MS);
      if (token !== captureToken) break;
      try {
        st = await api('GET', '/platform/cookie?source=' + encodeURIComponent(name));
      } catch (err) {
        continue;
      }
      loginStatus.value = st || {};
      if (st && st.message) liveHint.value = st.message;
      /* 抓取器还在等扫码时，哪怕旧 Cookie 让 status 仍是 ok 也不能收工；等 running=false 再判断。
         老后端没有 running 字段时才退回按 status 判断。 */
      if (st && (st.running === false || (st.running === undefined && (st.status === 'ok' || st.status === 'expired')))) break;
    }
  } finally {
    if (token === captureToken) cookieBusy.value = false;
  }
  const loginOk = !!(st && st.status === 'ok' && st.has_login !== false);
  if (loginOk) {
    await reloadConfigQuiet();
    syncPlatformFields();
    resetHint();
    const label = PLATFORM_LABELS[name] || name;
    toast('已保存' + label + '登录 Cookie（' + (st.cookieLen || 0) + ' 字符）', 'ok');
    /* 2026-12 用户：淘宝扫码登录后，正在接入的页面用的还是旧游客 Cookie（页面一直写「请登录」、
       收不到弹幕）。登录态存下来后把当前平台的采集重启一遍，新 Cookie 立刻生效 */
    if (runningThis.value && canonPlatform(platform.value) === canonPlatform(name)) {
      toast(label + '登录已生效，正在重新接入', 'ok');
      await stopSource();
      await startSource();
    }
    return true;
  }
  toast((st && st.message) || '没有获取到 Cookie', 'err');
  liveHint.value = '自动获取Cookie没有成功，可以点「' + cookieBtnText.value + '」重试，或手工粘贴 Cookie。';
  return false;
}

async function clearCookie() {
  try {
    const r = await api('POST', '/platform/cookie/clear', { source: platform.value });
    loginStatus.value = r || {};
    await reloadConfigQuiet();
    syncPlatformFields();
    toast('已清除' + platformLabel.value + '登录 Cookie', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function captureDouyinCookie() {
  const token = ++captureToken;
  const url = looksLikeLink(liveDraft.value) ? String(liveDraft.value || '').trim() : '';
  let st = null;
  try {
    const r = await api('POST', '/douyin/cookie/capture', { url: url });
    st = (r && r.state) || {};
  } catch (err) {
    toast('无法打开浏览器：' + err.message, 'err');
    return false;
  }
  cookieBusy.value = true;
  liveHint.value = '浏览器已打开：请在弹出的窗口里扫码或输入账号密码登录抖音，登录成功后 Cookie 会自动填回。';
  toast('已打开浏览器，请在里面登录抖音', 'ok');
  const deadline = Date.now() + 5 * 60 * 1000;
  try {
    while (Date.now() < deadline && token === captureToken) {
      await sleep(COOKIE_POLL_MS);
      if (token !== captureToken) break;
      try {
        const r = await api('GET', '/douyin/cookie');
        st = (r && r.state) || {};
      } catch (err) {
        continue;
      }
      if (st && st.message) liveHint.value = st.message;
      if (st && (st.loggedIn || !st.running)) break;
    }
  } finally {
    if (token === captureToken) cookieBusy.value = false;
  }
  if (st && st.loggedIn) {
    await reloadConfigQuiet();
    syncPlatformFields();
    resetHint();
    toast('已获取登录 Cookie（' + (st.cookieLen || 0) + ' 字符），可以开始监听', 'ok');
    return true;
  }
  toast((st && st.message) || '没有获取到 Cookie', 'err');
  liveHint.value = '自动获取没有成功，可以点「自动获取Cookie」改用手工粘贴。';
  return false;
}

async function manualCookie() {
  const r = await modal({
    title: '手动填写 Cookie',
    width: 520,
    text: '自动获取失败时可以手工粘贴：在浏览器登录对应直播平台后，打开开发者工具复制请求头里的 Cookie 填到下面。',
    fields: [{ key: 'cookie', label: 'Cookie', type: 'text', value: cookieDraft.value || '' }],
  });
  if (!r) return;
  const text = normalizeCookie(r.cookie);
  if (isLoginPlatform.value && text) {
    // 抖音走老的 /douyin/cookie/save，其余三家走通用的 /platform/cookie/save，落库逻辑同一条
    const douyin = platform.value === 'douyin';
    let saved = null;
    try {
      saved = douyin
        ? await api('POST', '/douyin/cookie/save', { cookie: text })
        : await api('POST', '/platform/cookie/save', { source: platform.value, cookie: text });
    } catch (err) {
      // 后端会校验格式（不是 name=value 形态直接 400 并说明怎么填）
      toast(err.message, 'err');
      return;
    }
    onCookieInput(text);
    await refreshLoginStatus();
    if (saved && saved.warning) {
      toast(saved.warning, 'warn');
      return;
    }
    toast('Cookie 已保存', 'ok');
    return;
  }
  onCookieInput(text);
  toast('Cookie 已保存', 'ok');
}

const { boolModel, filterChat, filterGift, filterLike, filterSocial, filterMember, filterFansclub, filterStats, filterOnline, filterEmoji, aiReply, FILTERS, allFiltersOn, toggleAllFilters, ROWS_DEFAULT, ROWS_MIN, ROWS_MAX, msgs, msgWrap, clampRows, maxRows, trimMsgs, onRowsChange, kindStats, cnt, MSG_DUPE_MS, isRepeatMsg, KIND_LABEL, kindName, chipTip, eventVisible, scrollFeedTop, queueScrollFeedTop, appendEvent, REPLY_ROW_KIND, REPLY_MEDIA_LABEL, replyLabel, replyTitle, attachReply, clearMsgs } = usePlatformMessages({ state, getPath, setPath, clockOf });
/* ───────── 「显示窗口 / 隐藏窗口」（直播窗口 = 绿幕挂件窗口）─────────
 * 2026-12 用户（截图圈住「停止直播」并写明「在开始直播后见，添加一个按钮 显示窗口/隐藏窗口」）：
 * 开播后绿幕窗口有时要临时收起来（被挡着、投屏用）；收起来的是同一个窗口，
 * 直播伴侣里选好的「窗口捕获」源不能掉，所以是 hide 不是 close，点回去就是原窗口。
 * 隐藏期间视频照常播（声音不断），只是画面上看不到——这一点在提示里说清楚。 */
async function toggleWall() {
  try {
    if (wallShown.value) {
      await hideWallWindow();
      toast(videoQueueOn.value
        ? '直播窗口已隐藏：直播伴侣里的「窗口捕获」会没有画面（声音照常），点「显示窗口」就回来'
        : '直播窗口已隐藏（窗口没关，点「显示窗口」就回来）', videoQueueOn.value ? 'warn' : 'ok');
      return;
    }
    const opened = await openWallWindow({ focus: false });
    toast(opened ? '直播窗口已显示' : '浏览器拦了新窗口：允许弹窗后再点一次', opened ? 'ok' : 'warn');
  } catch (err) {
    toast('直播窗口操作失败：' + (err && err.message ? err.message : err), 'err');
  }
}

/* ───────────── WebSocket 事件 ───────────── */
let unsub = null;

function handleWs(msg) {
  if (!msg || !msg.type) return;
  if (msg.type === 'hello') {
    const srcStatus = getPath(msg, 'status.source');
    if (srcStatus && (srcStatus.running || srcStatus.error || srcStatus.name)) renderSourceStatus(srcStatus);
    return;
  }
  if (msg.type === 'event') {
    appendEvent(msg.event);
    return;
  }
  if (msg.type === 'reply') {
    attachReply(msg);
    return;
  }
  if (msg.type === 'source') {
    renderSourceStatus(msg.status || {});
    return;
  }
  if (msg.type === 'cookie') {
    // 后端浏览器登录成功后推这条（各平台共用），回填 Cookie 输入框并刷新登录状态
    Promise.resolve(flushSave())
      .then(reloadConfigQuiet)
      .then(() => {
        if (LOGIN_PLATFORMS.indexOf(platform.value) >= 0) {
          syncPlatformFields();
          refreshLoginStatus();
        }
        // 清除时 clearCookie() 自己会提示，这里只报「已获取」
        if (!msg.cleared) toast('已自动获取并填入登录 Cookie（' + (msg.length || 0) + ' 字符）', 'ok');
      })
      .catch(() => {
        /* 静默：Cookie 会在下次刷新配置时回填 */
      });
  }
}

/* 开发模式：?dev=1 或 localStorage 里开了开关时给 body 加 .dev（其它页签的调试元素仍用它）。
 * 「演示数据」「外部推送」两个源现在是正式入口，不再受这个开关隐藏。 */
function initDevMode() {
  let on = /(?:^|[?&])dev=1(?:&|$)/.test(location.search);
  try {
    on = on || localStorage.getItem('livestreamDev') === '1' || localStorage.getItem('livestream-dev') === '1';
  } catch (err) {
    /* localStorage 不可用时忽略 */
  }
  if (on) document.body.classList.add('dev');
}

let pollTimer = null;

/* 5 秒一次的全量状态轮询只在「这一页真的在屏幕上」时跑：
 * 本页在 KeepAlive 里（App.vue），主播停在中控台几小时，它以前也一直在拉 /api/status。 */
function startPoll() {
  if (pollTimer) return;
  /* 10 秒一拍：采集源的 running / connected / error 后端变化时会发 WS（source 事件），
   * 这里只是「万一 WS 断了」的兜底。以前 5 秒一次，加上别处的轮询，网络面板一屏全是请求。 */
  pollTimer = setInterval(pullSourceStatus, 10000);
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function pullSourceStatus() {
  // App.vue 只轮询轻量状态，采集源的 running/connected/error 由本页自己拉，
  // 否则网页源持续失败（running=true / connected=false）时界面会一直停在「已连接」。
  // 只拉 /api/sources：以前这里打的是整份 /api/status（播报队列 + 画布 / 音画同步状态 +
  // 规则表 + TTS 缓存统计全算一遍），而本页只读 source 这一段，10 秒一拍纯属白算。
  const apply = (srcStatus) => {
    if (!srcStatus) return;
    renderSourceStatus(srcStatus);
    // 中控台读 state.status.source（它只在自己激活时整份刷新）：这里顺手同步一份，
    // 别让「直播平台」页轮询时中控台看到的是上一次的旧源状态。
    if (state.status) state.status.source = srcStatus;
  };
  api('GET', '/sources')
    .then((res) => apply(res && res.status))
    .catch(() => {});
  // 登录状态每 5 秒对一次：cookie 到期后徽章要从「已连接」自己变成「已过期」
  refreshLoginStatus();
}

/* AI 调用失败提示：后端 /ai/status 的 last_error 直接显示在这里，别让人对着空列猜 */
const aiStatus = ref({});
const aiError = computed(() => {
  const e = aiStatus.value && aiStatus.value.last_error;
  if (!e || !e.message) return null;
  const ts = Number(e.ts || 0);
  return !ts || Date.now() / 1000 - ts < 600 ? e : null;
});
async function loadAiStatus() {
  try {
    aiStatus.value = (await api('GET', '/ai/status')) || {};
  } catch (err) {
    aiStatus.value = {};
  }
}
/* AI 调用失败点这里直奔总闸：「回复设置」早就从系统设置搬进「开播准备」了，
 * 以前还写 'settings:reply' 会落到一个已经不存在的子页签，点了像没反应。 */
function openReplySettings() {
  window.dispatchEvent(new CustomEvent(GOTO_EVENT, { detail: 'live:reply' }));
}
watch(aiReply, (on) => {
  if (on) loadAiStatus();
});

/* 合并「抖音 / 抖音（网页）」两个 tab 的一次性迁移：
 * 老配置 current=douyin_web（也就是原来的线路1）折成 douyin，并把线路1写进 listen_mode；
 * 老配置 current=douyin 但没存过 listen_mode 的，补成 wss（那条 tab 以前就是线路2）。 */
function migrateDouyinTabs() {
  const current = String(getPath(state.cfg, 'sources.current') || '');
  const mode = String(getPath(state.cfg, 'sources.douyin.listen_mode') || '').trim();
  if (current === 'douyin_web') {
    setPath(state.cfg, 'sources.current', 'douyin');
    if (!mode) setPath(state.cfg, 'sources.douyin.listen_mode', 'hook');
  } else if (current === 'douyin' && !mode) {
    setPath(state.cfg, 'sources.douyin.listen_mode', 'wss');
  }
}

/* 配置是异步拉回来的：onMounted 时多半还是默认值，拉回后整份替换才会带上老配置的
 * current=douyin_web。所以迁移挂在 state.cfg 的「整份替换」上（浅监听），拉回来再跑一次。
 * 必须推迟一个宏任务：loadConfig 的 applying 计数要到那时才归零，立刻改配置会被自动保存吞掉。 */
watch(
  () => state.cfg,
  () => {
    setTimeout(() => {
      migrateDouyinTabs();
      if (!PLATFORM_LABELS[platform.value]) platform.value = 'douyin';
    }, 0);
  }
);

onMounted(() => {
  initDevMode();
  platform.value = canonPlatform(getPath(state.cfg, 'sources.current') || 'douyin');
  syncPlatformFields();
  resetHint();
  if (getPath(state.status, 'source')) renderSourceStatus(state.status.source);
  unsub = onEvent(handleWs);
  pullSourceStatus();
  refreshLoginStatus();
  startPoll();
  loadAiStatus();
  document.addEventListener('click', onDocClick);
});

onActivated(() => {
  startPoll();
  closeTip();
  migrateDouyinTabs();
  if (!PLATFORM_LABELS[platform.value]) platform.value = 'douyin';
  syncPlatformFields();
  pullSourceStatus();
  refreshLoginStatus();
  loadAiStatus();
});

onDeactivated(() => {
  stopPoll();   // 切到别的页签就别再拉了（本页在 KeepAlive 里，不会 unmount）
});

onUnmounted(() => {
  captureToken += 1; // 组件销毁后放弃 Cookie 轮询
  stopPoll();
  if (unsub) unsub();
  unsub = null;
  document.removeEventListener('click', onDocClick);
});

/* 外部（配置重载 / WS）更新后保持状态行同步 */
watch(
  () => getPath(state.status, 'source'),
  (srcStatus) => {
    if (srcStatus && Object.keys(srcStatus).length) renderSourceStatus(srcStatus);
  },
  { deep: true }
);
</script>

<style scoped src="./PlatformView.css"></style>
