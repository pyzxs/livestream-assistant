<template>
  <div class="page active">
    <!-- 2026-12 用户：克隆管理不再放全局设置 / 音色自动切换，页面直接从「服务商列表 + 详情」开始。
         语速 / 音量在中控台「音频效果控制」；AI 语音默认常开，自动换音色关闭（老配置进页面时纠正）。 -->
    <div class="vc-cols">
      <aside class="mps-side panel">
        <div class="mps-side-head">
          <input v-model="search" class="mps-search" type="text" placeholder="搜索服务商" />
          <button
            class="mps-refresh"
            :class="{ busy: voiceLoading }"
            type="button"
            :disabled="voiceLoading || !sel"
            :title="voiceLoading ? '读取中…' : '重新读取这个服务商的音色列表'"
            @click="refreshVoices"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 12a8.5 8.5 0 1 1-2.49-6.01"/><path d="M20.5 3.5V9h-5.5"/></svg>
          </button>
        </div>
        <div class="mps-list">
          <button
            v-for="p in shownProviders"
            :key="p.key"
            class="mps-item"
            :class="{ active: p.key === sel }"
            type="button"
            @click="pick(p.key)"
          >
            <span class="mps-logo" :style="{ background: p.color }">{{ p.initial }}</span>
            <span class="mps-name">{{ p.label }}</span>
            <span class="mps-mode" :class="p.mode" :title="p.mode === 'cloud' ? '云端：地址指向远程服务 / 云 API' : '本地：服务跑在本机或局域网'">{{ p.modeLabel }}</span>
            <span class="mps-on" :class="{ on: p.on }">{{ p.on ? 'ON' : 'OFF' }}</span>
            <span
              v-if="isCustomKey(p.key) && p.key !== 'custom'"
              class="mps-del"
              role="button"
              tabindex="-1"
              :title="'删除服务商「' + p.label + '」'"
              @click.stop="deleteProvider(p.key)"
            ><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 6l12 12M18 6L6 18"/></svg></span>
          </button>
          <div v-if="!shownProviders.length" class="empty">没有匹配的服务商</div>
        </div>
        <div class="mps-side-foot">
          <button class="btn mps-add" type="button" @click="openAdd">
            <span class="plus" aria-hidden="true">＋</span>
            <span>添加</span>
          </button>
        </div>
      </aside>

      <section v-if="cur.key" class="mps-main panel">
        <div class="mps-head">
          <span class="mps-logo big" :style="{ background: cur.color }">{{ cur.initial }}</span>
          <b class="mps-title">{{ cur.label }}</b>
          <span class="badge mute">{{ curVoiced.length }} 个音色</span>
          <span class="mps-mode" :class="providerMode(sel)">{{ providerModeLabel(sel) }}</span>
          <span class="grow"></span>
          <button v-if="!showsAddress" class="btn small" type="button" :disabled="testing" @click="testProvider">
            {{ testing ? '检测中…' : '检测' }}
          </button>
          <span class="mps-lbl">启用服务商</span>
          <label class="switch" title="打开 / 关闭这个服务商下的所有音色">
            <input :checked="curOn" type="checkbox" @change="toggleProvider(($event.target).checked)" /><span class="track"></span>
          </label>
          <!-- 用户自己加的服务商才给删（用户 2026-12：小图标放这儿，别在页面底部再占一个按钮） -->
          <button
            v-if="canDeleteProvider"
            class="icon-btn danger"
            type="button"
            :title="'删除服务商「' + cur.label + '」'"
            @click="deleteProvider()"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v6M14 11v6"/></svg>
          </button>
        </div>

        <!-- 平台名称：只有自定义服务商需要（左栏列表显示的名字，也存进后端 label） -->
        <div v-if="isCustom" class="mps-field">
          <div class="mps-field-head"><span class="lbl">平台名称</span></div>
          <input
            :value="customName"
            class="mps-input"
            type="text"
            placeholder="例如：公司内部 TTS 网关"
            @input="setCustomName(($event.target).value)"
          />
          <span class="mps-hint">只改左栏的显示名；接口地址 + 音色目录决定怎么合成、有哪些音色（和 Index TTS 一样）。</span>
        </div>

        <!-- 服务地址：这个引擎的默认地址。通道自己填了地址的以通道为准（点音色名展开改） -->
        <div v-if="showsAddress" class="mps-field">
          <div class="mps-field-head">
            <span class="lbl">服务地址</span>
          </div>
          <input
            :value="addrValue"
            class="mps-input mono"
            type="text"
            :placeholder="addrPreset || 'http://127.0.0.1:9880'"
            @input="setAddr(($event.target).value)"
          />
          <span v-if="isCustom" class="mps-hint">
            自定义服务商没有出厂地址：这里填完整的合成接口 URL（含 <span class="mono">/tts</span> 这类路径）；
            某条音色要连别的地址，点下面那条音色的名字展开，单独填，不影响这里。
          </span>
        </div>
        <div v-else class="mps-hint">{{ noAddressHint }}</div>

        <!-- 密钥：云端引擎各占一格（存在本机配置里，不经过任何第三方中转）。
             位置跟着「服务地址」走：地址下面紧接密钥，再往下才是模型名称 / 音色目录 -->
        <div v-if="keySpec" class="mps-field">
          <div class="mps-field-head">
            <span class="lbl">{{ keySpec.label }}</span>
            <span class="grow"></span>
            <button class="icon-btn" type="button" :title="showKey ? '隐藏' : '显示'" @click="showKey = !showKey">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/></svg>
            </button>
          </div>
          <input
            :value="keyValue"
            class="mps-input mono"
            :type="showKey ? 'text' : 'password'"
            :placeholder="keySpec.placeholder"
            :disabled="!!keySpec.disabled"
            autocomplete="off"
            @input="setKey(($event.target).value)"
          />
          <span class="mps-hint">{{ keySpec.hint }}</span>
        </div>

        <!-- 模型名称：云端网关都要填（就是请求体里的 model）。
             本地引擎的模型是目录里的文件，不走这一格 -->
        <div v-if="modelSpec" class="mps-field">
          <div class="mps-field-head"><span class="lbl">{{ modelSpec.label }}</span></div>
          <input
            :value="modelValue"
            class="mps-input mono"
            type="text"
            :placeholder="modelSpec.placeholder"
            spellcheck="false"
            :disabled="!!modelSpec.disabled"
            @input="setModel(($event.target).value)"
          />
          <span class="mps-hint">{{ modelSpec.hint || '合成请求里原样带给网关；填错了对方会报「模型不存在」，改完点右上角「检测」试一句。' }}</span>
        </div>

        <!-- 参考音色：零样本克隆，照着这段音频的音色 / 语调念（OpenAI 兼容网关的 prompt_audio_url） -->
        <div v-if="showsRef" class="mps-field">
          <div class="mps-field-head"><span class="lbl">参考音色</span></div>
          <input
            :value="refAudio"
            class="mps-input mono"
            type="text"
            placeholder="参考音频：https://example.com/voice.wav，或本机 wav 路径（留空 = 不用参考音色）"
            spellcheck="false"
            @input="setRef('prompt_audio_url', ($event.target).value)"
          />
          <input
            :value="refText"
            class="mps-input"
            type="text"
            style="margin-top: 6px"
            placeholder="参考文本：上面那段音频里说的话（可选，填了音色更像）"
            @input="setRef('prompt_text', ($event.target).value)"
          />
          <span class="mps-hint">
            填了参考音频，模型就照着它的音色 / 语调念（下面的「音色」是对方的预置音色 id，二选一即可）；
            本机 wav 会转成 data URI 一起发出去，单文件上限 10MB。
          </span>
        </div>

        <!-- 音色目录：这个服务商从哪个文件夹读音色。选好目录点「刷新」就列出目录里的音色，
             列表组头的上传按钮也把 wav 传到这里（用户 2026-12 要求） -->
        <div v-if="dirField" class="mps-field">
          <div class="mps-field-head">
            <span class="lbl">音色目录</span>
            <span class="grow"></span>
            <button class="icon-btn" type="button" title="选择文件夹" @click="chooseDir">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
            </button>
            <button class="btn small" type="button" :disabled="voiceLoading" @click="refreshDirVoices">
              {{ voiceLoading ? '刷新中…' : '刷新' }}
            </button>
          </div>
          <input
            :value="dirValue"
            class="mps-input mono"
            type="text"
            placeholder="例如：tts/moss_tts"
            @input="setDir(($event.target).value)"
          />
        </div>

        <!-- 音色：一行一个音色，已经成了通道的和还没成通道的都是同一份列表（同一服务商同时只开一个音色） -->
        <div class="mps-groups">
          <div v-for="g in voiceGroups" :key="g.name" class="mps-group">
            <div class="mps-group-head" :class="{ closed: isCollapsed(g.name) }" @click="toggleGroup(g.name)">
              <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>
              <b class="mps-group-name">{{ g.name }}</b>
              <span class="grow"></span>
              <!-- 录制声音：麦克风录一段参考音频，落进上面那格「音色目录」（用户 2026-12 要求每个服务商都能录） -->
              <button
                v-if="canRecord"
                class="icon-btn"
                type="button"
                :title="recordTitle"
                :disabled="uploading || cloudBusy || recStarting"
                @click.stop="openRecord"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3"/><path d="M8.5 21h7"/></svg>
              </button>
              <button
                v-if="canUpload"
                class="icon-btn"
                type="button"
                :title="uploadTitle"
                :disabled="uploading || cloudBusy"
                @click.stop="pickVoiceUpload"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/></svg>
              </button>
              <span class="mps-lbl">{{ g.rows.length }}</span>
              <button
                v-if="curStale.length"
                class="btn small"
                type="button"
                :title="'这些通道还没选音色（' + curStale.map((c) => c.name || serviceName(c.service)).join('、') + '），删掉不影响播报'"
                @click.stop="cleanStaleChannels"
              >清理 {{ curStale.length }} 条空音色</button>
            </div>
            <div v-if="!isCollapsed(g.name)" class="mps-rows">
              <div v-for="r in g.rows" :key="r.key" class="mps-row-wrap">
                <div class="mps-row" :class="{ off: !r.enabled }">
                  <span class="mps-logo small" :style="{ background: cur.color }">{{ cur.initial }}</span>
                  <span class="mps-row-model link" :title="r.title" @click="rowToggle(r)">
                    {{ r.label }}<span v-if="r.sub" class="mps-row-name"> · {{ r.sub }}</span>
                  </span>
                  <span v-if="r.channel && !r.enabled" class="badge mute no-dot">已停用</span>
                  <span class="grow"></span>
                  <button
                    class="icon-btn"
                    type="button"
                    :title="previewing === r.key ? '试听中…' : '试听「' + r.label + '」'"
                    :disabled="!!previewing"
                    @click="rowPreview(r)"
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M13 2L4.5 13.5H11l-1 8.5 9-11.5h-6.5z"/></svg>
                  </button>
                  <label class="switch small" :title="r.enabled ? '关掉这个音色' : '切到这个音色（同一个服务商同时只开一个，开它会把其它的关掉）'">
                    <input type="checkbox" :checked="r.enabled" @change="rowSwitch(r, ($event.target).checked)" /><span class="track"></span>
                  </label>
                </div>
                <!-- 这条音色自己的设置：点音色名就在行下面展开，不再弹窗（用户 2026-12 要求）。
                     这里只改「这一条」：输入框先落在草稿上，点「保存这个音色」才写进通道
                     （用户 2026-12：边打字边落盘会把这一行挪到列表末尾，看起来像新增了一条音色）。 -->
                <div v-if="r.channel && openRowKey === r.key && rowDraft" class="mps-row-edit">
                  <label class="mps-field">
                    <span class="mps-hint">音色名称（左栏和播报里显示的名字）</span>
                    <input
                      v-model="rowDraft.name"
                      class="mps-input"
                      type="text"
                      :disabled="rowSaving"
                      placeholder="例如：晓晓（女·温暖）"
                      @keydown.enter.prevent="saveRow"
                    />
                  </label>
                  <label class="mps-field">
                    <span class="mps-hint">音色 id（这个引擎 / 网关认的音色名，留空这条就不出声）</span>
                    <input
                      v-model="rowDraft.voice"
                      class="mps-input mono"
                      type="text"
                      :disabled="rowSaving"
                      :placeholder="defaultVoice(sel) || '例如 zf_xiaoxiao / Cherry'"
                      @keydown.enter.prevent="saveRow"
                    />
                  </label>
                  <label class="mps-field">
                    <span class="mps-hint">这条音色自己的接口地址（留空 = 用上面的服务地址）</span>
                    <input
                      v-model="rowDraft.url"
                      class="mps-input mono"
                      type="text"
                      :disabled="rowSaving"
                      :placeholder="addrPreset || '留空就用上面的服务地址'"
                      @keydown.enter.prevent="saveRow"
                    />
                  </label>
                  <div class="mps-row-edit-foot">
                    <button class="btn small danger" type="button" :disabled="rowSaving" @click="removeRow(r)">删除这个音色</button>
                    <!-- 就在「删除这个音色」右边：改了名称 / 音色 id（或地址）才能点，只更新这一条，不新增 -->
                    <button
                      class="btn small primary"
                      type="button"
                      :disabled="!rowDirty || rowSaving"
                      :title="rowDirty ? '把改过的内容存进这条音色（不会新增音色）' : '先改名称或音色 id，才能保存'"
                      @click="saveRow"
                    >{{ rowSaving ? '保存中…' : '保存这个音色' }}</button>
                    <span v-if="rowDirty" class="mps-hint">有改动还没保存</span>
                    <span class="grow"></span>
                    <button class="btn small" type="button" :disabled="rowSaving" @click="closeRow">收起</button>
                  </div>
                </div>
              </div>
              <div v-if="!g.rows.length" class="empty" style="padding: 10px">{{ g.empty }}</div>
            </div>
          </div>
        </div>

        <!-- 结果条：既写「谁念的 / 有没有降级」，也把刚合成的音频放出来（用户 2026-12 要求） -->
        <div v-if="testOut" class="mps-test" :class="{ bad: testBad }">
          <span class="mps-test-text">{{ testOut }}</span>
          <span class="grow"></span>
          <audio v-if="testAudio" class="mps-audio" :src="testAudio" controls preload="none"></audio>
          <a v-if="testAudio" class="btn small" :href="testAudio" :download="testFile || '试听.wav'">下载</a>
        </div>
        <div class="mps-foot">
          <span class="mps-hint">{{ statusText }}</span>
          <span class="grow"></span>
          <button class="btn small" type="button" :disabled="voiceLoading" @click="refreshVoices">
            {{ voiceLoading ? '刷新中…' : '刷新状态' }}
          </button>
        </div>
      </section>
      <section v-else class="mps-main panel">
        <span class="panel-title">服务商</span>
        <div class="hint">配置还在加载……</div>
      </section>
    </div>

    <!-- 添加服务商：从引擎预设里挑一个，建一条它的音色通道（地址/密钥跟随上面那块配置） -->
    <div v-if="addOpen" class="mps-add-mask">
      <div class="mps-add-dialog panel">
        <div class="mps-add-head">
          <b>添加服务商</b>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="关闭" @click="addOpen = false">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
          </button>
        </div>
        <div class="field row">
          <span class="lbl">服务商</span>
          <input
            v-model="addServiceText"
            class="mps-input"
            type="text"
            placeholder="例如：Edge TTS / ChatTTS / 自定义名称"
            @change="syncAddService"
            @keydown.enter.prevent="syncAddService"
          />
        </div>
        <!-- 服务地址 + 运行方式：地址就是普通输入框，不预填任何默认地址 -->
        <div class="field row">
          <span class="lbl">服务地址</span>
          <input v-model="addAddr" class="mps-input mono" type="text" placeholder="服务地址，例如 http://127.0.0.1:9880/tts" />
        </div>
        <!-- 运行方式：不管填的是已知平台名还是自定义名字都显示（用户 2026-12：
             之前一填自定义名字这一行就被藏起来，选好的云端加完又变成本地） -->
        <div class="field row">
          <span class="lbl">运行方式</span>
          <select v-model="addMode" class="mps-input">
            <option value="local">本地（服务跑在本机或局域网）</option>
            <option value="cloud">云端（远程 API / 云算力）</option>
          </select>
        </div>
        <span class="mps-hint">{{ addHint }}</span>
        <div class="mps-add-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" @click="addOpen = false">取消</button>
          <button class="btn small primary" type="button" :disabled="!String(addServiceText || '').trim()" @click="confirmAdd">确定添加</button>
        </div>
      </div>
    </div>

    <!-- 硅基流动上传音色：本机 wav 只是素材，云端还要「音色名 + 这段录音说的话」才肯复刻 -->
    <div v-if="cloudOpen" class="mps-add-mask">
      <div class="mps-add-dialog mps-cloud-dlg panel">
        <div class="mps-add-head">
          <b>上传音色到硅基流动</b>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="关闭" @click="closeCloudUpload">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
          </button>
        </div>
        <span class="mps-hint">
          硅基流动合成时读不到本机文件，所以这一步会把 wav 传到云端换一个复刻音色；
          传成功后它会自动出现在下面的音色列表里，选中就能用。
        </span>
        <div class="field row">
          <span class="lbl">文件</span>
          <input class="mps-input mono" type="text" :value="cloudFile ? cloudFile.name : ''" readonly />
        </div>
        <div class="field row">
          <span class="lbl">音色名称</span>
          <input
            ref="cloudNameEl"
            v-model="cloudName"
            class="mps-input"
            type="text"
            placeholder="默认取文件名，例如：老王"
          />
        </div>
        <div class="field row">
          <span class="lbl">录音里说的话</span>
          <input
            v-model="cloudText"
            class="mps-input"
            type="text"
            placeholder="把这段录音逐字打一遍（云端必填，用它对齐音色）"
            @keydown.enter.prevent="confirmCloudUpload"
          />
        </div>
        <span class="mps-hint">名字重了云端会自动加后缀；同一个 wav 传两次会得到两个音色。</span>
        <div class="mps-add-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" :disabled="cloudBusy" @click="closeCloudUpload">取消</button>
          <button
            class="btn small primary"
            type="button"
            :disabled="cloudBusy || !String(cloudText || '').trim()"
            @click="confirmCloudUpload"
          >{{ cloudBusy ? '上传中…' : '上传到云端' }}</button>
        </div>
      </div>
    </div>

    <!-- 录制音色：麦克风录一段参考音频 → 先试听 / 重录，满意再存进这个服务商的「音色目录」 -->
    <div v-if="recOpen" class="mps-add-mask">
      <div class="mps-add-dialog mps-rec-dlg panel">
        <div class="mps-add-head">
          <b>录制声音 · {{ serviceName(sel) }}</b>
          <span class="grow"></span>
          <button class="icon-btn" type="button" title="关闭" @click="closeRecord">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>
          </button>
        </div>
        <span class="mps-hint">
          对着麦克风念 5~15 秒：环境要安静、正常语速、别叠背景音乐。录完先「试听」，不满意就「重录」，
          满意再「保存」——wav 会落进这个服务商的「音色目录」，刷新后就能在下面选中它当克隆音色。
          <template v-if="recDeviceName">当前麦克风：{{ recDeviceName }}（在「系统设置 › 音频设备」里换）。</template>
        </span>
        <div class="mps-rec-bar" :class="{ on: rec.recording, done: recPending }">
          <span class="mps-rec-dot"></span>
          <b class="mps-rec-time">{{ recTimeText }}</b>
          <span class="mps-rec-state">{{ recStateText }}</span>
          <span class="grow"></span>
          <span class="mps-rec-meter" :title="'电平 ' + recLevelText"><i :style="{ width: recLevelPct + '%' }"></i></span>
          <span class="mps-rec-db">{{ recLevelText }}</span>
        </div>
        <div class="field row">
          <span class="lbl">保存为</span>
          <input
            v-model="recName"
            class="mps-input mono"
            type="text"
            :disabled="recSaving || !recPending"
            placeholder="留空 = 按时间自动命名（录音音色-20261209-2033）"
          />
        </div>
        <div v-if="recPreviewUrl" class="mps-rec-play">
          <audio ref="recAudioEl" :src="recPreviewUrl" controls preload="none"></audio>
          <span class="mps-hint">这段还没保存：试听一下，不满意「重录」，满意再「保存」。</span>
        </div>
        <span v-if="recError" class="mps-rec-err">{{ recError }}</span>
        <div class="mps-add-foot">
          <span class="mps-hint">{{ recFootHint }}</span>
          <span class="grow"></span>
          <button class="btn small" type="button" :disabled="recSaving" @click="closeRecord">取消</button>
          <button
            v-if="rec.recording"
            class="btn small primary"
            type="button"
            @click="stopRecord"
          >停止</button>
          <template v-else-if="recPending">
            <button class="btn small" type="button" :disabled="recSaving || recStarting" @click="previewRecord">试听</button>
            <button class="btn small" type="button" :disabled="recSaving || recStarting" @click="restartRecord">重录</button>
            <button class="btn small primary" type="button" :disabled="recSaving" @click="saveRecord">{{ recSaving ? '保存中…' : '保存' }}</button>
          </template>
          <button
            v-else
            class="btn small primary"
            type="button"
            :disabled="recStarting || recSaving"
            @click="startRecord"
          >{{ recStarting ? '正在打开麦克风…' : '开始录制' }}</button>
        </div>
      </div>
    </div>

        <!-- 上传音色用的隐藏文件框：点组头的上传按钮时打开 -->
    <input ref="uploadEl" type="file" accept=".wav,audio/wav" style="display: none" @change="onUploadVoice" />
  </div>
</template>

<script setup>
/* 克隆管理（声音克隆）：布局照「模型设置」——上面两块全局项，下面左「服务商」列表 + 右「服务商配置」。
 *
 * 数据模型没变：一条 TTS 通道（state.cfg.tts.channels[i]）= 引擎 + 可选地址 + 音色，
 * 这里把「通道表」换成按引擎分组的音色行：
 *   - 左侧一个引擎 = 一个服务商，ON/OFF = 该引擎下有没有启用的通道；
 *   - 右侧一行音色（音色通道和可选音色是同一份列表）：打开一个还没成通道的音色就新建一条通道；
 *   - **同一服务商同时只开一个音色**，开一个就把同引擎的其它通道停用（用户 2026-12 要求），
 *     所以「并行合成」只发生在不同服务商之间。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from '../lib/http';
import { editConfigQuiet, flushSave, modal, saveNow as saveConfigNow, saveState, state, toast } from '../lib/store.js';
import { useTtsVoiceTools } from '../lib/tts-voice-tools.js';

/* 不在左栏露脸的引擎：voxcpm2 只能在配置文件里用（界面已不提供它的入口）；
 * custom 是出厂那条「自定义服务」——用户要求它不预先占一行，
 * 改成点「＋ 添加 → 自定义服务商」自己填名称和地址，加了才出现在左栏
 * （下面 providers 仍会把「已经有通道指着它」的引擎补回来，老配置不会丢）。 */
const HIDDEN_SERVICES = ['voxcpm2', 'custom'];
/* TTS_SERVICES 里没有、但后端确实支持的云端引擎（跟 settings.meta.services 合并显示）。 */
const CLOUD_SERVICES = { index_tts_cloud: 'Index TTS 云端', aliyun: '阿里语音', openai_tts: 'OpenAI 兼容云端', siliconflow_tts: '硅基流动' };
/* 出厂就算「云端」的引擎：本地/云端徽标的默认值（阿里、Index TTS 云端、OpenAI 兼容云端） */
const CLOUD_ENGINES = ['index_tts_cloud', 'aliyun', 'openai_tts', 'siliconflow_tts'];

/* ── 本地 / 云端（用户 2026-12 要求：左栏加一列显示它是云端还是本地） ──
 * 内置引擎按 CLOUD_SERVICES 判（阿里、Index TTS 云端是云端的），自定义服务商看它自己存的方式。
 * 存的地方就是 tts.services[key].mode（'local' | 'cloud'），老配置没有这个键时按引擎默认算，
 * 不写迁移。它只是「这条服务商跑在哪」的标记 + 新建音色通道时的默认值，连不连得上由服务地址决定。 */
function providerMode(key) {
  /* 用户 2026-12 要求：自定义服务商的本地/云端跟着「添加服务商」里选的那一项走，
   * 不再一律按本地算（之前选了云端、加完左栏也显示本地）。右栏仍不提供这个选项。 */
  const box = engineBox(key, false);
  const saved = String((box && box.mode) || '').toLowerCase();
  if (saved === 'cloud' || saved === 'local') return saved;
  if (isCustomKey(key)) return 'local';
  return CLOUD_ENGINES.indexOf(key) >= 0 ? 'cloud' : 'local';
}
function providerModeLabel(key) {
  return providerMode(key) === 'cloud' ? '云端' : '本地';
}
/* 没有可填服务地址的引擎：只剩 Edge（微软 Edge TTS 直连云端，地址不对外开放，参数也用系统内置的）。
 * 用户 2026-12 要求「除 Edge 外所有服务商布局一样」：Index TTS 云端（api_url 指向云算力隧道）、
 * 阿里 / OpenAI 兼容 也都统一显示服务地址那一格。 */
const NO_ADDRESS_SERVICES = ['edge_tts'];
/* 需要填密钥的引擎（都存在 conf.extra.api_key）
 * - 阿里语音：留空读环境变量 DASHSCOPE_API_KEY
 * - OpenAI 兼容云端：留空读环境变量 OPENAI_TTS_API_KEY
 * - Index TTS 云端：鉴权在隧道服务端，这一格只为「布局一致」占位（disabled，不落盘）
 */
const KEY_SPECS = {
  aliyun: {
    label: 'API Key', placeholder: 'sk-…',
    hint: '只用于阿里语音合成；留空则读环境变量 DASHSCOPE_API_KEY。',
  },
  openai_tts: {
    label: 'API Key', placeholder: 'sk-…',
    hint: '这家网关的密钥，只存在本机配置里；留空则读环境变量 OPENAI_TTS_API_KEY。',
  },
  siliconflow_tts: {
    label: 'API Key', placeholder: 'sk-…（SiliconFlow 控制台 → API 密钥）',
    hint: '只用于硅基流动合成，存在本机配置里；留空则读环境变量 SILICONFLOW_API_KEY。',
  },
  index_tts_cloud: {
    label: 'API Key', placeholder: '这个引擎不用填（走云算力 SSH 隧道）', disabled: true,
    hint: 'Index TTS 云端是把服务跑在你自己的云算力上、客户端走 SSH 隧道过去，鉴权在服务端；这一格只是跟别家布局一致。',
  },
};
/* 自定义的「云端」服务商（用户 2026-12 要求：添加时选了云端的自定义服务，
 * 服务地址下面要有「私钥」「模型名称」两格）。
 * 以前自定义服务商的鉴权只能在「请求头」里手写一行 Authorization，那套字段现在界面上没有了，
 * 所以这两格是真的要能用的：后端 CustomTTS 会把私钥拼成 Authorization: Bearer，把模型名放进请求体 model。 */
const CUSTOM_CLOUD_KEY_SPEC = {
  label: '私钥', placeholder: 'sk-…（这台云端服务给的 key）',
  hint: '合成时按 Authorization: Bearer <私钥> 发出去；只存在本机配置里，默认严格按这一种形状发，对方要别的请求头得另配。',
};
const CUSTOM_CLOUD_MODEL_SPEC = {
  label: '模型名称', placeholder: '例如 cosyvoice-v1（看对方文档）',
  hint: '合成请求里带上 model 字段；对方不认模型就留空，填错会报「模型不存在」。',
};

/* 「模型名称」这一格：云端网关几乎都要填（本地引擎的模型在目录里选，不走这里） */
const MODEL_SPECS = {
  aliyun: { label: '模型名称', placeholder: '留空用 qwen-audio-3.0-tts-flash' },
  openai_tts: { label: '模型名称', placeholder: '例如 Step-Audio-TTS-3B' },
  siliconflow_tts: { label: '模型名称', placeholder: '留空用 FunAudioLLM/CosyVoice2-0.5B' },
  index_tts_cloud: { label: '模型名称', placeholder: '这个引擎不用填（服务端决定）', disabled: true },
};
/* 左栏小圆标：跟模型设置的平台 logo 一个套路，用首字母 + 品牌色 */
const VISUAL = {
  edge_tts: { initial: 'E', color: '#0078d4' },
  aliyun: { initial: 'A', color: '#ff6a00' },
  chattts: { initial: 'C', color: '#ec4899' },
  moss_tts: { initial: 'M', color: '#f59e0b' },
  index_tts: { initial: 'I', color: '#7c3aed' },
  index_tts_cloud: { initial: '云', color: '#6366f1' },
  gpt_sovits: { initial: 'S', color: '#10b981' },
  kokoro: { initial: 'K', color: '#14b8a6' },
  siliconflow_tts: { initial: '硅', color: '#0ea5e9' },
  custom: { initial: '＋', color: '#64748b' },
};

const tts = computed(() => (state.cfg && state.cfg.tts) || null);
const channels = computed(() => {
  const box = state.cfg && state.cfg.tts;
  return box && Array.isArray(box.channels) ? box.channels : [];
});

/* 用户自己加的服务商（键形如 custom_ab12cd，跟后端 settings.is_custom_service 同口径） */
function isCustomKey(key) {
  return String(key || '').indexOf('custom') === 0;
}

function serviceDict() {
  return Object.assign({}, (state.meta && state.meta.services) || {}, CLOUD_SERVICES);
}
/* 自定义服务商的显示名来自它自己的 extra.name（后端 meta 也用这个做 label），
 * 这里先读配置：刚添加完 meta 还没重新下发，读 meta 会显示成键名。 */
function serviceName(key) {
  if (isCustomKey(key)) {
    const box = engineBox(key, false);
    const named = String(((box && box.extra) || {}).name || '').trim();
    if (named) return named;
    return serviceDict()[key] || '自定义服务';
  }
  return serviceDict()[key] || key || '-';
}
function visualOf(key) {
  return VISUAL[key] || { initial: String(serviceName(key) || '?').slice(0, 1), color: '#64748b' };
}

/* ── 左栏服务商列表 ─────────────────────────────────────────── */
const sel = ref('');
const search = ref('');

function curChannelsOf(key) {
  return channels.value.filter((ch) => String(ch.service || '') === key);
}
function isOn(key) {
  return channels.value.some((ch) => String(ch.service || '') === key && ch.enabled !== false && String(ch.voice || '').trim());
}

const providers = computed(() => {
  const dict = serviceDict();
  const keys = Object.keys(dict).filter((k) => HIDDEN_SERVICES.indexOf(k) < 0);
  /* 配置里还留着通道、但不在这份引擎清单里的老通道也要能看见，否则音色会「消失」 */
  channels.value.forEach((ch) => {
    const key = String(ch.service || '');
    if (key && keys.indexOf(key) < 0) keys.push(key);
  });
  /* 用户自己加的服务商：还没建成任何音色（网关没列音色、或音色 id 待手填）也要在左栏留着，
   * 不然「＋ 添加」之后那一行会像没加上一样消失。出厂那条 custom 不算。 */
  const confs = (tts.value && tts.value.services) || {};
  Object.keys(confs).forEach((key) => {
    if (!isCustomKey(key) || key === 'custom') return;
    const named = String(((confs[key] || {}).extra || {}).name || '').trim();
    if (!named) return;
    if (keys.indexOf(key) < 0) keys.push(key);
  });
  return keys.map((key) => {
    const v = visualOf(key);
    /* 名字走 serviceName：自定义服务商读它自己的 extra.name，刚加完还没保存也能显示平台名称 */
    return { key, label: serviceName(key), initial: v.initial, color: v.color, on: isOn(key), mode: providerMode(key), modeLabel: providerModeLabel(key) };
  });
});

const shownProviders = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return providers.value;
  return providers.value.filter((p) => p.label.toLowerCase().indexOf(q) >= 0 || p.key.toLowerCase().indexOf(q) >= 0);
});

const cur = computed(() => {
  const hit = providers.value.find((p) => p.key === sel.value);
  if (hit) return hit;
  return { key: '', label: '', initial: '', color: '#64748b' };
});
const curChannels = computed(() => curChannelsOf(sel.value));
const curOn = computed(() => isOn(sel.value));

/* 通道的「音色」可能是空串（老版本「添加服务」只建了壳、没选音色）。这类通道在「音色」列表里
 * 只能显示成「服务默认音色」，混在真音色里看着像凭空多出来的几条通道，所以不把它们当音色行显示：
 * 计数、「生效中」、试听、开关都只看有音色的通道，剩下的空壳用组头的「清理」一次删掉。 */
const voiceOf = (ch) => String((ch && ch.voice) || '').trim();
const curVoiced = computed(() => curChannels.value.filter((ch) => voiceOf(ch)));
const curStale = computed(() => curChannels.value.filter((ch) => !voiceOf(ch)));

/* 通道名不叫「服务 1 / 服务 2」——那是老版「添加服务」留下的编号，用户 2026-12 说「没有服务的概念」。
 * 老配置里这类自动名字在这里一次性改成服务商名（用户起过真名的通道不动），改完顺手存一次。 */
const LEGACY_CHANNEL_NAME = /^服务\s*\d*$/;
function renameLegacyChannels() {
  let changed = false;
  channels.value.forEach((ch) => {
    if (!voiceOf(ch)) return; /* 还没选音色的空壳不改名，它们只在「清理」提示里出现 */
    const name = String(ch.name || '').trim();
    if (name && !LEGACY_CHANNEL_NAME.test(name)) return;
    const label = serviceName(ch.service);
    if (!label || label === '-' || label === name) return;
    ch.name = label;
    changed = true;
  });
  if (changed) saveNow();
}

const showKey = ref(false);
/* 自定义服务商按它自己存的运行方式决定要不要这两格：云端才要密钥和模型，本地接口通常不要 */
const customCloud = computed(() => !!sel.value && isCustomKey(sel.value) && providerMode(sel.value) === 'cloud');
const keySpec = computed(() => KEY_SPECS[sel.value] || (customCloud.value ? CUSTOM_CLOUD_KEY_SPEC : null));

function pick(key) {
  sel.value = key;
  showKey.value = false;
  showTest(null);
}

/* ── 引擎级配置（tts.services[<引擎>]） ───────────────────────── */
function engineBox(key, create) {
  const box = state.cfg && state.cfg.tts;
  if (!box || !key) return null;
  const map = box.services || {};
  if (map[key]) return map[key];
  if (!create) return null;
  if (!box.services) box.services = {};
  box.services[key] = {};
  return box.services[key];
}

/* 地址字段名跟后端引擎对齐：阿里语音（DashScope）、Index TTS（本地 7880 / 云算力）读的都是 api_url，
 * 其余本地引擎是 server_url。写错字段会导致「填了地址还是连出厂默认」 */
const API_URL_SERVICES = ['aliyun', 'index_tts', 'index_tts_cloud'];
const addrField = computed(() => (API_URL_SERVICES.indexOf(sel.value) >= 0 ? 'api_url' : 'server_url'));
const showsAddress = computed(() => !!sel.value && NO_ADDRESS_SERVICES.indexOf(sel.value) < 0);
const addrPreset = computed(() => String(((state.meta && state.meta.serviceUrls) || {})[sel.value] || ''));
const addrValue = computed(() => {
  const box = engineBox(sel.value, false);
  return box ? String(box[addrField.value] || '') : '';
});
function setAddr(raw) {
  const box = engineBox(sel.value, true);
  if (box) box[addrField.value] = String(raw || '').trim();
}
/* 自定义服务商：平台名称存在 extra.name（后端 meta.services 也用它当 label） */
const isCustom = computed(() => isCustomKey(sel.value));
const customName = computed(() => {
  const box = engineBox(sel.value, false);
  return String(((box && box.extra) || {}).name || '');
});
function setCustomName(raw) {
  const box = engineBox(sel.value, true);
  if (!box) return;
  if (!box.extra || typeof box.extra !== 'object') box.extra = {};
  box.extra.name = String(raw || '').trim();
}

const modelSpec = computed(() => MODEL_SPECS[sel.value] || (customCloud.value ? CUSTOM_CLOUD_MODEL_SPEC : null));
const modelValue = computed(() => {
  const box = engineBox(sel.value, false);
  const extra = (box && box.extra) || {};
  return String(extra.model || '');
});
function setModel(raw) {
  const box = engineBox(sel.value, true);
  if (!box) return;
  if (!box.extra || typeof box.extra !== 'object') box.extra = {};
  box.extra.model = String(raw || '').trim();
}

/* ── 参考音色（OpenAI 兼容云端） ───────────────────────────────
 * 零样本克隆：prompt_audio_url 是「照着这段音频的音色/语调念」，prompt_text 是那段音频里说的话。
 * 参考音频可以填外链，也可以填本机 wav 路径（引擎会转成 data URI 一起发出去）。 */
const REF_SERVICES = ['openai_tts'];
const showsRef = computed(() => REF_SERVICES.indexOf(sel.value) >= 0);
const refAudio = computed(() => {
  const extra = (engineBox(sel.value, false) || {}).extra || {};
  return String(extra.prompt_audio_url || '');
});
const refText = computed(() => {
  const extra = (engineBox(sel.value, false) || {}).extra || {};
  return String(extra.prompt_text || '');
});
function setRef(field, raw) {
  const box = engineBox(sel.value, true);
  if (!box) return;
  if (!box.extra || typeof box.extra !== 'object') box.extra = {};
  box.extra[field] = String(raw || '').trim();
}

const keyValue = computed(() => {
  const box = engineBox(sel.value, false);
  const extra = (box && box.extra) || {};
  return String(extra.api_key || '');
});
function setKey(raw) {
  const box = engineBox(sel.value, true);
  if (!box) return;
  if (!box.extra || typeof box.extra !== 'object') box.extra = {};
  box.extra.api_key = String(raw || '').trim();
}

const noAddressHint = computed(() => {
  if (sel.value === 'edge_tts') return '微软 Edge TTS 直连云端，没有服务地址：音色用系统内置的，其它参数点音色名展开改。';
  return '这个服务商不需要服务地址。';
});

/* ── 音色目录（这个引擎放音色文件的字段） ───────────────────────
 * 跟后端 voice_assets.VOICE_DIR_FIELDS / settings._default_services 的默认值对齐：
 * ChatTTS / IndexTTS 是 voice_directory，MOSS 是 reference_audio_dir，GPT-SoVITS 是 model_directory。
 * 有这一格的引擎，面板里能选目录 + 刷新列出目录里的音色，组头还能上传 wav（用户 2026-12 要求）。 */
const VOICE_DIR_FIELD = {
  chattts: 'voice_directory',
  moss_tts: 'reference_audio_dir',
  gpt_sovits: 'model_directory',
};
/* 用户 2026-12 要求：**除 Edge TTS 外，所有服务商布局一样**，都要有「音色目录 + 刷新 + 上传 wav」。
 * 没单独指定的统一写 voice_directory（后端 voice_assets.VOICE_DIR_FIELDS 认这三个字段，
 * list_dirs 对任何服务都生效）。
 * 自定义服务商同样显示「音色目录」：2026-12 用户要求自定义本地服务像 Index TTS 一样，
 * 选目录 + 刷新 + 上传 wav，不再填请求方法/字段名/请求头那一堆。 */
const dirField = computed(() => {
  const key = sel.value;
  if (!key || key === 'edge_tts') return '';
  // 自定义服务商也走「音色目录」：和 Index TTS 一样选目录、刷新、上传 wav；
  // 后端 voice_assets/_scan_voice_files 认 voice_directory，CustomTTS 把文件名当音色 id 发出去。
  return VOICE_DIR_FIELD[key] || 'voice_directory';
});
const dirValue = computed(() => {
  const box = engineBox(sel.value, false);
  return dirField.value && box ? String(box[dirField.value] || '') : '';
});
function setDir(raw) {
  if (!dirField.value) return;
  const box = engineBox(sel.value, true);
  if (box) box[dirField.value] = String(raw || '').trim();
}

/* ── 自定义服务商的请求参数（原先在音色弹窗里，弹窗取消后挪到服务商级） ─────────
 * 存的就是 services[key].extra 里的 7 个字段（后端 CustomTTS 直接读它们），
 * 所以改一处 = 这家网关下所有音色一起变。 */
const CUSTOM_EXTRA_DEFAULTS = {
  method: 'POST',
  body_type: 'json',
  text_field: 'text',
  voice_field: 'voice',
  params: '',
  headers: '',
  voice_list: '',
};

/* 选文件夹：走 Electron 外壳的原生目录对话框（preload 暴露的 selectDirectory）。
 * 浏览器里没有这个能力，直接提示手填，别假装能选。 */
async function chooseDir() {
  const pick = window.electronAPI && window.electronAPI.selectDirectory;
  if (typeof pick !== 'function') {
    toast('当前环境不能选文件夹，请直接填写目录路径', 'warn');
    return;
  }
  let dir = '';
  try {
    dir = (await pick()) || '';
  } catch (e) {
    toast('打开文件夹选择框失败：' + (e && e.message ? e.message : e), 'err');
    return;
  }
  if (!dir) return;
  setDir(dir);
  toast('已选择目录：' + dir + '（点「刷新」列出里面的音色）', 'ok');
}

/* 改完目录先落盘再拉列表：后端按保存过的配置扫目录，不 flushSave 会一直看到旧目录 */
async function refreshDirVoices() {
  if (!sel.value) return;
  await saveNow();
  await loadVoices(sel.value);
  toast('音色列表已刷新', 'ok');
}

const {
  uploadEl, uploading, cloudOpen, cloudBusy, cloudFile, cloudName, cloudText, cloudNameEl,
  NO_UPLOAD_SERVICES, canUpload, pickVoiceUpload, uploadTitle, closeCloudUpload, confirmCloudUpload, onUploadVoice, recOpen,
  recStarting, recSaving, recName, recError, recPreviewUrl, recAudioEl, emptyRec, rec,
  canRecord, recordTitle, recDeviceName, recTimeText, recLevelPct, recLevelText, recPending, recStateText,
  recFootHint, stopRecPoll, startRecPoll, resetRecord, openRecord, startRecord, stopRecord, previewRecord,
  restartRecord, saveRecord, handRecordToCloud, closeRecord,
} = useTtsVoiceTools({ sel, dirValue, saveNow, loadVoices, toast, api });

/* ── 音色列表（GET /voices?service=引擎） ─────────────────────── */
const voices = ref({});
const voiceLoading = ref(false);

async function loadVoices(key) {
  if (!key) return;
  voiceLoading.value = true;
  try {
    const r = await api('GET', '/voices?service=' + encodeURIComponent(key));
    const list = Array.isArray(r && r.voices) ? r.voices : [];
    voices.value = Object.assign({}, voices.value, { [key]: list });
  } catch (err) {
    voices.value = Object.assign({}, voices.value, { [key]: [] });
    showTest(false, '读音色列表失败：' + err.message);
  } finally {
    voiceLoading.value = false;
  }
}

async function refreshVoices() {
  if (!sel.value) return;
  await loadVoices(sel.value);
  toast('音色列表已刷新', 'ok');
}
/* 哪一条音色在行下面展开了设置（'ch:' + 通道 id）；换服务商 / 删除后清空。 */
const openRowKey = ref('');
/* ── 行内编辑：草稿 + 「保存这个音色」 ───────────────────────────
 * 用户 2026-12：以前三个输入框边打字边写 channels，音色 id 一变，这一行立刻不再匹配原来那个
 * 音色候选，列表把它当「目录里没有的通道」挪到末尾，看着就像**新增了一条音色**（原来那条还留在
 * 原位）。现在输入只落在这份草稿里，点「保存这个音色」才写回那一条通道（同一个 id，不新建），
 * 并且只有改过名称 / 音色 id / 地址之后按钮才可点。 */
const rowDraft = ref(null);
const rowBase = ref(null);
const rowSaving = ref(false);
/* 通道的行 key：跟 voiceGroups 里的 rowOf 保持一致（优先用通道自己的 id）。 */
function chKeyOf(ch) {
  const id = String((ch && ch.id) || '');
  return 'ch:' + (id || voiceOf(ch));
}
function beginRowDraft(ch) {
  if (!ch) { rowDraft.value = null; rowBase.value = null; return; }
  const snap = {
    name: String(ch.name || ''),
    voice: String(ch.voice || ''),
    url: String(ch.url || ''),
  };
  rowDraft.value = Object.assign({}, snap);
  rowBase.value = snap;
}
const rowDirty = computed(() => {
  const d = rowDraft.value;
  const b = rowBase.value;
  if (!d || !b) return false;
  return d.name !== b.name || d.voice !== b.voice || d.url !== b.url;
});
/* 收起：没保存的改动直接丢掉（输入框里的值回到这条音色原来的样子）。 */
function closeRow() {
  if (rowSaving.value) return;
  if (rowDirty.value) toast('还没保存：这条音色保持原样', 'warn');
  openRowKey.value = '';
  rowDraft.value = null;
  rowBase.value = null;
}
/* 关掉展开区 + 丢掉草稿：换服务商 / 删通道 / 加新通道时用。 */
function resetRowEditor() {
  openRowKey.value = '';
  rowDraft.value = null;
  rowBase.value = null;
}
/* 保存：写回**这一条通道**（不新建、不改服务商配置），然后只发一次 PUT。 */
async function saveRow() {
  const d = rowDraft.value;
  if (!d || !rowDirty.value || rowSaving.value) return;
  const ch = channels.value.find((c) => chKeyOf(c) === openRowKey.value) || null;
  if (!ch) {
    toast('这条音色已经不在了，点「刷新状态」后再改', 'warn');
    openRowKey.value = '';
    rowDraft.value = null;
    rowBase.value = null;
    return;
  }
  const name = String(d.name == null ? '' : d.name).trim();
  const voice = String(d.voice == null ? '' : d.voice).trim();
  const url = String(d.url == null ? '' : d.url).trim();
  const before = String(ch.voice || '').trim();
  rowSaving.value = true;
  ch.name = name;
  ch.voice = voice;
  ch.url = url;
  /* 改了音色 id：记住「原来那一行」，保存后这一行还在原位显示，
   * 旧音色不再单独占一行（见 voiceGroups 的 anchored）。 */
  if (before && voice && before !== voice) rememberRowOrigin(ch, before);
  try {
    /* 等一拍：深监听先把「有改动」排进防抖队列，saveConfigNow 再清掉计时器立刻落盘，
       这样不会出现「PUT 已经发了、700ms 后又补发一次」和「刚保存就提示没保存成功」。 */
    await nextTick();
    await saveConfigNow();
    rowBase.value = { name, voice, url };
    if (rowDraft.value) rowDraft.value = { name, voice, url };
    if (saveState.dirty) toast('这条音色还没保存成功，稍后会自动重试', 'warn');
    else toast('已保存音色「' + (name || voice || serviceName(ch.service)) + '」', 'ok');
    if (!voice) toast('音色 id 是空的：这条播报时不会出声', 'warn');
  } finally {
    rowSaving.value = false;
  }
  /* 老配置的通道可能没有 id（行 key 用音色 id 拼）：保存后把展开状态挪到新的 key 上 */
  if (chKeyOf(ch) !== openRowKey.value) openRowKey.value = chKeyOf(ch);
}
/* 改过音色 id 的通道：{ 行 key: 改之前的音色 id }。关掉页面就忘了（重载后按目录真实内容重排）。 */
const rowOrigin = ref({});
function rememberRowOrigin(ch, beforeVoice) {
  const key = chKeyOf(ch);
  if (!key || !beforeVoice) return;
  rowOrigin.value = Object.assign({}, rowOrigin.value, { [key]: beforeVoice });
}
/* 折叠的组名（组头点一下收起，展开状态不落盘：刷新后默认全展开） */
const collapsed = ref([]);
function isCollapsed(name) { return collapsed.value.indexOf(name) >= 0; }
function toggleGroup(name) {
  const list = collapsed.value.slice();
  const at = list.indexOf(name);
  if (at >= 0) list.splice(at, 1);
  else list.push(name);
  collapsed.value = list;
}

/* 试听 / 检测的结果条（成功绿、失败红）；null 表示清空。
 * 除了文字，还带上刚合成的音频地址：用户要在这里直接听到「这条音色合成出来是什么样」，
 * 并看清实际是谁念的、有没有降级成 Edge TTS。 */
const testOut = ref('');
const testBad = ref(false);
const testAudio = ref('');
const testFile = ref('');
function showTest(ok, msg, audio, file) {
  if (ok === null || ok === undefined) {
    testOut.value = '';
    testAudio.value = '';
    testFile.value = '';
    testBad.value = ok === false;
    return;
  }
  testOut.value = String(msg || (ok ? '成功' : '失败'));
  testAudio.value = String(audio || '');
  testFile.value = String(file || '');
  testBad.value = !ok;
}

/* ── 这个服务商的音色候选（可建通道的 id） ───────────────────────
 * 来源就三处：后端 /voices 给的那份（本地引擎按音色目录 + 内置、云端按网关目录 + 内置）、
 * 自定义服务商自己填的 extra.voice_list、以及配置里已经记着的 voice（换了服务商也别忘了它）。 */
function voiceCandidates(key) {
  const out = [];
  const seen = {};
  const push = (id, name) => {
    const vid = String(id == null ? '' : id).trim();
    if (!vid || seen[vid]) return;
    seen[vid] = true;
    out.push({ id: vid, name: String(name == null ? '' : name).trim() || vid });
  };
  const list = voices.value[key];
  if (Array.isArray(list)) list.forEach((v) => push(v && v.id, v && v.name));
  const box = engineBox(key, false) || {};
  const extra = box.extra || {};
  if (isCustomKey(key)) String(extra.voice_list || '').split(/[,，;；\s]+/).forEach((id) => push(id, id));
  push(box.voice, box.voice);
  return out;
}
function defaultVoice(key) {
  const list = voices.value[key];
  if (Array.isArray(list) && list.length) return String(list[0].id || '');
  const box = engineBox(key, false);
  return String((box && box.voice) || '');
}

/* ── 音色列表：按「音色目录 / 网关」给的顺序排，开关切换不改变行位置 ───────
 * 用户 2026-12：**点开启以后这一行会跳到上面去**（以前「已建通道的音色在前」，一开就重新排序），
 * 现在改成候选顺序优先——开关只改行内容，不挪位置；目录里已经删掉、只剩通道的音色追加在末尾。
 * 同一份列表，不分「音色通道 / 可选音色」两组。 */
const voiceGroups = computed(() => {
  const key = sel.value;
  if (!key) return [];
  const byVoice = new Map();
  curVoiced.value.forEach((ch) => {
    const vid = voiceOf(ch);
    if (vid && !byVoice.has(vid)) byVoice.set(vid, ch);
  });
  const cands = voiceCandidates(key);
  const candIds = new Set(cands.map((v) => v.id));
  /* 改过音色 id 的通道（rowOrigin）：这一行继续显示在它「原来那个音色」的位置上，
   * 旧音色不再单独列一行 —— 否则用户看到的是「原来那条还在 + 末尾又多了一条」＝新增了音色。
   * 只有新音色本身不是候选（目录 / 网关里没有它）时才这么处理；能在候选里找到的就按候选位置显示。 */
  const anchored = {};
  Object.keys(rowOrigin.value).forEach((ck) => {
    const ch = curChannels.value.find((c) => chKeyOf(c) === ck);
    if (!ch) return;
    const vid = voiceOf(ch);
    const old = String(rowOrigin.value[ck] || '').trim();
    if (!vid || !old || vid === old) return;
    if (candIds.has(vid)) return;
    if (!candIds.has(old)) return;
    if (!anchored[old]) anchored[old] = ch;
  });
  const rowOf = (vid, candName, ch) => {
    const raw = String((ch && ch.name) || '').trim();
    const label = raw && !LEGACY_CHANNEL_NAME.test(raw)
      ? raw
      : (String(candName || '').trim() || serviceName((ch && ch.service) || key) || vid);
    const sub = vid && vid !== label ? vid : '';
    return {
      key: (ch ? 'ch:' : 'v:') + ((ch && ch.id) || vid),
      channel: ch || null,
      voice: vid,
      label,
      sub,
      title: label + (sub ? '（' + vid + '）' : '')
        + (ch && ch.url ? ' · ' + ch.url : '')
        + (ch ? ' · 点名字展开这条音色的设置' : ' · 打开开关就切到这个音色（同一个服务商同时只开一个）'),
      enabled: ch ? ch.enabled !== false : false,
    };
  };
  const rows = [];
  cands.forEach((v) => {
    const ch = byVoice.get(v.id) || null;
    byVoice.delete(v.id);
    const anchorCh = ch ? null : (anchored[v.id] || null);
    if (anchorCh) {
      /* 这一行就是用户刚改过的那条通道：位置不动，标签 / 音色 id 换成新的 */
      byVoice.delete(voiceOf(anchorCh));   // 它已经在这一行显示了，别再追加到末尾
      rows.push(rowOf(voiceOf(anchorCh), anchorCh.name, anchorCh));
      return;
    }
    rows.push(rowOf(v.id, v.name, ch));
  });
  byVoice.forEach((ch, vid) => rows.push(rowOf(vid, '', ch)));
  return [{ name: '音色', rows, empty: '这个服务商还没有音色：打开任一个音色的开关就会加进来，或在上面「音色目录」里放 wav 再点「刷新」。' }];
});

/* ── 通道增删改（通道就是 cfg.tts.channels 里的一条） ─────────────
 * 一条通道 = 服务商 + 音色 id + 可选自己的地址。同一服务商同时只开一个音色，
 * 所以「开一个」= 把同服务商其它通道都停用。 */
const lastVoice = ref({});
function markLast(key, voice) {
  const vid = String(voice || '').trim();
  if (!vid) return;
  lastVoice.value = Object.assign({}, lastVoice.value, { [key]: vid });
}
function newChannelId() {
  return 'ch' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}
/* 通道名不用「服务 1 / 服务 2」这种编号（用户 2026-12：没有「服务」这个概念）：
 * 没指定名字时直接用服务商名，音色 id 放在后面的小字里。 */
function newChannel(service, voice, name) {
  return {
    id: newChannelId(),
    name: String(name || serviceName(service) || voice || ''),
    service: String(service || ''),
    mode: providerMode(service),
    url: '',
    voice: String(voice || ''),
    enabled: true,
  };
}
/* 打开某一行音色：已是通道就只留它一个，还不是通道就新建一条 */
function activateRow(r) {
  const key = sel.value;
  if (!key) return;
  if (r.channel) {
    channels.value.forEach((c) => {
      if (String(c.service || '') === key) c.enabled = c === r.channel;
    });
  } else {
    channels.value.forEach((c) => {
      if (String(c.service || '') === key) c.enabled = false;
    });
    channels.value.push(newChannel(key, r.voice, r.label));
  }
  markLast(key, r.voice);
  saveNow();
}
function rowSwitch(r, on) {
  if (on) { activateRow(r); return; }
  if (r.channel) r.channel.enabled = false;
  saveNow();
}
/* 点音色名：关着的先打开；是通道的话顺手展开它自己的设置（编辑的是草稿，点保存才落盘） */
function rowToggle(r) {
  const wasChannel = !!r.channel;
  if (!r.enabled) activateRow(r);
  if (r.channel) {
    if (openRowKey.value === r.key) { closeRow(); return; }
    if (openRowKey.value && rowDirty.value) toast('上一处改动没保存，已恢复', 'warn');
    openRowKey.value = r.key;
    beginRowDraft(r.channel);
    return;
  }
  /* 刚点开一条还没成通道的音色：activateRow 已经把它建成通道了，但 r 还是旧快照
   * （voiceGroups 要等下一轮渲染才重算），所以从 channels 末尾把新建的那条捞出来直接展开，
   * 否则用户要点两下才看得到设置区。 */
  if (!wasChannel) {
    const made = channels.value[channels.value.length - 1];
    if (made && String(made.service || '') === String(sel.value || '')) {
      openRowKey.value = chKeyOf(made);
      beginRowDraft(made);
    }
  }
}
/* 这条音色在音色目录里对应的 wav（录音 / 上传的那种才有文件；GPT-SoVITS、ChatTTS 的 .pt
 * 和引擎内置音色没有，删的时候只删通道）。用 voicefiles 现问，别猜路径。 */
async function voiceFileOf(key, voice) {
  const vid = String(voice || '').trim();
  if (!key || !vid) return null;
  try {
    const r = await api('GET', '/audio/voicefiles?service=' + encodeURIComponent(key));
    const files = Array.isArray(r && r.files) ? r.files : [];
    return files.find((f) => String((f && f.name) || '') === vid) || null;
  } catch (e) {
    return null;
  }
}

/* 删除一条音色通道。**音色目录里的 wav 一起删**（默认勾上）：只删通道的话，音色还在目录里，
 * 刷新后它又作为「可选音色」出现在列表里，主播看到的就是「点了删除没反应」（2026-12 用户反馈）。 */
async function removeRow(r) {
  if (!r.channel) return;
  const key = sel.value;
  const file = await voiceFileOf(key, r.voice);
  const fields = file
    ? [{
      key: 'delFile',
      type: 'check',
      label: '同时删掉音色目录里的 ' + file.name + '（录音 / 上传的 wav）',
      value: true,
    }]
    : [];
  const res = await modal({
    title: '删除音色',
    text: '确定删掉「' + (r.label || r.voice) + '」这条音色通道吗？'
      + (file ? '' : '（音色目录里没有它的 wav：可能来自引擎内置列表或服务端音色，只删这条通道）'),
    fields,
    okText: '删除',
  });
  if (!res) return;
  let removedFile = false;
  if (file && res.delFile !== false) {
    try {
      await api('DELETE', '/audio/file?name=' + encodeURIComponent(file.name)
        + '&dir=' + encodeURIComponent(file.dir || '')
        + '&service=' + encodeURIComponent(key));
      removedFile = true;
    } catch (err) {
      /* 删文件失败（没权限 / 已被删）不该挡住把通道摘掉，如实提示一句 */
      toast('音色文件没删掉：' + err.message, 'warn');
    }
  }
  const at = channels.value.indexOf(r.channel);
  if (at >= 0) channels.value.splice(at, 1);
  resetRowEditor();
  await saveNow();
  await loadVoices(key);
  toast('已删除音色「' + (r.label || r.voice) + '」' + (removedFile ? '（含 wav 文件）' : ''), 'ok');
}
async function cleanStaleChannels() {
  const list = curStale.value;
  if (!list.length) return;
  const ok = await modal({
    title: '清理没选音色的通道',
    text: '这些通道还没选音色（' + list.map((c) => c.name || serviceName(c.service)).join('、') + '），留着也不会出声。确定删掉吗？',
    okText: '清理',
  });
  if (!ok) return;
  list.forEach((c) => {
    const at = channels.value.indexOf(c);
    if (at >= 0) channels.value.splice(at, 1);
  });
  resetRowEditor();
  await saveNow();
  toast('已清理 ' + list.length + ' 条没选音色的通道', 'ok');
}
/* 用户自己加的服务商可以删掉（用户 2026-12：截图里那条「测试」要能删）。删的是它自己的配置条目
 * （tts.services[key]）和它下面的全部音色通道；出厂那条 custom 不给删——左栏本来就藏着它，
 * 只有老配置还有通道指着它时才会冒出来。 */
const canDeleteProvider = computed(() => !!sel.value && isCustomKey(sel.value) && sel.value !== 'custom');
/* 把一个服务商从「界面能看到的地方」全剔掉：配置条目 + 后端 meta 那一份投影。
 * 左栏列表是 serviceDict() = state.meta.services + CLOUD_SERVICES 派生的键，而后端
 * settings/views.py:_tts_service_labels() 会把 tts.services 里的 custom_xxx 并进 meta.services；
 * 偏偏 PUT /api/config 的回包只有 config、没有 meta（store.js 的 flushSave 也只写回 data.config），
 * 所以只删 cfg 的话那一行会一直挂到下次整份重载 —— 用户 2026-12 报的「删除图标点了没反应」。 */
function forgetService(key) {
  const box = state.cfg && state.cfg.tts;
  if (box && box.services) delete box.services[key];
  const meta = state.meta || {};
  if (meta.services && typeof meta.services === 'object') delete meta.services[key];
  if (meta.serviceUrls && typeof meta.serviceUrls === 'object') delete meta.serviceUrls[key];
}
/* key 可省略：左栏每行那个 × 直接传自己的键，右栏底部按钮走当前选中项。 */
async function deleteProvider(key) {
  const target = String(key || sel.value || '');
  if (!target || !isCustomKey(target) || target === 'custom') return;
  const label = serviceName(target);
  const list = curChannelsOf(target);
  const ok = await modal({
    title: '删除服务商',
    text: '确定删掉「' + label + '」吗？'
      + (list.length ? '它下面的 ' + list.length + ' 条音色通道会一起删掉。' : '')
      + '删掉之后要重新「＋ 添加」才能再用。',
    okText: '删除',
  });
  if (!ok) return;
  list.forEach((c) => {
    const at = channels.value.indexOf(c);
    if (at >= 0) channels.value.splice(at, 1);
  });
  const box = state.cfg && state.cfg.tts;
  forgetService(target);
  if (voices.value) delete voices.value[target];
  if (lastVoice.value) delete lastVoice.value[target];
  /* 正在用它当全局引擎时挪到 Edge，别留一个指向已删条目的 current_service */
  if (box && String(box.current_service || '') === target) box.current_service = 'edge_tts';
  resetRowEditor();
  showTest(null);
  await saveNow();
  sel.value = '';
  const first = providers.value[0];
  if (first) sel.value = first.key;
  /* 保存回包会把「服务端仍然有的条目」写回 state.cfg：老后端（还没重启 / 还是安装包里的旧版本）
   * 的 PUT 走深合并，会把刚删掉的键又捞回来，于是这一行在 0.7 秒后出现在左栏尾部
   * （用户 2026-12「点击删除后自动在服务商尾部又出现了」）。等一拍再确认一次：
   * 回来了就从界面再剔一次，并把原因说清楚，别让人以为删除按钮坏了。 */
  window.setTimeout(() => {
    const svc = (state.cfg && state.cfg.tts && state.cfg.tts.services) || {};
    const back = !!svc[target];
    if (back) {
      /* 用 editConfigQuiet 剔：普通删除会再排一次自动保存 → 老后端又塞回来，界面来回跳 */
      editConfigQuiet((cfg) => {
        const tts = cfg.tts || (cfg.tts = {});
        if (tts.services) delete tts.services[target];
      });
      const meta = state.meta || {};
      if (meta.services && typeof meta.services === 'object') delete meta.services[target];
      if (meta.serviceUrls && typeof meta.serviceUrls === 'object') delete meta.serviceUrls[target];
      sel.value = '';
      const alive = providers.value[0];
      if (alive) sel.value = alive.key;
    }
    toast(back
      ? '界面已移除「' + label + '」，但后端又把它还回来了：后端还是旧版本，重启客户端后才会真正删掉'
      : '已删除服务商「' + label + '」', back ? 'warn' : 'ok');
  }, 1200);
}
/* 服务商开关 = 整个服务商一起启停；重开时恢复关之前用的那个音色 */
function toggleProvider(on) {
  const key = sel.value;
  if (!key) return;
  const list = curChannels.value.slice();
  if (on) {
    if (!list.length) {
      const vid = String((engineBox(key, false) || {}).voice || '').trim() || defaultVoice(key);
      if (!vid) { toast('这个服务商还没有音色：先在「音色」里打开一个', 'warn'); return; }
      channels.value.push(newChannel(key, vid));
      markLast(key, vid);
      saveNow();
      return;
    }
    const want = String(lastVoice.value[key] || '');
    const hit = list.find((c) => voiceOf(c) === want) || list.find((c) => voiceOf(c)) || list[0];
    list.forEach((c) => { c.enabled = c === hit; });
    if (hit) markLast(key, voiceOf(hit));
  } else {
    list.forEach((c) => {
      if (c.enabled !== false && voiceOf(c)) markLast(key, voiceOf(c));
      c.enabled = false;
    });
  }
  saveNow();
}

/* ── 试听 / 检测（都打 /tts/preview，严格模式不降级，免得听着是 Edge 却以为云端通了） ── */
const previewing = ref('');
async function previewVoice(voice, label, key, url) {
  const vid = String(voice || '').trim();
  if (!vid) { showTest(false, '这条音色还没有音色 id，先点它的名字展开填一个'); return; }
  try {
    const body = {
      service: key,
      voice: vid,
      text: '这是一段试听，用来确认这个音色能不能出声。',
      allowFallback: false,
    };
    /* 这条音色自己填了地址就用它的（跟播报时 Broadcaster 走同一个地址）。 */
    const own = String(url || '').trim();
    if (own) body.url = own;
    const res = (await api('POST', '/tts/preview', body, { timeoutMs: 200000 })) || {};   // 首次合成要加载模型，别用 90 秒默认值
    const audio = String(res.audioUrl || '');
    const file = String(res.file || '');
    /* 后端如实回 service（真正出声的引擎）/ requested_service / degraded（是否降级到 Edge TTS） */
    const spoke = String(res.service || key || '');
    const asked = String(res.requested_service || key || '');
    const who = serviceName(spoke) || spoke || '未知引擎';
    const whoAsked = serviceName(asked) || asked;
    const head = '合成成功：' + (label || vid);
    if (res.degraded) {
      /* note 自带「…，已自动降级到 Edge TTS 试听」的尾巴，前面已经写了「已降级为」，去掉免得重复 */
      const why = String(res.note || '').trim().replace(/[，,]\s*已自动降级到\s*Edge TTS.*$/, '');
      showTest(false, head + ' · 已降级为 ' + who + (why ? '：' + why : ''), audio, file);
      return;
    }
    let tail = ' · 引擎 ' + who;
    if (whoAsked && whoAsked !== who) tail += '（请求的是 ' + whoAsked + '）';
    tail += ' · 未降级';
    if (res.played === false) tail += ' · 本机没放出声音，详情看运行日志';
    showTest(true, head + tail, audio, file);
  } catch (err) {
    showTest(false, '试听失败：' + err.message);
  }
}
async function rowPreview(r) {
  if (!sel.value || previewing.value) return;
  previewing.value = r.key;
  try { await previewVoice(r.voice, r.label, sel.value, r.channel && r.channel.url); }
  finally { previewing.value = ''; }
}
const testing = ref(false);
async function testProvider() {
  const key = sel.value;
  if (!key) return;
  const on = curVoiced.value.find((c) => c.enabled !== false) || curVoiced.value[0];
  const voice = (on && voiceOf(on)) || String((engineBox(key, false) || {}).voice || '') || defaultVoice(key);
  testing.value = true;
  showTest(null);
  try { await previewVoice(voice, serviceName(key), key, on && on.url); }
  finally { testing.value = false; }
}

const statusText = computed(() => {
  if (!sel.value) return '';
  const total = curVoiced.value.length;
  const on = curVoiced.value.filter((c) => c.enabled !== false).length;
  const parts = [total + ' 个音色', on + ' 个在用'];
  if (curStale.value.length) parts.push(curStale.value.length + ' 条没选音色');
  return parts.join(' · ');
});

/* 全局配置（界面开关已去掉，只保留 tts.enabled / voice_switch / speed / volume 的兼容纠偏）：全写 cfg.tts，store 自动落盘 */
async function saveNow() {
  await flushSave();
}
/* 2026-12：克隆管理不再提供「启用 AI 语音 / 音色自动切换 / 语速 / 音量」。
 * 老配置进页面时纠正三件事：AI 语音强制常开、自动换音色关闭、非 1 的语速 / 音量并进 audio.effects。
 * 否则界面上看不到，后台却还按旧状态走（语音被关掉 / 偷偷换音色 / 声音乘着旧倍率）。 */
function normalizeGlobalFlags() {
  const box = tts.value;
  if (!box) return;
  let changed = false;
  if (box.enabled === false) {
    box.enabled = true;
    changed = true;
  }
  if (box.voice_switch && box.voice_switch.enabled) {
    box.voice_switch.enabled = false;
    changed = true;
  }
  if (changed) saveNow();
}

function migrateRateToEffects() {
  const box = tts.value;
  const effects = state.cfg && state.cfg.audio && state.cfg.audio.effects;
  if (!box || !effects) return;
  let changed = false;
  const speed = Number(box.speed);
  if (Number.isFinite(speed) && Math.abs(speed - 1) > 0.001) {
    const cur = Number(effects.speed);
    effects.speed = Math.min(2, Math.max(0.5, Math.round(((Number.isFinite(cur) ? cur : 1) * speed) * 100) / 100));
    box.speed = 1;
    changed = true;
  }
  const volume = Number(box.volume);
  if (Number.isFinite(volume) && Math.abs(volume - 1) > 0.001) {
    const cur = Number(effects.volume);
    effects.volume = Math.min(2, Math.max(0, Math.round(((Number.isFinite(cur) ? cur : 1) * volume) * 100) / 100));
    box.volume = 1;
    changed = true;
  }
  if (changed) saveNow();
}

/* ── 「＋ 添加」：加一个服务商 ─────────────────────────────────
 * 直接输入服务商名称 + 服务地址；已知平台名会落到那家，不存在的名字按自定义服务商建。
 * 地址只是普通输入框，不预填任何默认地址。 */
const CUSTOM_OPTION = '__custom__';
const addOpen = ref(false);
const addService = ref('');
const addServiceText = ref('');
const addName = ref('');
const addAddr = ref('');
const addMode = ref('local');
const addChoices = computed(() => {
  const dict = serviceDict();
  return Object.keys(dict)
    .filter((k) => HIDDEN_SERVICES.indexOf(k) < 0)
    .map((k) => ({ key: k, label: dict[k] || k, count: curChannelsOf(k).length }));
});
const addHint = computed(() => {
  if (addService.value === CUSTOM_OPTION) {
    return '自定义服务商要自己填合成接口地址；添加完像 Index TTS 一样选「音色目录」、点刷新，音色从目录里的 wav 来。运行方式只是标记（左栏那个本地 / 云端小字），连不连得上由地址决定。';
  }
  return '地址和运行方式会写进这个服务商的默认配置（右栏还能改），所有音色共用；某条音色要连别的地址，点它的名字单独填。';
});
function openAdd() {
  addOpen.value = true;
  addName.value = '';
  addService.value = '';
  addServiceText.value = '';
  addAddr.value = '';
  addMode.value = 'local';
}

/* 服务商改成文本输入框：填已知平台名（或平台 key）就落到那家；
 * 填不存在的名字就按「自定义服务商」建，名字直接用作平台名称。 */
function syncAddService() {
  const raw = String(addServiceText.value || '').trim();
  if (!raw) {
    addService.value = '';
    addName.value = '';
    return;
  }
  const lower = raw.toLowerCase();
  const hit = addChoices.value.find(
    (c) => c.key === raw || c.label === raw || c.label.toLowerCase() === lower,
  );
  if (hit) {
    addService.value = hit.key;
    addName.value = '';
    return;
  }
  if (addService.value !== CUSTOM_OPTION || !String(addName.value || '').trim()) {
    addName.value = raw;
  }
  addService.value = CUSTOM_OPTION;
}
function applyAddDefaults() {
  /* 已知平台：换成这一家的默认方式（老配置存过就跟着存的那份）；
   * 自定义名字：不动用户已经选好的那一项（之前这里会把它打回「本地」）。 */
  const key = addService.value;
  if (key && key !== CUSTOM_OPTION) addMode.value = providerMode(key);
}
watch(addService, () => { applyAddDefaults(); });
function newCustomKey() {
  return 'custom_' + Math.random().toString(36).slice(2, 8);
}
async function confirmAdd() {
  syncAddService();
  const choice = addService.value;
  if (!choice) {
    toast('先填服务商名称', 'warn');
    return;
  }
  const key = choice === CUSTOM_OPTION ? newCustomKey() : choice;
  const box = engineBox(key, true);
  if (!box) { toast('配置还没加载好，稍后再试', 'warn'); return; }
  if (choice === CUSTOM_OPTION) {
    const named = String(addName.value || addServiceText.value || '').trim();
    if (!named) { toast('先填服务商名称', 'warn'); return; }
    if (!box.extra || typeof box.extra !== 'object') box.extra = {};
    box.extra.name = named;
    Object.keys(CUSTOM_EXTRA_DEFAULTS).forEach((k) => {
      if (box.extra[k] === undefined) box.extra[k] = CUSTOM_EXTRA_DEFAULTS[k];
    });
  }
  /* 运行方式对两边一视同仁：原来自定义服务商在这里被写死 'local'，
   * 用户在弹窗里选的「云端」白选了 */
  box.mode = addMode.value === 'cloud' ? 'cloud' : 'local';
  const addr = String(addAddr.value || '').trim();
  if (addr) box[API_URL_SERVICES.indexOf(key) >= 0 ? 'api_url' : 'server_url'] = addr;
  /* 自定义服务商：先问一次它的音色列表，第一条音色直接建成通道（问不到就留着让用户自己填） */
  if (choice === CUSTOM_OPTION) await loadVoices(key);
  const vid = defaultVoice(key);
  const list = channels.value;
  list.forEach((c) => {
    if (String(c.service || '') === key) c.enabled = false;
  });
  let madeId = '';
  if (vid) {
    const made = newChannel(key, vid);
    list.push(made);
    markLast(key, vid);
    madeId = String(made.id || vid);
  }
  addOpen.value = false;
  sel.value = key;
  resetRowEditor();
  showTest(null);
  await saveNow();
  loadVoices(key);
  if (madeId) {
    /* 刚建的这条音色直接把设置区展开（sel 的 watcher 会先清一次，所以放到下一拍） */
    await nextTick();
    const madeCh = channels.value.find((c) => String(c.id || c.voice) === madeId) || null;
    openRowKey.value = madeCh ? chKeyOf(madeCh) : 'ch:' + madeId;
    beginRowDraft(madeCh);
  }
  const label = serviceName(key);
  toast(vid ? '已添加服务商「' + label + '」' : '已添加服务商「' + label + '」：打开它的一个音色才会出声', vid ? 'ok' : 'warn');
}

/* 进页面先把选中项对齐 current_service；配置晚到（/api/config 还没回来）时等一次 */
function ensureSel() {
  if (sel.value) return;
  const box = tts.value;
  const key = String((box && box.current_service) || '');
  if (key) sel.value = key;
  else {
    const first = providers.value[0];
    if (first) sel.value = first.key;
  }
}
watch(tts, () => {
  ensureSel();
  renameLegacyChannels();
  if (sel.value && !voices.value[sel.value]) loadVoices(sel.value);
}, { immediate: true });
watch(sel, (key) => {
  resetRowEditor();
  showTest(null);
  if (key && !voices.value[key]) loadVoices(key);
});
onMounted(() => {
  normalizeGlobalFlags();
  migrateRateToEffects();
  ensureSel();
  renameLegacyChannels();
  if (sel.value) loadVoices(sel.value);
});
/* 离开这一页时把录音轮询停掉；还在录 / 还没保存就直接放弃这一段（不然麦克风一直开着、内存里还压着音频）。 */
onUnmounted(() => {
  stopRecPoll();
  if (rec.value.recording || rec.value.pending) {
    api('POST', '/audio/record/cancel').catch(() => {});
  }
});
</script>

<style scoped src="./TtsChannelsView.css"></style>
