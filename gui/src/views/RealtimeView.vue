<template>
  <!-- 实时话术（合并原「实时话术」与「音频话术」两页）：页内按「在干什么」拆成三个 tab。
       - 轮播池：逐句编辑 + 轮播控制 + 短句生成（AI 现场改写 / 现写）
       - 音频话术：话术文件列表 / 文本编辑 / 播放控制 / 合成 / 整篇生成
       - 音频素材：data/直播话术 下所有音频（含各话术文件的子目录），试听 / 上传 / 排队一屏搞定
       （「数字人预合成」tab 2026-12 已按用户要求去掉：录好的视频统一在「系统设置 › 缓存管理」里管）
       前两个 tab 决定「取材来源」（tab = 轮播池 ⇔ poolSelected），切 tab 就是换来源；
       音频素材只是「看/管」，不动取材来源，也不碰编辑区。 -->
  <div class="page active">
    <div class="row" style="flex: none">
      <div class="seg">
        <button :class="{ active: tab === 'pool' }" @click="switchTab('pool')">轮播池</button>
            <button :class="{ active: tab === 'assets' }" @click="openAssets()">音频素材</button>
      </div>
      <span class="grow"></span>
      <!-- 本场商品状态（只读）：主播在这一页也要知道「AI 现在会不会说价格」，点一下去开播准备改 -->
      <span class="badge commerce-badge clickable" :class="commerceBadge.tone" :title="commerceBadge.title" role="button" tabindex="0" @click="openLiveSetup" @keydown.enter="openLiveSetup">{{ commerceBadge.text }}</span>
      <span class="hint">{{ tabHint }}</span>
      <span class="badge" :class="playRunning ? 'ok live' : 'mute'">{{ playText }}</span>
    </div>

    <!-- ══ Tab 1：轮播池 ══ -->
    <div v-if="tab === 'pool'" class="cols pool-cols" style="flex:1;min-height:0;align-items:stretch" :style="{ '--side-w': sideW + 'px' }">
      <div class="col grow" style="min-height:0">
        <div class="panel" style="flex:1;display:flex;flex-direction:column;min-height:0">
          <span class="panel-title">
            实时话术轮播池
            <span class="actions">
              <span class="hint" :title="poolSynthTitle">{{ poolCount }} 条 · 已合成 {{ audioReadyCount }}{{ poolVarHint }} · 每句最多 {{ MAX_ROW_CHARS }} 字</span>
            </span>
          </span>
          <!-- 工具栏：既有的「整理 / 插入 / 新增」，右端收口到「清空 / 保存」。
               「保存」从标题栏挪下来，和它管的这批按钮排在一起，标题栏只留计数。 -->
          <div class="row pool-toolbar" style="margin-bottom:8px">
            <!-- 2026-11-29 用户：这一排不要纯图标，恢复成带文字的按钮 -->
            <button class="btn small" title="整理话术：拆分超长句、提取【场景】标题、去掉 AI 的开头说明行" aria-label="整理话术" @click="fragmentScript"><span class="btn-ico" v-html="ICON.fragment"></span>整理</button>
            <button class="btn small" title="变量：在光标处插入 {用户名} 这类占位，播报时替换成实际内容" aria-label="变量" @click="insertVar"><span class="btn-ico" v-html="ICON.vars"></span>变量</button>
            <button class="btn small" title="新增一行（在输入框里直接回车也行）" aria-label="新增一行" @click="addRow"><span class="btn-ico" v-html="ICON.plus"></span>新增</button>
            <button class="btn small" :disabled="poolBusy || !poolCount" :title="poolSynthTitle" :aria-label="poolBusy ? '合成中' : '合成音频'" @click="synthPool"><span class="btn-ico" v-html="ICON.audio"></span>合成音频</button>
            <button class="btn small" :disabled="dhBusy || !poolCount" title="合成数字人视频：把池里的固定话术逐句录成数字人视频（带 {变量} 的句子跳过，直播时现算）" :aria-label="dhBusy ? '提交中' : '合成数字人视频'" @click="synthDhVideos"><span class="btn-ico" v-html="ICON.video"></span>合成视频</button>
            <!-- 2026-11-29 用户：加一个「列表 / 文本」下拉——列表是现在的表格，文本就是一个多行输入框 -->
            <select
              class="pool-view-select"
              :value="viewMode"
              title="编辑方式：列表 = 一行一句话术（现在这种表格）；文本 = 一个多行输入框，一行一句"
              @change="setViewMode($event.target.value)"
            >
              <option value="list">列表</option>
              <option value="text">文本</option>
            </select>
            <span class="grow"></span>
            <span class="hint" :title="poolAudioMsg || '回车新增下一行'">{{ poolAudioMsg || '回车新增下一行' }}</span>
            <button class="btn small icon-only danger" :disabled="!poolCount" title="清空轮播池里的全部话术（会先确认一次）" aria-label="清空" @click="clearPool" v-html="ICON.trash"></button>
            <button class="btn small primary icon-only" title="保存：把编辑结果写进配置（平时会自动保存，这里是强制保存）" aria-label="保存" @click="saveCurrent" v-html="ICON.save"></button>
          </div>
          <!-- 可编辑话术表格：话术内容 + 操作 两列；写入配置时仍是「场景<TAB>话术」的纯文本（场景作为隐藏元数据保留） -->
          <!-- 文本视图：整份话术就是一个多行输入框（一行一句），和列表共用同一份数据 -->
          <textarea
            v-if="viewMode === 'text'"
            v-model="poolTextView"
            class="pool-textarea"
            spellcheck="false"
            placeholder="一行一句话术，回车换行；和「列表」是同一份内容，切回去就是表格"
          ></textarea>
          <div v-else class="table-wrap pool-table">
            <table class="grid pool-grid">
              <thead>
                <tr>
                  <th class="center" style="width: 44px" title="这一行有没有音频：有音频 = 播报时直接放，不再现场合成；点图标试听，没有就点一下交给 TTS 合成。含 {变量} 的行合成不了（播报时才替换成实际内容），图标是花括号">音频</th>
                  <th class="center" style="width: 44px" title="给这一行生成数字人视频：音频驱动（LiveTalking）先把文字合成音频，再让音频驱动数字人录制；文本驱动（Duix / LatentSync 等）直接按文本渲染。含 {变量} 的行不生成">视频</th>
                  <!-- 2026-11-29 用户：这一列现在既能放话术也能放音频文件名，改叫「直播内容」 -->
                  <th>直播内容</th>
                  <th class="center" style="width: 102px">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, i) in rows" :key="row.id">
                  <td class="center">
                    <button
                      class="icon-btn row-ico audio-ico"
                      :class="{ ready: rowHasAudio(row), playing: rowIsPlaying(row), variable: !rowHasAudio(row) && rowHasVariable(row) }"
                      :disabled="!String(row.text || '').trim()"
                      :title="audioTitle(row)"
                      @click="onRowAudio(row)"
                      v-html="rowIsPlaying(row) ? ICON.stop : (rowIsAudio(row) ? ICON.audio : (rowHasAudio(row) ? ICON.play : (rowHasVariable(row) ? ICON.vars : ICON.text)))"
                    ></button>
                  </td>
                  <td class="center">
                    <button
                      class="icon-btn row-ico video-ico"
                      :class="{ busy: !!rowVideoBusy[row.id], variable: rowHasVariable(row) }"
                      :disabled="!String(row.text || '').trim() || rowHasVariable(row) || !!rowVideoBusy[row.id]"
                      :title="videoTitle(row)"
                      @click="onRowVideo(row)"
                      v-html="ICON.video"
                    ></button>
                  </td>
                  <td>
                    <input
                      :ref="(el) => setRowEl(row.id, el)"
                      :value="rowIsAudio(row) ? rowAudioLabel(row) : row.text"
                      class="row-input"
                      :class="{ 'audio-text': rowIsAudio(row) }"
                      :readonly="rowIsAudio(row)"
                      :maxlength="rowIsAudio(row) ? null : MAX_ROW_CHARS"
                      :title="rowIsAudio(row) ? '音频素材：' + rowAudioPath(row) : (row.scene ? '场景：' + row.scene : '')"
                      :placeholder="rowIsAudio(row) ? '' : '输入一句话术，回车新增下一行'"
                      @input="onRowInput(row, $event)"
                      @focus="onRowFocus(row, $event)"
                      @click="rememberCaret(row, $event)"
                      @keyup="rememberCaret(row, $event)"
                      @select="rememberCaret(row, $event)"
                      @keydown.enter="!rowIsAudio(row) && onRowEnter(i, $event)"
                      @paste="onRowPaste(row, $event)"
                    />
                  </td>
                  <td class="center row-ops">
                    <button class="icon-btn row-ico" :disabled="i === 0" title="上移这一条" @click="moveRow(i, -1)" v-html="ICON.up"></button>
                    <button class="icon-btn row-ico" :disabled="i === rows.length - 1" title="下移这一条" @click="moveRow(i, 1)" v-html="ICON.down"></button>
                    <button class="icon-btn row-ico del" title="删除这一条" @click="removeRow(i)" v-html="ICON.trash"></button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- 左右分栏的「肚脐」拉手（2026-12 用户：右侧「话术生成 / 改写」左边要加个能拖的把手）：
           拖动改右列宽度，双击恢复默认 400px，聚焦后 ←/→ 也能调；宽度记在 localStorage -->
      <div
        class="side-splitter"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整右侧面板宽度"
        :aria-valuenow="sideW"
        :aria-valuemin="SIDE_W_MIN"
        :aria-valuemax="SIDE_W_MAX"
        title="拖动调整右侧面板宽度（双击恢复默认 400px）"
        tabindex="0"
        @pointerdown="startSideDrag"
        @dblclick="resetSideW"
        @keydown.left.prevent="nudgeSideW(16)"
        @keydown.right.prevent="nudgeSideW(-16)"
      ><span class="side-splitter-grip"></span></div>

      <div class="col stack col-side pool-side">
        <!-- 轮播控制：轮播池的间隔 / 缓冲 / 播放模式 -->
        <div class="panel">
          <span class="panel-title">
            轮播控制
            <span class="actions"><span class="badge" :class="playRunning ? 'ok live' : 'mute'">{{ playText }}</span></span>
          </span>
          <div class="form-grid dense">
            <div class="field">
              <span class="lbl">随机间隔（秒）</span>
              <input type="number" step="1" :value="state.cfg.realtime_script.min_interval" @input="setNum('realtime_script.min_interval', $event)" />
            </div>
            <div class="field">
              <span class="lbl">至（秒）</span>
              <input type="number" step="1" :value="state.cfg.realtime_script.max_interval" @input="setNum('realtime_script.max_interval', $event)" />
            </div>
            <div class="field">
              <span class="lbl">缓冲条数</span>
              <input type="number" step="1" :value="state.cfg.realtime_script.buffer_size" @input="setInt('realtime_script.buffer_size', $event)" />
            </div>
            <div class="field">
              <span class="lbl">播放模式</span>
              <select v-model="playMode" title="改写只对纯文本行生效：这一行已经有音频 / 视频时直接播素材，不会被改写">
                <option v-for="o in playModes" :key="o.value" :value="o.value" :disabled="o.value !== 0 && !rewriteAvailable">{{ o.label }}</option>
              </select>
              <span v-if="!rewriteAvailable" class="hint" style="margin-top:4px">
                当前轮播池没有纯文本行（都带音频 / 视频）：改写不会生效，直接播素材。
              </span>
            </div>
          </div>
          <!-- 泛化提示词只有「原话术改写」用得上：普通播放 / 新话术改写时藏起来，别占着一屏高度 -->
          <div v-if="playMode === 1" class="gen-col" style="margin-top:10px">
            <span class="lbl">泛化提示词 · 原话术改写用</span>
            <textarea
              v-model="variation"
              class="gen-variation"
              rows="3"
              placeholder="把原话术换成不同说法，避免重复；用 {content} 代表原话术"
            ></textarea>
            <span class="hint" style="margin-top:4px">{content} 会替换成轮播池里的当前这句原话术。</span>
          </div>
          <div class="btnrow" style="margin-top:12px">
            <!-- 2026-11-29 用户：这颗「启动」只是标记「开播时自动启动轮播」，打开它本身不播报 -->
            <label
              class="switch"
              title="只做标记：开播（语音播报）时自动启动轮播；打开这个开关本身不会开始语音播报，也不会立刻轮播"
            >
              <input :checked="poolAutoStart" type="checkbox" @change="onPoolSwitch($event.target.checked)" /><span class="track"></span>启动
            </label>
            <label class="switch" title="开：播到最后一条又从第一条接着播；关：轮播池全部念完就自动停">
              <input v-model="loopPlay" type="checkbox" /><span class="track"></span>循环播放
            </label>
            <label class="switch" title="AI 模式缓冲池空了时先念原话术顶上，不会断播；跟左边的循环开关是两件事">
              <input v-model="state.cfg.realtime_script.original_loop_enabled" type="checkbox" /><span class="track"></span>缓冲空了念原话术
            </label>
          </div>
          <!-- 2026-12-03 用户圈图：缓冲条数 / 循环播放 的灰字说明去掉，只留开关和播放状态 -->
          <div class="row" style="margin-top:8px"><span class="hint">{{ playDetail }}</span></div>
        </div>

        <!-- 语音生成：结果直接追加进轮播池（不折叠，一直露出来） -->
        <div class="panel gen-panel">
          <span class="panel-title">话术生成 / 改写</span>
          <div class="gen-body">
          <div class="gen-grid compact">
            <div class="gen-col">
              <span class="lbl">生成提示词 · 实时话术短句</span>
              <textarea
                v-model="genPrompt"
                class="gen-prompt"
                rows="3"
                placeholder="描述想要的话术风格，例如：热情促单、口语化、每句不超过20字"
              ></textarea>
            </div>
          </div>
          <div class="btnrow" style="margin-top:10px">
            <button class="btn primary icon-only" :disabled="genBusy" :title="genBusy ? '正在生成话术…' : '生成话术：按提示词让模型写一段，切句后追加到轮播池'" :aria-label="genBusy ? '处理中' : '生成话术'" @click="genScript" v-html="ICON.wand"></button>
            <span class="grow"></span>
            <span v-if="genMsg" class="hint" :style="genErr ? 'color: var(--err)' : ''">{{ genMsg }}</span>
          </div>
          <div class="hint" style="margin-top:8px">
            生成结果会按每行最多 {{ MAX_ROW_CHARS }} 字切句、识别【场景】标题，追加到轮播池末尾。
          </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ══ Tab 3：音频素材（data/直播话术 下所有音频，含各话术文件的子目录） ══
         原来它挂在「音频话术」里，还要在「当前话术 / 未归档」两个子目录之间来回切；
         现在就是一个整库视图：目录体现在每一行的文件名下面，搜索框顶替了那两个子 tab。 -->
    <div v-else-if="tab === 'assets'" class="cols" style="flex:1;min-height:0;align-items:stretch">
      <!-- 2026-11-29 用户：话术生成 / 改写挪到界面左侧（素材列表在右） -->
      <div class="col stack gen-col-side" style="min-height:0">
        <div class="panel gen-panel" style="overflow:auto">
          <span class="panel-title">
            音频生成
            <!-- 2026-11-29 用户：「生成话术」挪到标题栏、用图标；「改写结果」删掉 -->
            <span class="actions">
              <button
                class="btn small primary icon-only"
                :disabled="genBusy || !String(genPrompt || '').trim()"
                title="生成话术：按提示词让模型写一段，填到下面的「话术内容」"
                aria-label="生成话术"
                @click="generateScriptText"
                v-html="ICON.wand"
              ></button>
              <!-- 2026-11-29 用户：不要进度提示文本——生成中只在标题右侧转一个小圈 -->
              <span v-if="genBusy" class="gen-spin" title="正在生成音频…"></span>
              <span v-else-if="genErr" class="gen-err" :title="genMsg">!</span>
            </span>
          </span>
          <div class="gen-body">
          <div class="gen-grid compact">
            <div class="gen-col">
              <span class="lbl">生成提示词 · 直接生成音频</span>
              <textarea
                v-model="assetPrompt"
                class="gen-prompt"
                rows="3"
                placeholder="生成提示词，例如：围绕今晚活动写一段促单话术"
              ></textarea>
            </div>
          </div>
          <span class="lbl" style="margin-top:10px">话术内容</span>
          <textarea v-model="genOut" class="gen-output" rows="6" placeholder="生成的话术会出现在这里，也可以直接手改"></textarea>
          <!-- 2026-11-29 用户：底部要有一个音频文件名输入框（留空按时间取名） -->
          <div class="row gen-actions" style="margin-top:10px">
            <input
              v-model="genName"
              class="grow gen-name"
              placeholder="音频文件名（留空按时间取名）"
              title="生成的音频按这个名字存进「话术音频素材」；留空就按时间自动取名"
            />
            <button class="btn primary" :disabled="genBusy || !genOut.trim()" title="把「话术内容」直接合成音频存进右侧「话术音频素材」，不保存话术文本" @click="generateAudio">生成音频</button>
            <button class="btn" :disabled="!genOut.trim()" title="清空话术内容" @click="clearGenResult">清空</button>
          </div>
          </div>
        </div>
      </div>

      <div class="col grow stack assets-col" style="min-height:0">
        <AudioReplyLibrary
          ref="assetsLib"
          title="话术音频素材"
          fill
          searchable
          recursive
          :filter="assetFilter"
          :dirs="['直播话术']"
          selectable
          @insert-pool="insertAssetsToPool"
        />
      </div>
    </div>

  </div>
</template>

<script setup>
/* 实时话术页（合并版）：一套话术库 + 一套播放控制。
 *  - 话术库：第一行是「实时话术轮播池」（config.realtime_script.content，可编辑表格），
 *    下面是音频话术文件（library kind=script，文本编辑 / 批量合成 / 合成记录）。
 *  - 播放：两个来源都走 runtime 的 /script/* 接口；轮播池用 source=pool、间隔取
 *    realtime_script.min/max_interval，话术文件用 source=items|library、间隔取 script.*。
 *  - 生成：提示词跟着来源走（轮播池 → realtime_script.prompt，话术文件 → script.prompt），
 *    轮播池的结果直接切句追加，话术文件的结果落 genOut 并可「保存到话术库」。
 * 关键词/触发词规则统一在「播报回复 → 播报设置 › 关键词回复」里维护（BcKeywords.vue），本页不再重复。 */
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from '../lib/http.js';
import { flushSave, modal, onEvent, state, toast } from '../lib/store.js';
import { MAX_ROW_CHARS, POOL_AUDIO_PREFIX, POOL_AUDIO_SUFFIX, cleanScene, parsePoolText as parsePoolTextUtil, splitLine } from '../lib/realtime-rows.js';
import { clampInt, clampNum, goto, setPath } from '../lib/util.js';
import { commerceBadge, refreshCommerce } from '../lib/commerce.js';
import AudioReplyLibrary from '../components/AudioReplyLibrary.vue';

const DEFAULT_PLAY_MODES = { 0: '普通播放', 1: '原话术改写', 4: '新话术改写' };
const DEFAULT_TEMPLATE_VARS = ['用户名', '礼物名', '礼物数量', '当前时间', '下个整点', '在线人数', '聊天内容', '当前星期', '年月日'];
/* 表格里一条话术最多 30 字：生成 / 碎片化 / 粘贴都按这个上限切句 */

/* 行进操作的小图标（和 App.vue 的 svg() 同一套线条风格） */
const svgIcon = (d) =>
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' +
  d +
  '</svg>';
const ICON = {
  up: svgIcon('<path d="M12 19V5"/><path d="M6 11l6-6 6 6"/>'),
  down: svgIcon('<path d="M12 5v14"/><path d="M6 13l6 6 6-6"/>'),
  trash: svgIcon('<path d="M4 7h16"/><path d="M9.5 7V5.2h5V7"/><path d="M6.5 7l.9 12.1A1.9 1.9 0 0 0 9.3 21h5.4a1.9 1.9 0 0 0 1.9-1.9L17.5 7"/><path d="M10.2 11v6M13.8 11v6"/>'),
  /* 每行音频状态：text = 只有文字（还没有音频），play = 已有音频（点一下试听） */
  text: svgIcon('<path d="M4 5h16"/><path d="M12 5v14"/><path d="M8.5 19h7"/>'),
  play: svgIcon('<path d="M8.5 5.6v12.8L19 12 8.5 5.6Z"/>'),
  /* 正在试听：方形的停止图标，再点一下就是停 */
  stop: svgIcon('<rect x="7.6" y="7.6" width="8.8" height="8.8" rx="1.4" fill="currentColor" stroke="currentColor" stroke-width="1.2"/>'),
  /* 生成数字人视频：小摄影机/胶片 */
  video: svgIcon('<rect x="3.5" y="6" width="11.5" height="12" rx="2"/><path d="M15 10l5-2.5v9L15 14"/>'),
  /* 含 {变量} 的行：一对花括号，表示「这句话播报时才填内容，合成不了」 */
  vars: svgIcon('<path d="M10.2 4.6c-1.7 0-2.4 1-2.4 2.5v2.1c0 1.4-.7 2.3-1.9 2.8 1.2.5 1.9 1.4 1.9 2.8v2.1c0 1.5.7 2.5 2.4 2.5"/><path d="M13.8 4.6c1.7 0 2.4 1 2.4 2.5v2.1c0 1.4.7 2.3 1.9 2.8-1.2.5-1.9 1.4-1.9 2.8v2.1c0 1.5-.7 2.5-2.4 2.5"/>'),
  /* 工具栏图标（2026-11-29 用户：整理 / 音画同步 / 新增 / 合成音频 都改成图标） */
  fragment: svgIcon('<circle cx="6.2" cy="6.2" r="2.4"/><circle cx="6.2" cy="17.8" r="2.4"/><path d="M8.4 7.8 19.8 18M8.4 16.2 19.8 6"/>'),
  sync: svgIcon('<rect x="3.2" y="5.5" width="17.6" height="13" rx="2"/><path d="M3.2 9.4h17.6M8 5.5v3.9M16 5.5v3.9"/><path d="M9.6 12.4h4.9l-1.6-1.6M14.4 17h-4.9l1.6 1.6"/>'),
  plus: svgIcon('<path d="M12 5v14M5 12h14"/>'),
  audio: svgIcon('<path d="M3.5 12h2.1l2.2-6 3 12 2.5-9 1.8 5h5.4"/>'),
  /* 2026-11-29 用户：「保存 / 开始轮播 / 生成话术」也改成图标 */
  save: svgIcon('<path d="M5 4.5h11l3 3v12H5z"/><path d="M8.6 4.5v4.8h6.8V4.5"/><rect x="8.6" y="12.6" width="6.8" height="6.9" rx="1"/>'),
  broadcast: svgIcon('<circle cx="12" cy="12" r="2.6"/><path d="M7.8 7.8a6 6 0 0 0 0 8.4M16.2 7.8a6 6 0 0 1 0 8.4"/><path d="M5.2 5.2a9.6 9.6 0 0 0 0 13.6M18.8 5.2a9.6 9.6 0 0 1 0 13.6"/>'),
  wand: svgIcon('<path d="M4.5 19.5 14 10"/><path d="M15.6 3.6l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z"/><path d="M19.2 11.4l.6 1.4 1.4.6-1.4.6-.6 1.4-.6-1.4-1.4-.6 1.4-.6z"/>'),
};

/* 话术里的 {变量}（{用户名} / {当前时间} / 音画同步变量）不能预合成：
 * 播报前 render_template() 才把它们换成真实内容（{当前时间} → 20:30），每句都不一样，
 * 合成到 tts_cache 里永远命中不了，白烧 TTS 次数。
 * 优先信后台回的 item.variable，老后台没这个字段就用这条正则兜底。 */
const VAR_TOKEN = /\{[^{}\r\n]{1,40}\}/;
/* 轮播池里的音频素材行：@audio:子目录/文件名.wav（播的时候直接放文件，不再走 TTS） */
function rowIsAudio(row) {
  const text = String((row && row.text) || '').trim();
  return text.startsWith(POOL_AUDIO_PREFIX) || POOL_AUDIO_SUFFIX.test(text);
}
function rowAudioPath(row) {
  const text = String((row && row.text) || '').trim();
  return text.startsWith(POOL_AUDIO_PREFIX)
    ? text.slice(POOL_AUDIO_PREFIX.length).trim() : text;
}
function rowAudioLabel(row) {
  const path = rowAudioPath(row);
  return path.split(/[\\/]/).pop() || path;
}

/* ── 话术库：轮播池（isPool=true）或某份音频话术文件 ── */
/* 2026-11-29 用户：轮播池两种编辑视图——列表（表格）/ 文本（多行输入框）。
 * 两者是同一份数据：切到文本把 rows 拼成文字，文本改动再按行拆回 rows。 */
const VIEW_KEY = 'livestream.poolView';
const viewMode = ref('list');
try { if (localStorage.getItem(VIEW_KEY) === 'text') viewMode.value = 'text'; } catch (err) { /* 隐私模式 */ }
const poolTextView = ref('');
let viewSyncing = false;

function rowsToPlainText() {
  return rows.value.map((row) => String(row.text || '')).join('\n');
}

function applyTextToRows() {
  const lines = String(poolTextView.value || '').split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  rows.value = lines.map((text) => ({ id: ++rowSeq, text, scene: '', audio: '' }));
  syncContent();
}

function setViewMode(mode) {
  const next = mode === 'text' ? 'text' : 'list';
  if (next === viewMode.value) return;
  viewSyncing = true;
  try {
    if (next === 'text') poolTextView.value = rowsToPlainText();
    else applyTextToRows();
  } finally {
    viewSyncing = false;
  }
  viewMode.value = next;
  try { localStorage.setItem(VIEW_KEY, next); } catch (err) { /* 隐私模式 */ }
}

watch(poolTextView, () => {
  if (viewSyncing || viewMode.value !== 'text') return;
  viewSyncing = true;
  try { applyTextToRows(); } finally { viewSyncing = false; }
});

const poolSelected = ref(true);
const files = ref([]);              // GET /library/script 的 files
const records = ref({});            // 文件名 → GET /script/records 的合成记录（服务/音色/条数/时间）
const current = ref('');            // 当前选中的话术文件（不含扩展名）
const content = ref('');            // 编辑区内容（保存前不写库）
const fileInfo = ref('就绪');
const isPool = computed(() => poolSelected.value);

/* ── 页内 tab：轮播池 / 音频话术 / 音频素材 ──
 * 前两个 tab 就是「取材来源」：轮播池 ⇔ poolSelected=true，音频话术 ⇔ 选具体文件。
 * 选文件、删文件、库为空、追加到轮播池都会改 poolSelected，watch 让 tab 跟着走，
 * 不用在每个函数里都记得再切一次 tab。
 * 第三个「音频素材」只是看素材（data/直播话术 下全部音频），不参与取材来源，
 * 所以它不碰 poolSelected，watch 也不会把它拽回前两个 tab。 */
const TABS = ['pool', 'assets'];

const tab = ref('pool');

function switchTab(name) {
  if (TABS.indexOf(name) < 0) return;
  tab.value = name;
  if (name === 'assets') return;  // 只看素材：不改取材来源、不动编辑区
  if (name === 'pool') {
    poolSelected.value = true;
    loadAssets(true);
    poolAudioKey = '';          // 回到轮播池就重查一遍音频状态（别用上次的旧结论）
    void refreshRowAudio(true);
    return;
  }
  poolSelected.value = false;
  /* 页面挂载时停在轮播池，不会去读话术文件，所以第一次切进来编辑区是空的：
   * 这里补读一次。已经有内容就不动，免得把「还没保存」的改动冲掉。 */
  if (current.value && !String(content.value || '').trim()) loadContent();
}

watch(poolSelected, (v) => {
  if (tab.value === 'assets') return;  // 素材 tab 不该被「取材来源」变化拽走
  const want = v ? 'pool' : 'files';
  if (tab.value !== want) tab.value = want;
});

/* ── 轮播池表格 ──
 * 配置里存的仍是「换行分隔的纯文本」（后端 ScriptLoop 按行取话术），表格只是它的编辑视图：
 * rows ↔ content 双向同步，生成 / 整理等改动都会重新拆成行。 */
let rowSeq = 0;
const rows = ref([]);
const rowEls = new Map();    // row.id -> input 元素
const rowCarets = new Map(); // row.id -> { start, end }
const activeRowId = ref(0);

const generating = ref(false);  // 生成话术进行中

/* ── 配置绑定助手：留空不覆盖，与旧前端 collectBindings 一致 ── */
function setNum(path, ev) {
  const raw = ev && ev.target ? ev.target.value : ev;
  if (raw === '' || raw === null || raw === undefined) return;
  setPath(state.cfg, path, clampNum(raw, 0));
}
function setInt(path, ev) {
  const raw = ev && ev.target ? ev.target.value : ev;
  if (raw === '' || raw === null || raw === undefined) return;
  setPath(state.cfg, path, clampInt(raw, 0));
}

/* 提示词直接双向绑定配置；轮播池内容由下面的 rows 表格维护 */
const variation = computed({
  get: () => state.cfg.realtime_script.variation_prompt || '',
  set: (v) => { state.cfg.realtime_script.variation_prompt = v; },
});
/* 生成提示词跟着来源走：轮播池 ← realtime_script.prompt，话术文件 ← script.prompt。
 * 两者语义不同（逐句短句 vs 整篇口播），别合并成一个字段。 */
const genPrompt = computed({
  get: () => (isPool.value ? state.cfg.realtime_script.prompt : state.cfg.script.prompt) || '',
  set: (v) => {
    if (isPool.value) state.cfg.realtime_script.prompt = v;
    else state.cfg.script.prompt = v;
  },
});
/* 「音频素材 › 音频生成」用的提示词固定写 script.prompt（这份只管整篇音频生成，跟轮播池无关） */
const assetPrompt = computed({
  get: () => String((state.cfg.script && state.cfg.script.prompt) || ''),
  set: (v) => { if (state.cfg.script) state.cfg.script.prompt = String(v || ''); },
});
const poolCount = computed(() => rows.value.filter((r) => !!String(r.text || '').trim()).length);

/* ── 每行音频（TTS 缓存）──
 * 轮播池存的是换行纯文本，播报时 Broadcaster 会拿这一句去 tts.synthesize_wav()：
 * 缓存里已经有同一句（同一服务/音色/语速）的 wav，就**直接放音频**，不再请求 TTS。
 * 所以「这行有没有音频」就等于「播报时会不会当场合成」——
 * 左边那个小图标：文本图标 = 还没音频（点一下交给 TTS 合成），播放图标 = 有音频（点一下试听）。
 * 状态由后端 /script/pool/audio 用「播报真正会用的音色」算缓存 key 给出。 */
const rowAudioMap = ref({});   // 句子 → { text, audio, file, size }
const rowVideoBusy = ref({});  // row.id → 正在生成数字人视频
const poolBusy = ref(false);   // 批量合成进行中
const dhBusy = ref(false);     // 「合成数字人视频」提交中（真正的录制在后台跑）
const poolAudioMsg = ref('');  // 工具条右侧那行提示（平时显示「回车新增下一行」）
let poolAudioSeq = 0;
let poolAudioTimer = 0;
let poolAudioKey = '';
let poolAudioStale = false;

/* 单条试听的「播放中」状态：记 row.id（rows 一旦重载 id 就变了，状态自然作废）。
 * rowPlaySeq 是这一轮试听的令牌：停止 / 换行时自增，在飞的 /audio/play 回来就不许再改状态。 */
const rowPlayId = ref(0);
let rowPlaySeq = 0;

/* 这一行此刻是不是正在试听（图标要换成停止） */
function rowIsPlaying(row) {
  return !!rowPlayId.value && rowPlayId.value === (row && row.id);
}

function clearRowPlay() {
  rowPlaySeq += 1;
  rowPlayId.value = 0;
}

/* 停试听：/media/preview/stop 只停当前试听，播报队列 / 轮播都不动。
 * silent=true 用在「换一行接着试听」「离开页面」这种附带停止上，不弹提示。 */
async function stopRowAudio(silent) {
  clearRowPlay();
  try {
    await api('POST', '/media/preview/stop');
    if (!silent) toast('已停止试听', 'warn');
  } catch (err) {
    toast('停止试听失败：' + err.message, 'err');
  }
}

/* 顶栏右侧那行小字：跟着 tab 走 */
/* 素材总数：各话术目录里的 + 根目录散着的，和「脚本」页统计口径一致 */
const assetTotal = computed(() => {
  const counts = assets.value.counts || {};
  return Object.keys(counts).reduce((n, k) => n + (counts[k] || 0), 0) + (assets.value.loose || 0);
});

const tabHint = computed(() => {
  if (tab.value === 'files') return files.value.length + ' 个话术文件';
  if (tab.value === 'assets') return assetTotal.value + ' 个音频素材';
  return '轮播池 ' + poolCount.value + ' 条';
});

/* 播放模式：meta.playModes 是字符串键的映射，转成数字 value 的选项 */
const playModes = computed(() => {
  const src = state.meta && state.meta.playModes ? state.meta.playModes : DEFAULT_PLAY_MODES;
  return Object.keys(src).map((k) => ({ value: Number(k), label: src[k] }));
});
const playMode = computed({
  get: () => Number(state.cfg.realtime_script.play_mode || 0),
  set: (v) => { state.cfg.realtime_script.play_mode = clampInt(v, 0); },
});
/* 2026-11-29 用户：改写只对纯文本行有效——全带音频/视频时把「原话术改写 / 新话术改写」置灰 */
const rewriteAvailable = computed(() =>
  rows.value.some((r) => String(r.text || '').trim() && !rowHasAudio(r)),
);
/* 循环播放：老配置里没有这个键，缺省按「循环继续」算（跟以前行为一致） */
const loopPlay = computed({
  get: () => state.cfg.realtime_script.loop_play !== false,
  set: (v) => { state.cfg.realtime_script.loop_play = !!v; },
});

const templateVars = computed(() => (state.meta && state.meta.templateVars && state.meta.templateVars.length ? state.meta.templateVars : DEFAULT_TEMPLATE_VARS));
const videoVars = computed(() => {
  const rules = (state.cfg.video_sync && state.cfg.video_sync.rules) || [];
  return rules.map((r) => r.variable).filter((v) => !!v && String(v).trim());
});

/* 播放状态（与脚本轮播共用 ScriptLoop.status()） */
const scriptState = computed(() => state.light.script || {});
const playRunning = computed(() => !!scriptState.value.running);
const playText = computed(() => {
  const s = scriptState.value;
  return s.running ? '播报中 第 ' + ((s.index || 0) + 1) + '/' + (s.total || 0) + ' 条' : '已停止';
});
/* 取材来源的中文名（后端 ScriptLoop.SOURCE_LABELS 的同一套说法） */
const SCRIPT_SOURCE_LABEL = {
  auto: '自动（轮播池优先）',
  items: '话术条目',
  library: '话术库',
  pool: '实时话术轮播池',
};
const autoSourceLabel = computed(() => SCRIPT_SOURCE_LABEL[String((state.cfg.realtime_script || {}).source || 'auto')] || '自动');
const playDetail = computed(() => {
  const s = scriptState.value;
  const parts = [];
  if (s.loopMode) parts.push(s.loopMode === 'random' ? '随机循环' : '顺序循环');
  if (s.running && s.sourceLabel) parts.push(s.sourceLabel);
  if (s.total) parts.push('共 ' + s.total + ' 条');
  if (s.running && s.intervals && s.intervals.length === 2) parts.push('间隔 ' + s.intervals[0] + '-' + s.intervals[1] + ' 秒');
  if (s.running && s.loopPlay === false) parts.push('播完一遍就停');
  if (s.buffered !== undefined) parts.push('已缓冲 ' + (s.buffered || 0) + '/' + (s.bufferSize || 0));
  /* 播报器开着但轮播没开：顶栏「语音播报」不会再顺手把轮播点亮（2026-12 用户要求），
     所以这里说清楚「还差一步」，免得以为点了语音播报却没声音是坏的 */
  if (!s.running && state.light && state.light.broadcasting) parts.push('播报器已启动；轮播未启动（「启动」只标记下次开播）');
  /* 开播自动轮播按「上次用的来源」起：没在播时说清楚会念哪一份。以前不说，
     用户改了轮播池、开播却念了「话术条目」里的老句子，完全看不出为什么（2026-12）。 */
  if (!s.running && (state.cfg.realtime_script || {}).auto_start) parts.push('开播自动轮播：' + autoSourceLabel.value);
  if (s.error) parts.push('错误：' + s.error);
  return parts.join(' · ');
});
/* ── 轮播池操作：可编辑表格 ↔ 配置里的纯文本 ──
 * 每行格式：有场景时「场景<TAB>话术」，没有场景就是话术本身
 * （后端 _split_pool_text 播报前会去掉 TAB 前缀，场景不会念出来）。 */
function newRow(scene, text) {
  rowSeq += 1;
  return { id: rowSeq, scene: cleanScene(scene), text: String(text || '') };
}
function rowsToText() {
  return rows.value.map((row) => {
    const scene = cleanScene(row.scene);
    return scene ? scene + '\t' + row.text : row.text;
  }).join('\n');
}
function syncContent() {
  const next = rowsToText();
  /* 用户动手改轮播池 = 就是想播这里：把「取材来源」记成 pool（realtime_script.source）。
   * 不记的话开播自动轮播还是走老的三级优先级（话术条目 → 话术库 → 轮播池），
   * 轮播池写得再漂亮也播不到，队列里出现的是「话术条目」里那句老话术
   * （2026-12 用户反馈：轮播池改成 3 句，播出来却是另一句欢迎语）。 */
  if (next !== String(state.cfg.realtime_script.content || '')) {
    setPath(state.cfg, 'realtime_script.source', 'pool');
  }
  state.cfg.realtime_script.content = next;
  scheduleRowAudio();   // 句子变了就重查「这句有没有音频」（防抖，停手 0.6 秒才问后台）
}

/* parsePoolText 解析器见 ../lib/realtime-rows.js（纯函数）。 */

/* 纯文本 → 表格行：识别「场景<TAB>」前缀 / 【场景】标题 / AI 说明行。
 * dropPreamble 只用于「生成话术」：第一个场景标题之前都是 AI 的开场说明，整段丢掉。 */
function parsePoolText(text, options = {}) {
  return parsePoolTextUtil(text, newRow, options);
}

function rowsFromText(text) {
  const out = parsePoolText(text);
  return out.length ? out : [newRow('', '')];
}

/* 外部改动（生成 / 整理 / 配置还原）→ 重新拆行，并把规范化的结果写回配置，
 * 这样表格里看到的每一条和实际轮播的内容永远一致。 */
watch(
  () => state.cfg.realtime_script.content,
  (val) => {
    const text = String(val || '');
    if (rows.value.length && text === rowsToText()) return;
    rows.value = rowsFromText(text);
    const normalized = rowsToText();
    if (normalized !== text) state.cfg.realtime_script.content = normalized;
  },
  { immediate: true },
);

function setRowEl(id, el) {
  if (el) rowEls.set(id, el);
  else rowEls.delete(id);
}
function focusRow(id, caret) {
  const el = rowEls.get(id);
  if (!el) return;
  el.focus();
  const pos = caret === undefined ? el.value.length : Math.max(0, Math.min(caret, el.value.length));
  el.setSelectionRange(pos, pos);
}
function rememberCaret(row, ev) {
  const el = ev && ev.target ? ev.target : null;
  if (!el || el.selectionStart === null || el.selectionStart === undefined) return;
  rowCarets.set(row.id, {
    start: el.selectionStart,
    end: el.selectionEnd === null || el.selectionEnd === undefined ? el.selectionStart : el.selectionEnd,
  });
}
function onRowFocus(row, ev) {
  activeRowId.value = row.id;
  rememberCaret(row, ev);
}
function onRowInput(row, ev) {
  if (rowIsAudio(row)) return;
  row.text = String((ev && ev.target && ev.target.value) || '');
  rememberCaret(row, ev);
  syncContent();
}
function addRowAfter(index, focus = true) {
  const ref = rows.value[index];
  const row = newRow(ref ? ref.scene : '', '');
  const at = Math.max(0, Math.min(index + 1, rows.value.length));
  rows.value.splice(at, 0, row);
  syncContent();
  if (focus) nextTick(() => focusRow(row.id, 0));
}
function addRow() {
  addRowAfter(rows.value.length - 1);
}
function removeRow(index) {
  const row = rows.value[index];
  if (!row) return;
  rows.value.splice(index, 1);
  rowEls.delete(row.id);
  rowCarets.delete(row.id);
  if (!rows.value.length) rows.value.push(newRow('', ''));
  syncContent();
  nextTick(() => {
    const target = rows.value[Math.min(index, rows.value.length - 1)];
    if (target) focusRow(target.id);
  });
}
/* 上移 / 下移一条：只换顺序，和手改内容一样只动 state.cfg，点「保存」才落库 */
function moveRow(index, delta) {
  const from = rows.value[index];
  const to = index + delta;
  if (!from || to < 0 || to >= rows.value.length) return;
  rows.value.splice(index, 1);
  rows.value.splice(to, 0, from);
  syncContent();
  nextTick(() => focusRow(from.id, rowCarets.has(from.id) ? rowCarets.get(from.id).start : 0));
}
function onRowEnter(index, ev) {
  if (ev && (ev.isComposing || ev.keyCode === 229)) return; // 输入法选词的回车不算
  addRowAfter(index);
}
/* 粘贴时按 30 字上限自动切行：粘一段长话术进来会直接变成多条 */
function onRowPaste(row, ev) {
  const clip = ev && ev.clipboardData ? ev.clipboardData.getData('text') : '';
  if (!clip) return;
  const el = ev.target;
  const start = el.selectionStart === null || el.selectionStart === undefined ? row.text.length : el.selectionStart;
  const end = el.selectionEnd === null || el.selectionEnd === undefined ? start : el.selectionEnd;
  const pieces = splitLine(row.text.slice(0, start) + clip + row.text.slice(end));
  ev.preventDefault();
  if (!pieces.length) {
    row.text = '';
    syncContent();
    return;
  }
  const index = rows.value.findIndex((r) => r.id === row.id);
  row.text = pieces[0];
  if (pieces.length > 1 && index >= 0) {
    rows.value.splice(index + 1, 0, ...pieces.slice(1).map((line) => newRow(row.scene, line)));
  }
  syncContent();
  nextTick(() => {
    if (pieces.length > 1 && index >= 0) focusRow(rows.value[index + pieces.length - 1].id);
    else focusRow(row.id, start + pieces[0].length);
  });
}

/* ── 变量插入：插到当前行光标处 ── */
function targetRow() {
  const active = rows.value.find((r) => r.id === activeRowId.value);
  if (active) return active;
  if (rows.value[0]) return rows.value[0];
  const row = newRow('', '');
  rows.value.push(row);
  return row;
}
function variableOptions(scope) {
  const out = [];
  if (scope !== 'video') templateVars.value.forEach((v) => out.push({ value: v, label: '{' + v + '}' }));
  if (scope !== 'template') videoVars.value.forEach((v) => out.push({ value: v, label: '{' + v + '} · 音画同步' }));
  return out;
}
async function insertVariable(row, scope) {
  const target = row || targetRow();
  const opts = variableOptions(scope || 'all');
  if (!opts.length) {
    toast(scope === 'video' ? '还没有视频变量规则：这一版界面已不再提供新增，放视频请用「关键词回复 › 类型＝视频」' : '没有可用变量', 'warn');
    return;
  }
  const picked = await modal({
    title: '插入变量',
    text: '变量在播报时替换成实际内容（如 {当前时间} → 20:30）。',
    fields: [{ key: 'v', label: '选择变量', type: 'select', options: opts, value: opts[0].value }],
  });
  if (!picked || !picked.v) return;
  const caret = rowCarets.get(target.id) || { start: target.text.length, end: target.text.length };
  const s = Math.max(0, Math.min(caret.start, target.text.length));
  const e = Math.max(s, Math.min(caret.end, target.text.length));
  const token = '{' + picked.v + '}';
  target.text = target.text.slice(0, s) + token + target.text.slice(e);
  syncContent();
  nextTick(() => focusRow(target.id, s + token.length));
}
function insertVar() {
  return insertVariable(targetRow(), 'template');
}

/* ── 每行音频：状态、试听、预合成 ── */
const poolTexts = computed(() => {
  const out = [];
  const seen = new Set();
  rows.value.forEach((row) => {
    const text = String(row.text || '').trim();
    if (text && !seen.has(text)) {
      seen.add(text);
      out.push(text);
    }
  });
  return out;
});
const poolVarTexts = computed(() => poolTexts.value.filter((t) => VAR_TOKEN.test(t)));
const poolVarHint = computed(() => (poolVarTexts.value.length ? ' · 含变量 ' + poolVarTexts.value.length : ''));
const audioReadyCount = computed(() => poolTexts.value.filter((t) => t.startsWith(POOL_AUDIO_PREFIX)
  || POOL_AUDIO_SUFFIX.test(t) || !!(rowAudioMap.value[t] || {}).audio).length);
const poolSynthTitle = computed(() => {
  const total = poolTexts.value.length;
  if (!total) return '轮播池还没有话术';
  const vars = poolVarTexts.value.length;
  const varNote = vars ? '；含 {变量} 的 ' + vars + ' 句不参与合成（播报时才替换，合成到缓存也命中不了）' : '';
  const missing = total - audioReadyCount.value - vars;
  if (missing <= 0) return '池里的 ' + (total - vars) + ' 句都已有音频：播报时直接放，不再现场合成' + varNote;
  return '把还没有音频的 ' + missing + ' 句交给 TTS 预合成（已合成的不重复合成），播报时直接放音频' + varNote;
});
function rowAudio(row) {
  return rowAudioMap.value[String((row && row.text) || '').trim()] || null;
}
/* 注意：后台对每句都会回一条 {audio:false}，所以「有没有音频」要看 audio 字段，
 * 不能只看这条记录在不在（否则整池都显示成已合成）。 */
function rowHasAudio(row) {
  if (rowIsAudio(row)) return true;
  const info = rowAudio(row);
  return !!(info && info.audio);
}
/* 含 {变量}：播报前才会替换成真实内容，所以预合成没有意义 */
function rowHasVariable(row) {
  const text = String((row && row.text) || '').trim();
  if (!text || rowIsAudio(row)) return false;
  const info = rowAudio(row);
  if (info && typeof info.variable === 'boolean') return info.variable;
  return VAR_TOKEN.test(text);
}
function videoTitle(row) {
  const text = String((row && row.text) || '').trim();
  if (!text) return '这一行还是空的';
  if (rowHasVariable(row)) return '含 {变量} 的行不生成：播报时才替换成实际内容';
  if (rowVideoBusy.value[row.id]) return '正在生成数字人视频…';
  return '生成数字人视频：音频驱动先合成音频再录制，文本驱动直接按文本渲染';
}

/* 单行生成数字人视频：直接调 /digital-human/preset。
 * 后端按当前服务商能力分流——音频驱动（LiveTalking）TTS 后录音，文本驱动（渲染型）直接出片。
 * 不做 session 预判：文本驱动本来就不需要会话，音频驱动没会话时后端会把原因报回来。 */
async function onRowVideo(row) {
  const text = String((row && row.text) || '').trim();
  if (!text) {
    toast('这一行还是空的', 'warn');
    return;
  }
  if (rowHasVariable(row)) {
    toast('含 {变量} 的行不能生成数字人视频：播报时才替换成实际内容', 'warn');
    return;
  }
  if (rowVideoBusy.value[row.id]) return;
  rowVideoBusy.value = { ...rowVideoBusy.value, [row.id]: true };
  try {
    const st = await api('GET', '/digital-human');
    const status = (st && st.status) || {};
    if (!status.enabled) {
      toast('数字人没启用：先在「系统设置 › 数字人管理」打开某家服务商的「启用服务商」', 'err');
      return;
    }
    const r = await api('POST', '/digital-human/preset', { text });
    const saved = (r && (r.video || r.path || r.file)) || '';
    toast('已生成数字人视频：' + (saved || text.slice(0, 22)), 'ok');
  } catch (err) {
    toast('生成数字人视频失败：' + err.message, 'err');
  } finally {
    const next = { ...rowVideoBusy.value };
    delete next[row.id];
    rowVideoBusy.value = next;
  }
}

function audioTitle(row) {
  const text = String((row && row.text) || '').trim();
  if (!text) return '这一行还是空的';
  if (rowIsPlaying(row)) return '正在试听这一句 · 点一下停止';
  if (rowIsAudio(row)) return '音频素材（播报时直接放文件）· 点一下试听';
  if (rowHasAudio(row)) return '已有音频（播报时直接放，不再合成）· 点一下试听';
  if (rowHasVariable(row)) return '这一行含 {变量}：播报时才替换成实际内容，不参与预合成';
  return '还没有音频 · 点一下交给 TTS 合成，之后播报直接用';
}
function mapAudioItems(items) {
  const map = {};
  (Array.isArray(items) ? items : []).forEach((item) => {
    if (item && item.text) map[item.text] = item;
  });
  return map;
}
function scheduleRowAudio() {
  if (poolAudioTimer) clearTimeout(poolAudioTimer);
  poolAudioTimer = setTimeout(() => { poolAudioTimer = 0; void refreshRowAudio(); }, 600);
}
async function refreshRowAudio(force = false) {
  const texts = poolTexts.value;
  if (!texts.length) {
    rowAudioMap.value = {};
    poolAudioKey = '';
    return;
  }
  /* 只问「还不知道状态」的句子。用户每停手 0.6 秒（scheduleRowAudio）就走一次这里，
   * 几百行的池子以前每次都把整池重问一遍后台（后台要给每一句 stat 一次音频文件）。
   * 新加 / 改过的句子一定不在 rowAudioMap 里，所以照样会被问到；
   * force=true（重新进页面、切回轮播池、合成结束后）才整池重问 —— 那时缓存可能被清过，
   * 沿用旧结论会把「其实没音频」显示成「已有音频」。 */
  const known = rowAudioMap.value;
  const ask = force ? texts : texts.filter((t) => !(t in known));
  if (!ask.length) return;
  const key = ask.join('\u0001');
  if (!force && key === poolAudioKey) return;   // 同一批没变就别反复问后台
  const seq = ++poolAudioSeq;
  try {
    const r = await api('POST', '/script/pool/audio', { texts: ask });
    if (seq !== poolAudioSeq) return;  // 只认最后一次请求的结果
    const fresh = mapAudioItems(r.items);
    if (force) {
      rowAudioMap.value = fresh;
    } else {
      /* 合并：新问到的为准，已知的原样留着；顺手丢掉已经从池子里删掉的句子 */
      const alive = new Set(texts);
      const merged = { ...fresh };
      Object.keys(known).forEach((t) => {
        if (!(t in merged) && alive.has(t)) merged[t] = known[t];
      });
      rowAudioMap.value = merged;
    }
    poolAudioKey = key;
    poolAudioStale = false;
  } catch (err) {
    if (seq !== poolAudioSeq || poolAudioStale) return;
    poolAudioStale = true;
    toast(err.status === 404
      ? '暂时读不到每行音频状态：客户端后台是旧进程，重启客户端后就能用'
      : '读取每行音频状态失败：' + err.message, 'warn');
  }
}
/* 点左边的小图标：没有音频 → 现场合成这一句；有音频 → 试听；正在试听这一行 → 停止。
 * 试听直接走 /audio/play：TTS 缓存也在 data 目录下，按「tts_cache/文件名」播。
 * 播报没开始的时候 /audio/play 会 play_now 一直等到播完才返回，所以这个 await 结束
 * 就等于「这一句放完了」；播放期间点停止走 /audio/stop，把它打断后请求立刻返回。 */
async function onRowAudio(row) {
  const text = String((row && row.text) || '').trim();
  if (!text) {
    toast('这一行还是空的', 'warn');
    return;
  }
  if (rowIsPlaying(row)) {           // 图标已经是停止 → 再点一下就是停止试听
    await stopRowAudio(false);
    return;
  }
  /* 音频素材行：直接播放素材文件本身，不送 TTS */
  if (rowIsAudio(row)) {
    if (rowPlayId.value) await stopRowAudio(true);
    const seq = ++rowPlaySeq;
    rowPlayId.value = row.id;
    try {
      await api('POST', '/media/preview', {
        name: '直播话术/' + rowAudioPath(row),
        preview_only: true,
      });
    } catch (err) {
      /* 这一支以前只有 try/finally：后端 400（找不到文件 / 格式不认）会静默冒到 unhandledrejection，
       * 主播只觉得「点了没反应」。失败必须说出来。 */
      toast('这段音频没能播放：' + ((err && err.message) || err), 'warn');
    } finally {
      if (seq === rowPlaySeq) rowPlayId.value = 0;
    }
    return;
  }
  /* 含 {变量} 的行：点文本图标（合成）也好、点播放也好，都没意义 ——
   * 播报前 render_template() 才把它换成真实内容，这里一刀切拦掉，别送去 TTS。 */
  if (rowHasVariable(row)) {
    toast('这一行含 {变量}：播报时才替换成实际内容，不能预合成', 'warn');
    return;
  }
  const info = rowHasAudio(row) ? rowAudio(row) : null;
  if (!info) {
    await synthRows([text]);
    return;
  }
  if (rowPlayId.value) await stopRowAudio(true);  // 别的行还在响：先停掉，别两句话叠在一起
  const seq = ++rowPlaySeq;
  rowPlayId.value = row.id;
  try {
    const r = await api('POST', '/audio/play', { name: 'cache/audio/' + info.file });
    if (seq !== rowPlaySeq) return;   // 中途被停 / 换成别的行，别再补一条提示
    if (r && r.queued) {
      toast('播报进行中，这一句排在队列后面（要停下来请用中控台的「暂停播放」）', 'warn');
    } else {
      toast('试听：' + (text.length > 14 ? text.slice(0, 14) + '…' : text), 'ok');
    }
  } catch (err) {
    if (seq !== rowPlaySeq) return;   // 被停止打断不算失败
    toast(err.message, 'err');
  } finally {
    if (seq === rowPlaySeq) clearRowPlay();
  }
}
function synthPool() {
  return synthRows(poolTexts.value.filter((t) => !t.startsWith(POOL_AUDIO_PREFIX)
    && !POOL_AUDIO_SUFFIX.test(t) && !(rowAudioMap.value[t] || {}).audio));
}

/* 合成数字人视频：把池里的固定话术交给「数字人预合成」后台逐句录成 mp4。
 * 带 {变量} 的句子跳过——每次渲染都不一样，录了也命中不了缓存（后端同样会过滤）。
 * 录制靠 LiveTalking 的会话，所以数字人窗口没连上时接口会直接报错，toast 里能看见。 */
async function synthDhVideos() {
  if (dhBusy.value) return;
  const all = poolTexts.value.filter((t) => !!String(t || '').trim());
  const skippedVar = all.filter((t) => VAR_TOKEN.test(t)).length;
  const targets = all.filter((t) => !VAR_TOKEN.test(t));
  if (!targets.length) {
    toast(skippedVar
      ? '池里的 ' + skippedVar + ' 句都带 {变量}，不能预合成数字人视频'
      : '轮播池是空的：先加几句固定话术', 'warn');
    return;
  }
  dhBusy.value = true;
  try {
    /* 录制要靠 LiveTalking 的会话：没连上就直接说清楚，别提交一个注定失败的批次 */
    const st = await api('GET', '/digital-human');
    const dhStatus = (st && st.status) || {};
    if (!dhStatus.enabled) {
      toast('数字人没启用：先在「数字人」页勾上「启用数字人」', 'err');
      return;
    }
    if (!dhStatus.session) {
      toast('数字人窗口还没连上：先在侧栏打开「数字人窗口」，预合成要靠它的会话录', 'err');
      return;
    }
    const r = await api('POST', '/digital-human/preset/batch', { texts: targets });
    const parts = ['开始合成 ' + (r.total || targets.length) + ' 句数字人视频'];
    if (skippedVar) parts.push('跳过 ' + skippedVar + ' 句含变量的');
    parts.push('录好的视频在「系统设置 › 缓存管理」里看');
    poolAudioMsg.value = parts.join('，');
    toast(parts.join('，'), 'ok');
  } catch (err) {
    toast('合成数字人视频没启动：' + err.message, 'err');
  } finally {
    dhBusy.value = false;
  }
}
async function synthRows(texts) {
  if (poolBusy.value) return;
  const all = (texts || []).filter((t) => !!String(t || '').trim());
  /* 含 {变量} 的先挑出来：这些句子播报时才替换成真实内容，合成出来也命中不了缓存 */
  const skippedVar = all.filter((t) => VAR_TOKEN.test(t)).length;
  const targets = all.filter((t) => !VAR_TOKEN.test(t));
  if (!targets.length) {
    toast(skippedVar
      ? '含 {变量} 的 ' + skippedVar + ' 句不能预合成：播报时才替换成实际内容'
      : '池里的句子都合成过了，播报时直接放音频', skippedVar ? 'warn' : 'ok');
    return;
  }
  poolBusy.value = true;
  poolAudioMsg.value = '正在合成 ' + targets.length + ' 条…';
  try {
    const r = await api('POST', '/script/pool/synthesize', {
      texts: targets,
      only_missing: true,
      batch_size: clampInt(state.cfg.script.synthesis.batch_size, 3),
      sleep: clampNum(state.cfg.script.synthesis.sleep_seconds, 1),
    });
    /* 合并而不是替换：后台只回这次提交的那几句，替换会把别的行的音频状态丢掉
     * （整池会显示成「已合成 2」，下次「合成音频」又把已有音频的句子重排一遍）。 */
    rowAudioMap.value = { ...rowAudioMap.value, ...mapAudioItems(r.items) };
    poolAudioKey = '';   // 下次进页面老老实实重查一遍
    const parts = ['合成 ' + (r.done || 0) + '/' + (r.total || targets.length) + ' 条'];
    if (r.cached) parts.push('其中 ' + r.cached + ' 条本来就有音频');
    if (r.failed) {
      const why = Array.isArray(r.errors) && r.errors.length ? '：' + r.errors[0] : '';
      parts.push('失败 ' + r.failed + ' 条' + why);
    }
    /* 前端已经先把变量句滤掉了，后台的 skippedCount 对这几次提交是 0；
     * 取较大值才能把「为什么少合成了几句」说清楚 */
    const skipped = Math.max(Number(r.skippedCount) || 0, skippedVar);
    if (skipped) parts.push('跳过 ' + skipped + ' 句含变量的（播报时才替换，不能预合成）');
    if (r.jitter) parts.push('开了「音效随机变化」，预合成命中不了缓存，播报时仍会当场合成');
    poolAudioMsg.value = parts.join('，');
    toast(parts.join('，'), r.failed ? 'warn' : 'ok');
  } catch (err) {
    poolAudioMsg.value = '合成失败：' + err.message;
    toast(err.message, 'err');
  } finally {
    poolBusy.value = false;
  }
}

/* ── 轮播池：生成 / 整理 / 保存 / 追加 ── */
async function genScript() {
  if (generating.value) return;
  generating.value = true;
  setGenMsg(isPool.value ? '正在生成话术…' : '正在请求模型生成话术……', false);
  try {
    const prompt = isPool.value
      ? String(state.cfg.realtime_script.prompt || '')
      : String(state.cfg.script.prompt || '');
    const r = await api('POST', '/ai/script', { prompt }, { timeoutMs: 180000 });
    const text = String((r && r.text) || '').trim();
    if (!text) {
      setGenMsg('模型返回空内容，请检查模型配置或换一个提示词后重试', true);
      toast('生成失败：模型返回空内容', 'err');
      return;
    }
    if (isPool.value) {
      const pieces = parsePoolText(text, { dropPreamble: true, dropMeta: true });
      if (!pieces.length) {
        setGenMsg('生成结果为空', true);
        toast('生成结果为空', 'warn');
        return;
      }
      // 生成前顺带把旧内容里的 AI 说明行清掉（场景 / 手写话术保持不动）
      if (viewMode.value === 'text') {
        /* 文本视图：直接追加到多行输入框，不再拆表格（用户 2026-11-29 的要求） */
        const body = pieces.map((p) => p.text).join('\n');
        poolTextView.value = (String(poolTextView.value || '').trim() + '\n' + body).trim();
      } else {
      const existing = parsePoolText(rowsToText(), { dropMeta: true });
      rows.value = existing.concat(pieces);
      }
      syncContent();
      nextTick(() => {
        const last = rows.value[rows.value.length - 1];
        if (last) focusRow(last.id); // 生成的内容在表格末尾，滚过去让主播直接看到
      });
      const sceneCount = new Set(pieces.map((row) => row.scene).filter((s) => !!s)).size;
      setGenMsg('已生成 ' + pieces.length + ' 条话术' + (sceneCount ? ' · ' + sceneCount + ' 个场景' : ''), false);
      toast('已生成 ' + pieces.length + ' 条话术' + (sceneCount ? ' · ' + sceneCount + ' 个场景' : '') + '（每条不超过 ' + MAX_ROW_CHARS + ' 字）', 'ok');
    } else {
      genOut.value = (String(genOut.value || '').trim() + '\n' + text).trim();
      setGenMsg('已生成 ' + text.length + ' 字（模型 ' + (r.model || '-') + '），可继续「改写结果」或保存到话术库', false);
      toast('已生成新话术', 'ok');
    }
  } catch (err) {
    setGenMsg('生成失败：' + err.message, true);
    toast('生成失败：' + err.message, 'err');
  } finally {
    generating.value = false;
  }
}

function fragmentScript() {
  const pieces = parsePoolText(rowsToText(), { dropMeta: true });
  if (!pieces.length) {
    toast('没有可整理的内容', 'warn');
    return;
  }
  rows.value = pieces;
  syncContent();
  const sceneCount = new Set(pieces.map((row) => row.scene).filter((s) => !!s)).size;
  toast('已整理为 ' + pieces.length + ' 条' + (sceneCount ? ' · ' + sceneCount + ' 个场景' : '') + '（每条不超过 ' + MAX_ROW_CHARS + ' 字）', 'ok');
}

/* 清空：一次清掉轮播池里的全部话术，清完留一行空行接着就能写。
 * 轮播池是自动保存的（改一行就写配置），所以清空必然当场生效，先确认一次再动。 */
async function clearPool() {
  const n = rows.value.filter((row) => String(row.text || '').trim()).length;
  if (!n) {
    toast('轮播池已经是空的', 'warn');
    return;
  }
  const ok = await modal({
    title: '清空轮播池',
    text: '确定清空实时话术轮播池里的 ' + n + ' 条话术吗？清空立刻写进配置，不能撤销。',
    okText: '清空',
  });
  if (!ok) return;
  rows.value = [newRow('', '')];
  rowEls.clear();
  rowCarets.clear();
  syncContent();
  await flushSave();
  nextTick(() => {
    const first = rows.value[0];
    if (first) focusRow(first.id);
  });
  toast('轮播池已清空', 'ok');
}

/* 保存按钮：轮播池直接落配置（自动保存的强制版），话术文件走 PUT /library/script */
async function saveCurrent() {
  if (!isPool.value) {
    await saveFileContent();
    return;
  }
  syncContent();
  await flushSave();
  toast('轮播池已保存', 'ok');
}


/* ── 音频话术文件：列表 / 内容 / 增删改 ── */
function loadContent() {
  const cur = files.value.find((f) => f.name === current.value);
  if (cur) {
    content.value = cur.text || '';
    fileInfo.value = '共 ' + (cur.count || 0) + ' 条 · ' + (cur.updated || '');
  } else {
    content.value = '';
    fileInfo.value = '就绪';
  }
}

function selectFile(name) {
  poolSelected.value = false;
  current.value = name;
  loadContent();
}

async function loadFiles(silent) {
  try {
    const r = await api('GET', '/library/script');
    files.value = r.files || [];
  } catch (err) {
    files.value = [];
    if (!silent) toast('读取话术库失败：' + err.message, 'err');
    return;
  }
  if (files.value.length && !files.value.some((f) => f.name === current.value)) current.value = files.value[0].name;
  if (!files.value.length) {
    /* 库空了只清选中项，不动 poolSelected：动了它 watch 就会把 tab 切走，
     * 用户删掉最后一份话术文件时会被莫名踢回「轮播池」。留在原 tab 看空态提示。 */
    current.value = '';
    return;
  }
  if (!isPool.value) loadContent();
}

async function saveFileContent() {
  if (!current.value) {
    toast('请先选择话术文件', 'warn');
    return;
  }
  try {
    const r = await api('PUT', '/library/script', { name: current.value, text: content.value });
    const idx = files.value.findIndex((f) => f.name === current.value);
    if (idx >= 0 && r.file) {
      files.value[idx] = Object.assign({}, files.value[idx], r.file, { lines: (r.file.text || '').split(/\r?\n/).filter((x) => x.trim()) });
    } else if (r.files) {
      files.value = r.files;
    }
    fileInfo.value = '已保存 · ' + ((r.file && r.file.text ? r.file.text.split(/\r?\n/).filter((x) => x.trim()).length : 0)) + ' 条';
    toast('话术已保存', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function createFile() {
  const r = await modal({ title: '新建话术文件', fields: [{ key: 'name', label: '文件名（不含扩展名）', value: '新话术' }] });
  if (!r || !String(r.name || '').trim()) return;
  const name = String(r.name).trim().replace(/\.txt$/i, '');
  if (files.value.some((f) => f.name === name)) {
    // 同名再建会把已有话术清空（PUT 是覆盖写），这里直接切过去，别动内容
    selectFile(name);
    toast('话术文件已存在，已切换到「' + name + '」', 'warn');
    return;
  }
  try {
    const saved = await api('PUT', '/library/script', { name: name, text: '' });
    // 后端会清洗非法字符（如 a:b → ab），以后端返回的名字为准
    const finalName = (saved.file && saved.file.name) || name;
    await loadFiles(true);
    await loadAssets(true);
    selectFile(finalName);
    toast('已新建话术文件「' + finalName + '」', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function renameFile() {
  if (isPool.value || !current.value) {
    toast('请先选择要重命名的音频话术文件', 'warn');
    return;
  }
  const r = await modal({
    title: '重命名话术文件',
    fields: [{ key: 'name', label: '新的文件名（不含扩展名）', value: current.value }],
  });
  if (!r || !String(r.name || '').trim()) return;
  const next = String(r.name).trim().replace(/\.txt$/i, '');
  if (next === current.value) return;
  try {
    await api('POST', '/library/script/rename', { name: current.value, new_name: next });
    current.value = next;
    await loadFiles(true);
    await loadAssets(true);  // 素材目录跟着话术文件一起改名，数量重新对一遍
    toast('已重命名', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}



/* ── 合成记录：每份话术文件最近一次批量合成用的服务/音色/条数 ── */

async function loadRecords(silent) {
  try {
    const r = await api('GET', '/script/records');
    const map = {};
    (r.records || []).forEach((rec) => { map[rec.name] = rec; });
    records.value = map;
  } catch (err) {
    records.value = {};
    if (!silent) toast('读取合成记录失败：' + err.message, 'err');
  }
}




/* ── 话术音频素材：和话术文件绑在一起的目录（data/直播话术/<文件名>/）──
 * 「素材」列显示这份话术已有几条音频；下面的素材面板直接在那个目录里增删试听。
 * saveAudio：合成时顺手把音频复制进素材目录（默认开，等于「合成完就有素材听」）。 */
const assets = ref({ counts: {}, loose: 0 });
const saveAudio = ref(true);

/* 读不到素材数量时只提示一次（每份文件的素材列都会调它，别刷屏）。
 * 404 = 后台还是没有这个接口的旧进程，是最常见的「合成完素材还是 0 条」。 */
let assetsStale = false;
async function loadAssets() {
  try {
    const r = await api('GET', '/script/assets');
    assets.value = { counts: r.counts || {}, loose: r.loose || 0 };
    assetsStale = false;
  } catch (err) {
    assets.value = { counts: {}, loose: 0 };
    if (assetsStale) return;
    assetsStale = true;
    toast(err.status === 404
      ? '暂时读不到音频素材数量：客户端后台是旧进程，重启客户端后就能看到'
      : '读取音频素材失败：' + err.message, 'warn');
  }
}



/* 文件表里点「N 条」→ 跳到「音频素材」tab，并把搜索框填成这份话术的名字：
 * 原来靠「当前话术 / 未归档」两个子 tab 切目录，现在一个搜索词就够了。 */
const assetFilter = ref('');
/* 点 tab 头直接进素材库 = 看全部（清掉上次从文件表带过来的搜索词）；
 * 点文件表里的「N 条」= 带话术文件名进来，搜索框预填成这个名字。 */
function openAssets(name) {
  assetFilter.value = String(name || '');
  switchTab('assets');
}

const synthesizing = ref(false);
const synthState = ref('');

/* 「合成所有话术」按文件分组提交（每份文件各记一条合成状态）；「合成当前话术」只提交当前文件
 * （内容以编辑区为准，含未保存的改动）。 */
async function synthesize(all) {
  if (synthesizing.value) return;
  const groups = [];
  /* 含 {变量} 的行不进合成：播报前才替换成真实内容，存成音频也永远用不上。
   * 后台同样会再筛一遍（老客户端的请求也拦得住），这里先筛是为了给出准确的「跳过 N 句」。 */
  let skippedVar = 0;
  const addGroup = (name, lines) => {
    const kept = [];
    (Array.isArray(lines) ? lines : []).forEach((x) => {
      const text = String(x == null ? '' : x);
      if (!text.trim()) return;
      if (VAR_TOKEN.test(text)) { skippedVar += 1; return; }
      kept.push(x);
    });
    if (kept.length) groups.push({ name, texts: kept });
  };
  if (all) {
    files.value.forEach((f) => addGroup(f.name, f.lines));
  } else if (current.value) {
    addGroup(current.value, String(content.value || '').split(/\r?\n/));
  }
  const totalTexts = groups.reduce((sum, g) => sum + g.texts.length, 0);
  if (!totalTexts) {
    toast(skippedVar
      ? '含 {变量} 的 ' + skippedVar + ' 句不能预合成：播报时才替换成实际内容'
      : '没有可合成的话术', skippedVar ? 'warn' : 'ok');
    return;
  }
  synthesizing.value = true;
  synthState.value = '正在合成 ' + totalTexts + ' 条（' + groups.length + ' 个文件）...';
  try {
    const r = await api('POST', '/script/synthesize', {
      groups: groups,
      batch_size: clampInt(state.cfg.script.synthesis.batch_size, 3),
      sleep: clampNum(state.cfg.script.synthesis.sleep_seconds, 1),
      save_audio: !!saveAudio.value,
    }, { timeoutMs: 0 });   // 批量合成本来就要跑几分钟，别让超时打断
    const done = r.done || 0;
    const failed = r.failed || 0;
    const reasons = (Array.isArray(r.errors) ? r.errors : []).filter(Boolean);
    const parts = ['合成完成：成功 ' + done + ' 条，失败 ' + failed + ' 条'];
    const skippedVarTotal = Math.max(Number(r.skipped) || 0, skippedVar);
    if (skippedVarTotal) parts.push('跳过 ' + skippedVarTotal + ' 句含变量的（播报时才替换，不能预合成）');
    /* 勾了「存进素材」却一条都没存成，必须当场说清原因：否则界面只报「合成成功」，
     * 素材列表还是 0 条，用户只能猜是没生效还是坏了。 */
    const lostSave = saveAudio.value && done > 0 && !r.saved;
    if (r.saved) parts.push('素材 +' + r.saved + ' 条（在「音频素材」tab 里）');
    else if (lostSave) parts.push('素材没存成' + (reasons.length ? '：' + reasons[0] : ''));
    synthState.value = parts.join('，');
    toast(parts.join('，'), failed || lostSave ? 'warn' : 'ok');
    loadRecords(true);
    loadAssets(true);
  } catch (err) {
    synthState.value = '合成失败：' + err.message;
    toast(err.message, 'err');
  } finally {
    synthesizing.value = false;
  }
}

/* ── 播放控制：轮播池与话术文件共用 ── */
const loopMode = computed({
  get: () => state.cfg.script.loop_mode || 'sequential',
  set: (v) => { state.cfg.script.loop_mode = v; },
});

/* 2026-12：界面只剩「轮播池 + 音频素材」两个 tab，已经没有「话术条目」这一份东西了，
 * 原来的「循环播放全部话术」开关（往 script.items 里写当前话术文件的行）连同
 * playFile / playOne / toggleFilePlay 一起删掉——它们正是让轮播池播不出去的来源。 */



/* 2026-11-29 用户：「启动」只是一个标记——开播时自动启动轮播；
 * 打开它本身不能开始语音播报，也不能立刻开始轮播。 */
const poolAutoStart = computed(() => !!state.cfg.realtime_script.auto_start);
function onPoolSwitch(on) {
  setPath(state.cfg, 'realtime_script.auto_start', !!on);
  flushSave();
  toast(on ? '已标记：开播时自动启动轮播（现在不会开始播报）' : '已取消开播自动轮播', 'ok');
}


/* ── 话术生成 / 改写（提示词跟着来源走，见 genPrompt） ──
 * 保存结果直接写进 script 话术库，并自动选中刚存的文件，接着就能编辑 / 合成 / 播放。 */
const genOut = ref('');
const genBusy = ref(false);
const genName = ref('');
const assetsLib = ref(null);
const genMsg = ref('');
const genErr = ref(false);

function setGenMsg(msg, isErr) {
  genMsg.value = msg || '';
  genErr.value = !!isErr;
}


/* 存进话术库（PUT /library/script 覆盖写），随后刷新列表并选中它 */
/* 2026-11-29 用户：「保存到素材」——生成结果直接合成成音频存进 data/直播话术，
 * 不用再先存话术库、再回「音频话术」页手动合成一遍。 */
function genFileName() {
  const name = String(genName.value || '').trim();
  if (name) return name;
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return 'AI话术-' + (d.getMonth() + 1) + pad(d.getDate()) + '-' + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds());
}

/* 素材页勾选音频 → 插入轮播池：文件名就是这句话的文本，一条音频对应轮播池一行 */
function insertAssetsToPool(picked) {
  /* 2026-11-29 用户：插入轮播池的是**音频文件本身**——这一行就写文件名（xxx.wav），
   * 播到它时后端直接放这个音频，不再走 TTS（见 script_loop 的 _pool_audio_path）。 */
  const names = (picked || [])
    .map((f) => {
      const name = String((f && f.name) || '').trim();
      if (!name) return '';
      const group = String((f && f.group) || '').trim();
      return POOL_AUDIO_PREFIX + (group ? group + '/' + name : name);
    })
    .filter((t) => !!t);
  if (!names.length) {
    toast('没有选中音频素材', 'warn');
    return;
  }
  const have = new Set(rows.value.map((r) => String(r.text || '').trim()));
  let added = 0;
  names.forEach((name) => {
    if (have.has(name)) return;
    rows.value.push(newRow('', name));
    have.add(name);
    added += 1;
  });
  syncContent();
  toast(added ? '已插入轮播池：' + added + ' 个音频（播到它直接放文件）' : '这些音频已经在轮播池里了', added ? 'ok' : 'warn');
}

/* 2026-11-29 用户：「音频生成」——输入提示词后只生成音频，不再把话术文本另存一份。 */
/* 只生成话术文本，填到「话术内容」，不合成、不保存 */
async function generateScriptText() {
  const prompt = String(assetPrompt.value || '').trim();
  if (!prompt) {
    toast('先写生成提示词', 'warn');
    return;
  }
  genBusy.value = true;
  setGenMsg('正在生成话术……', false);
  try {
    await flushSave();
    const r = await api('POST', '/ai/script', { prompt }, { timeoutMs: 180000 });
    const text = String((r && r.text) || '').trim();
    if (!text) {
      setGenMsg('模型返回空内容，请检查模型配置或换一个提示词后重试', true);
      toast('生成失败：模型返回空内容', 'err');
      return;
    }
    genOut.value = text;
    setGenMsg('话术已生成，确认内容后点「生成音频」', false);
  } catch (err) {
    setGenMsg('生成失败：' + err.message, true);
    toast('生成失败：' + err.message, 'err');
  } finally {
    genBusy.value = false;
  }
}

function clearGenResult() {
  genOut.value = '';
  setGenMsg('', false);
}

/* 只把「话术内容」合成成音频，不保存话术文本 */
async function generateAudio() {
  const text = String(genOut.value || '').trim();
  if (!text) {
    toast('话术内容为空，先点「生成话术」或手动填写', 'warn');
    return;
  }
  genBusy.value = true;
  setGenMsg('正在合成音频……', false);
  try {
    await flushSave();
    const name = genFileName();
    /* 2026-11-29 用户：整段「话术内容」合成成一个音频，不按行拆成多条 */
    const res = await api('POST', '/script/synthesize', {
      groups: [{ name, texts: [text] }],
      batch_size: clampInt(state.cfg.script.synthesis.batch_size, 3),
      sleep: clampNum(state.cfg.script.synthesis.sleep_seconds, 1),
      save_audio: true,
      audio_name: name + '.wav',
    }, { timeoutMs: 0 });
    const saved = Number(res.saved) || 0;
    const failed = Number(res.failed) || 0;
    await loadAssets(true);
    if (assetsLib.value) await assetsLib.value.reload();
    genName.value = '';
    if (saved > 0) {
      setGenMsg('已生成音频：' + name + '（' + saved + ' 条' + (failed ? '，失败 ' + failed + ' 条' : '') + '）', false);
      toast('音频已生成并保存到素材', 'ok');
    } else {
      setGenMsg('合成没有成功：' + name, true);
      toast('音频生成失败，未保存任何素材', 'warn');
    }
  } catch (err) {
    setGenMsg('生成失败：' + err.message, true);
    toast('生成失败：' + err.message, 'err');
  } finally {
    genBusy.value = false;
  }
}



/* ── 轮播池右栏宽度：左侧「肚脐」拉手拖动 / 键盘 ←→ / 双击恢复默认，记在 localStorage ── */
const SIDE_W_DEFAULT = 400;
const SIDE_W_MIN = 320;
const SIDE_W_MAX = 640;
const SIDE_W_KEY = 'livestream.realtime.sideW';
function clampSideW(v) {
  const n = Math.round(Number(v) || SIDE_W_DEFAULT);
  return Math.min(SIDE_W_MAX, Math.max(SIDE_W_MIN, n));
}
function readSideW() {
  try {
    const raw = localStorage.getItem(SIDE_W_KEY);
    return raw === null ? SIDE_W_DEFAULT : clampSideW(raw);
  } catch (e) {
    /* 隐私模式读不了 localStorage，用默认值就行 */
    return SIDE_W_DEFAULT;
  }
}
const sideW = ref(readSideW());
function saveSideW() {
  try { localStorage.setItem(SIDE_W_KEY, String(sideW.value)); } catch (e) { /* 记不住就算了，不影响拖动本身 */ }
}
let sideDrag = null;
function stopSideDrag() {
  sideDrag = null;
  window.removeEventListener('pointermove', onSideDragMove);
  window.removeEventListener('pointerup', endSideDrag);
  window.removeEventListener('pointercancel', endSideDrag);
  window.removeEventListener('blur', endSideDrag);
}
function startSideDrag(ev) {
  if (ev.button !== 0) return;
  sideDrag = { x: ev.clientX, w: sideW.value };
  try { ev.currentTarget.setPointerCapture(ev.pointerId); } catch (e) { /* 没有 pointer capture 也能靠 window 监听拖 */ }
  window.addEventListener('pointermove', onSideDragMove);
  window.addEventListener('pointerup', endSideDrag);
  window.addEventListener('pointercancel', endSideDrag);
  window.addEventListener('blur', endSideDrag);
  ev.preventDefault();
}
function onSideDragMove(ev) {
  if (!sideDrag) return;
  /* 拉手往左拖 = 右边那列变宽 */
  sideW.value = clampSideW(sideDrag.w - (ev.clientX - sideDrag.x));
}
function endSideDrag() {
  if (!sideDrag) return;
  stopSideDrag();
  saveSideW();
}
function nudgeSideW(dx) {
  sideW.value = clampSideW(sideW.value + dx);
  saveSideW();
}
function resetSideW() {
  sideW.value = SIDE_W_DEFAULT;
  saveSideW();
}

/* ── 生命周期 ── */
let offEvent = null;
onMounted(() => {
  /* 先挂事件再拉数据：loadFiles 还没回来时切走也不会漏掉 WS 的 script 状态 */
  offEvent = onEvent((msg) => {
    if (!msg || !msg.type) return;
    if (msg.type === 'script' && msg.status) state.light.script = msg.status;
    /* 批量合成：后台每合完一句就推一条，这一行的图标当场从「文本」变「播放」，
     * 不用等整批跑完 —— 池子大的时候那要等好几分钟 */
    if (msg.type === 'pool_synth' && msg.item) {
      rowAudioMap.value = { ...rowAudioMap.value, ...mapAudioItems([msg.item]) };
      if (msg.total) poolAudioMsg.value = '合成中 ' + (msg.done || 0) + '/' + msg.total + '…';
    }
  });
  loadFiles(false);
  loadRecords(true);
  loadAssets(true);
  void refreshRowAudio(true);
  void refreshCommerce();
});

/* 点徽章去开播准备，落在「主播设置」（商品设置已并入，用 live:product 让 App 滚到商品那一段） */
function openLiveSetup() {
  goto('live:product');
}
onActivated(async () => {
  if (!files.value.length) await loadFiles(true);
  loadRecords(true);
  loadAssets(true);
  /* 在『开播准备』里换过商品 / 关过总闸之后回来，徽章要立刻是新的 */
  void refreshCommerce(true);
  poolAudioKey = '';
  void refreshRowAudio(true);
  /* 从别的页回来：上一轮试听早结束了（或被停），别让图标还挂着「停止」 */
  clearRowPlay();
});
/* 页面在 <KeepAlive> 里（App.vue 的 tab 缓存）：切到别的 tab 走的是 deactivated，
 * onUnmounted 根本不触发。不管它的话试听会在后台一直响，用户回到列表也找不到停止入口
 * （图标状态早就被 clearRowPlay 清了）。这里和卸载走同一套收尾。 */
onDeactivated(() => {
  clearRowPlay();
  if (poolAudioTimer) { clearTimeout(poolAudioTimer); poolAudioTimer = 0; }
  void stopRowAudio(true);
});
onUnmounted(() => {
  stopSideDrag();
  if (offEvent) offEvent();
  /* 离开本页就别让试听在后台继续响，别留一个点不到的停止入口 */
  if (rowPlayId.value) void stopRowAudio(true);
});
</script>

<style scoped src="./RealtimeView.css"></style>
