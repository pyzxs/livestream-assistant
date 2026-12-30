<template>
  <div class="page active dhc-page">
    <input
      ref="viduAvatarInput"
      type="file"
      accept="image/png,image/jpeg,image/webp"
      hidden
      @change="onViduAvatarFile"
    />
    <!-- 数字人克隆的底片视频（隐藏 input：按钮触发，选完立刻清空，方便重复选同一个文件） -->
    <input
      ref="cloneVideoInput"
      type="file"
      accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.mkv"
      hidden
      @change="onCloneVideoFile"
    />
    <!-- ── 上半：全局设置（整行）。2026-12 用户：「连接与试说」整块去掉，
         检测 / 试说都跟着具体服务商走（右栏「检测」和底部的「试一句」）。 ── -->
    <div class="vc-top dhc-top">
      <div class="panel">
        <span class="panel-title">
          全局设置
          <span class="actions">
            <span class="badge" :class="enabledNow ? 'ok' : 'mute'">{{ globalBadge }}</span>
          </span>
        </span>
        <div class="dhc-checks">
          <!-- 2026-12-03 用户圈图：「视频播放时让位（暂停口播）」和「念完一句就停」两个开关从界面去掉；
               同一轮又要求「把配置和后端代码也都去掉」——digital_human 的那两个字段已从
               settings.py 删除，行为固定：视频占画面数字人就让位（video_sync._yield_digital）。 -->
          <label class="switch" title="有预合成好的 mp4 就先播它，省一次实时合成">
            <input type="checkbox" :checked="boolOf('preset_enabled', true)" @change="setDh('preset_enabled', $event.target.checked)" />
            <span class="track"></span>优先播预合成缓存
          </label>
          <!-- 2026-12 用户：「加一个开关，如果开启，录制数字人视频缓存」 -->
          <label
            class="switch dhc-rec"
            title="开着：数字人每念完一句就顺手录一份 mp4 存进缓存，下次同一句话直接播片、不再跑实时推理；关掉：纯实时，不录也不占磁盘。预合成随时能手动做，不受这个开关影响。要录得先打开画面窗口（会话连上才有得录）"
          >
            <input type="checkbox" :checked="autoCacheOn" @change="onAutoCacheChange($event.target.checked)" />
            <span class="track"></span>录制数字人视频缓存
          </label>
          <!-- 2026-12 用户：缓存条数 / 刷新移到「录制数字人视频缓存」后面，不再单独占一行 -->
          <div class="dhc-cache-row">
            <span class="hint" :class="{ dimmed: !autoCacheOn }">
              {{ autoCacheOn
                ? '已录 ' + cacheInfo.files + ' 条缓存 · ' + fmtBytes(cacheInfo.bytes)
                : '录制已关：不会新增缓存（已有 ' + cacheInfo.files + ' 条还能接着用）' }}
            </span>
            <button class="btn small" type="button" :disabled="cacheBusy" title="重新数一遍缓存目录" @click="loadCache()">刷新</button>
          </div>
        </div>
        <!-- 2026-12-03 用户圈图：缓存目录在哪、这些开关对谁生效 两段灰字说明去掉 -->
      </div>

    </div>

    <!-- ── 下半：左「数字人服务商」列表 + 右「该服务商的配置」 ── -->
    <div class="vc-cols">
      <aside class="mps-side panel">
        <div class="mps-side-head">
          <b class="mps-side-title">数字人服务商</b>
          <!-- 2026-11-29 用户：分清楚哪些是实时直播数字人、哪些是离线渲染 -->
          <span class="grow"></span>
          <label class="check mps-only-live" title="只列能实时驱动直播画面的服务商（LiveTalking 系 / 云端实时）">
            <input v-model="onlyLive" type="checkbox" />只看直播
          </label>
        </div>
        <div class="mps-list">
          <button
            v-for="p in shownProviders"
            :key="p.key"
            class="mps-item"
            :class="{ active: p.key === activeKey }"
            type="button"
            @click="sel = p.key"
          >
            <span class="mps-logo" :style="{ background: p.color }">{{ p.initial }}</span>
            <span class="mps-name">{{ p.label }}</span>
            <span class="mps-live" :class="{ live: isLive(p), offline: !isLive(p) }" :title="isLive(p) ? '直播数字人：能实时驱动直播画面' : '离线渲染：先出片，直播时播缓存片'">{{ isLive(p) ? '直播' : '离线' }}</span>
            <span
              class="mps-mode"
              :class="p.kind"
              :title="p.kind === 'cloud' ? '云端：地址指向远程 API' : '本地：服务跑在本机或局域网'"
            >{{ p.kindLabel }}</span>
            <!-- ON / OFF 跟「启用服务商」开关同一个判据（svcOn），别让 state 里没更新的旧值说另一套 -->
            <span class="mps-on" :class="{ on: svcOn(p.key) }">{{ svcOn(p.key) ? 'ON' : 'OFF' }}</span>
          </button>
          <div v-if="!providers.length" class="empty">正在读取服务商…</div>
        </div>
        <!-- 2026-12 用户：参考 TTS 服务商列表，底部也加一条「+ 添加」，支持远端 / 本地自定义数字人 -->
        <button class="mps-add" type="button" @click="openAdd">+ 添加</button>
      </aside>

      <section v-if="cur" class="mps-main panel">
        <div class="mps-head">
          <span class="mps-logo big" :style="{ background: cur.color }">{{ cur.initial }}</span>
          <b class="mps-title">{{ cur.label }}</b>
          <span class="badge" :class="isCurrent ? 'ok' : 'mute'">{{ isCurrent ? '当前使用' : '未启用' }}</span>
          <span class="mps-mode" :class="cur.kind">{{ cur.kindLabel }}</span>
          <!-- 2026-11-28 主播要求：加一个「说明」，讲清这家的功能 / 最低配置 / 优势 / 劣势 -->
          <button class="btn small mps-about" type="button" title="这个服务商是干什么的、要什么配置、好在哪" @click="showAbout">说明</button>
          <span class="grow"></span>
          <button class="btn small" type="button" :disabled="!!probing" @click="probe(cur.key)">
            {{ probing === cur.key ? '检测中…' : '检测' }}
          </button>
          <span class="mps-lbl">启用服务商</span>
          <label class="switch" :title="curOn ? '关掉这家的数字人通道（其它家照常播）' : '打开 = 启用这家数字人通道；可以同时启用多家，勾几路同屏在「直播间 › 数字人素材 › 数字人通道」里'">
            <input type="checkbox" :checked="curOn" @change="onProviderSwitch($event)" />
            <span class="track"></span>
          </label>
        </div>
        <!-- 服务商的连接字段：显隐 + 标签全部来自后端下发的 fields，前端不写死某一家。
             实时型（LiveTalking / Vidu）只有地址 / 形象 / 密钥 / 模型；
             离线渲染型（Duix / LatentSync / Sonic / EchoMimic / Hallo3 / AniPortrait）还要参考图 /
             参考视频 / 服务数据目录 / 英文提示词。加新引擎只改后端 DIGITAL_HUMAN_PROVIDERS。 -->
        <div v-for="f in fieldList" :key="f" class="mps-field">
          <div class="mps-field-head">
            <span class="lbl">{{ specOf(f).label }}</span>
            <span v-if="specOf(f).password || (f === 'avatar_id' && cur.key === 'vidu')" class="grow"></span>
            <!-- 2026-11-28 用户：「上传形象 / 读取形象」合成一个「设置」弹窗：
                 里面能上传形象图片、填数字人名称，也能从账号里读取已有形象（选中后名称跟着变） -->
            <button
              v-if="f === 'avatar_id' && cur.key === 'vidu'"
              class="btn small"
              type="button"
              title="设置数字人：上传形象图片、填名字、从账号里读取已有形象"
              @click="openAvatarDialog"
            >设置</button>
            <button
              v-if="specOf(f).password"
              class="icon-btn"
              type="button"
              :title="showKey ? '隐藏' : '显示'"
              @click="showKey = !showKey"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.6"/></svg>
            </button>
          </div>
          <!-- 2026-12 用户截图：把「数字人克隆」从下面单独一块挪到 avatar_id 输入框右边（箭头位置）。
               放同行而不是标题栏，是为了和「设置」那颗 Vidu 的按钮区分：这颗改的是这一格的值。 -->
          <div class="mps-input-row">
            <!-- 传输类型（2026-12 用户：「也增加一个传输类型下拉框，支持 mjpeg 和 webRTC」）：
                 只给有实时画面的服务商出这一格（后端 streamable）。改它 = 换一整条画面链路，
                 所以选完立刻把预览重开一次，绿幕窗口那边看到 stream 变了也会自己重连。 -->
            <select
              v-if="f === 'stream'"
              class="mps-input"
              :value="streamOf(cur.key)"
              title="画面从哪条通道来：要和数字人引擎的启动参数一致"
              @change="onStreamChange($event.target.value)"
            >
              <option v-for="m in streamOptions" :key="m.value" :value="m.value">{{ m.label }}</option>
            </select>
            <input
              v-else
              :value="svc(cur.key, f)"
              class="mps-input"
              :class="{ mono: specOf(f).mono }"
              :type="specOf(f).password && !showKey ? 'password' : 'text'"
              :placeholder="placeholderOf(f)"
              spellcheck="false"
              autocomplete="off"
              @input="setSvc(cur.key, f, $event.target.value)"
            />
            <button
              v-if="f === 'avatar_id' && cur.avatarApi"
              class="btn small"
              type="button"
              title="上传一段正脸底片视频，让 LiveTalking 生成新的数字人形象"
              @click="openCloneDialog"
            >数字人克隆</button>
          </div>
          <span v-if="hintOf(f)" class="mps-hint">{{ hintOf(f) }}</span>
          <span v-if="f === 'avatar_id' && cur.avatarApi" class="mps-hint">
            点右边「数字人克隆」：上传一段正脸、闭嘴不说话的底片视频，生成完自动填进这一格。
          </span>
        </div>

        <!-- 2026-12 用户：「空闲挂断」从「开播准备 › 回复设置 › 数字人回复」搬到 Vidu 自己的服务商详情里。
             只有云端 Vidu 读 digital_human.remote_idle_seconds（按秒计费），本机 LiveTalking
             不按秒计费、也不走这个计时器，所以只给 Vidu 出这一格。 -->
        <div v-if="cur.key === 'vidu'" class="mps-field dhc-idle">
          <div class="mps-field-head">
            <span class="lbl">空闲挂断（秒）</span>
          </div>
          <div class="mps-input-row">
            <input
              class="mps-input"
              type="number"
              min="0"
              step="5"
              :value="idleSeconds"
              @change="updIdle($event)"
            />
          </div>
          <span class="mps-hint">
            云端数字人（Vidu）按秒计费：最后一句念完空闲这么久就挂断，下一条回复再重建。15 秒是默认值——句间小停顿不断、长停顿才断（断一次要重建会话，画面开头会空一下）；0 = 不自动挂断（会一直计费）。LiveTalking 本机服务不受这项影响。
          </span>
        </div>

        <!-- 离线渲染型的说明：这类引擎单句要几十秒到几分钟，所以定位是「预生成缓存 + 后台补缓存」 -->
        <div v-if="cur.caps && cur.caps.render" class="mps-hint dhc-render-note">
          离线渲染：播报时这一句还没有缓存片，就先用本机播放器出声、后台渲染补缓存；下一次同一句直接播片。
          要整场都用数字人，先去「实时话术 › 数字人预合成」把固定话术批量跑一遍。
        </div>

        <!-- 2026-12 用户：试一句挪到服务商详情里（和它的「检测」放在一起） -->
        <div class="mps-field dhc-say">
          <div class="mps-field-head">
            <span class="lbl">试一句</span>
          </div>
          <div class="row">
            <input
              v-model="sayText"
              class="mps-input"
              type="text"
              placeholder="输入一句话，让数字人念出来"
              @keydown.enter.prevent="say()"
            />
            <button class="btn small" type="button" :disabled="saying || !sayText.trim()" @click="say()">
              {{ saying ? '发送中…' : '说这句' }}
            </button>
          </div>
          <div v-if="sayMsg" class="hint" :class="sayBad ? 'err-text' : ''">{{ sayMsg }}</div>
          <!-- 2026-12-03 用户圈图：预览声音 / LiveTalking 拉流那两段灰字说明去掉；报错仍然照常显示 -->
          <div v-if="statusError" class="hint err-text">{{ statusError }}</div>
        </div>

        <div v-if="status.renderQueue > 0" class="mps-hint">后台正在补缓存：{{ status.renderQueue }} 条（补完这句下次直接播片）。</div>
        <div v-if="!curOn" class="mps-hint">点右上角『启用服务商』后，播报才会走这家。</div>
      </section>

      <section v-else class="mps-main panel">
        <span class="panel-title">直播数字人</span>
        <div class="hint">配置还在加载……</div>
      </section>

      <!-- ── 第三栏：数字人画面（2026-11-29 用户：这个界面 3 列，设置表单右侧加一个预览） ──
           和「数字人 › 直播挂件预览」同一个 /wall?preview=1（只放画面，不上报会话 id、不抢播报声音），
           改地址 / 形象 / 挂件后能立刻看到效果。iframe 按数字人自己的画面尺寸（默认 720×1280）渲染再整体缩放。
           2026-11-29 用户补充：这块显示的是「数字人连接出来的实时流」，不是直播伴侣合成后的
           最终直播间画面——标题和说明必须写清楚，别让人以为是直播间画面。 -->
      <aside class="dhc-preview panel">
        <span class="panel-title">
          数字人画面
          <!-- 2026-12 用户：「在数字人管理界面，预览数字人是原始的数字人，没经过任何处理的，直播间
               数字人预览的才是经过设置后的，这个要区分」——这块挂「原始画面」，直播间那张预览挂
               「已应用设置」，两边一眼分得清；iframe 也带 raw=1，抠像都不做。 -->
          <span class="dhc-pv-tag" title="数字人服务商直出的原画：没有抠像、背景、挂件、位置缩放。设置后的效果看「直播间 › 预览」">原始画面 · 未处理</span>
          <span class="actions">
            <!-- 徽标只看「左栏选中这家」自己的会话 / 实时画面：以前用 status.session（当前启用那家的），
                 点 Vidu 也写「数字人已连上」，其实连的是 LiveTalking。 -->
            <span class="badge" :class="previewState.cls">{{ previewState.text }}</span>
            <button class="icon-btn" title="刷新预览（画面没出来时点一下，会试连一次）" aria-label="刷新预览" @click="reloadPreview(true)">
              <UiIcon name="refresh" /><span class="sr-only">刷新预览</span>
            </button>
          </span>
        </span>
        <div ref="previewBox" class="dhc-pv-view">
          <div class="dhc-pv-stage" :style="previewStageStyle">
            <!-- 2026-11-29 用户：每个服务商自己的预览——iframe 带上 provider，只连这一家 -->
            <iframe
              v-if="curLive"
              ref="previewFrame"
              :key="'dhc-pv-' + previewKey + '-' + activeKey"
              class="dhc-pv-frame"
              :style="previewFrameStyle"
              :src="'/wall?preview=1&solo=1&sound=1&fit=1&raw=1&provider=' + encodeURIComponent(activeKey)"
              :title="'数字人实时画面：' + (cur ? cur.label : '')"
              allow="autoplay"
            ></iframe>
            <div v-else class="dhc-pv-empty">
              <b>{{ cur ? cur.label : '' }} 是离线渲染</b>
              <span>没有实时画面：先把话术渲染成片，直播时播缓存片。想看实时预览，请选带「直播」标记的服务商。</span>
            </div>
          </div>
        </div>
        <!-- 预览连不上 / 服务商还没建会话时，把原因写在面板里（iframe 里也有一份，但小窗里看不清）：
             全是空白 + 亮着「已连上」是 2026-12-05 用户现场最迷惑的地方。 -->
        <div v-if="previewErr" class="dhc-pv-err" :title="previewErr">{{ previewErr }}</div>
        <!-- 会话池（2026-12 用户：「数字人总是连接释放，数字人的会话是不过期的，能不有一个
             连接会话池，一直都能用」）：把后端池里现在还能用的几条会话亮出来——播报一条、
             每家预览一条、每路通道一条。切页不再卸载 iframe，所以这几条会一直热着。 -->
        <div class="dhc-pool" :title="'数字人会话池：一条 WebRTC 连接就是一个会话，服务商最多 5 个；预览会话每分钟续一次，冷落 ' + Math.round(Number((status.sessionPool || {}).previewTtl || 1800) / 60) + ' 分钟才算过期'">
          <span class="dhc-pool-tag">会话池</span>
          <span v-if="!poolChips.length" class="dhc-pool-empty">还没有会话：画面一出就有，之后一直留着</span>
          <span v-for="c in poolChips" :key="c.key" class="dhc-pool-chip">
            {{ c.label }} <b>{{ c.sid }}</b> <i>{{ c.idle }}s</i>
          </span>
        </div>
        <!-- 2026-12 用户：「提示文本去掉」——原先这块底下还有一整行说明，已删；
             区分「原始 / 已应用设置」只靠标题上的标签（悬停 title 里仍写明差异）。 -->
      </aside>
    </div>


    <!-- 2026-11-28 用户：「上传形象 / 读取形象」合成一个「设置」弹窗 -->
    <div v-if="avatarDlg" class="modal-mask">
      <div class="modal" style="width: 560px">
        <div class="modal-head">
          数字人设置
          <button class="close" type="button" @click="avatarDlg = false">×</button>
        </div>
        <div class="modal-body">
          <div class="field">
            <span class="lbl">数字人名称</span>
            <input v-model="avatarForm.name" class="mps-input" type="text" placeholder="例如：小雅" />
            <span class="hint">试一句默认填「测试数字人连接」；从下面选形象时名称会自动带过来。</span>
          </div>
          <div class="field">
            <span class="lbl">形象图片（正脸照）</span>
            <div class="row">
              <button class="btn small" type="button" :disabled="viduAvatarBusy" @click="pickViduAvatarFile">
                {{ viduAvatarBusy ? '上传中…' : '上传图片并创建形象' }}
              </button>
              <span class="hint">上传到 Vidu 会生成新的 avatar_id，并自动填好</span>
            </div>
          </div>
          <div class="field">
            <span class="lbl">当前形象（avatar_id）</span>
            <input :value="avatarForm.id" class="mps-input mono" type="text" readonly placeholder="还没选形象" />
          </div>
          <div class="field">
            <span class="lbl">读取形象</span>
            <div class="row">
              <button class="btn small" type="button" @click="loadViduAvatars">从账号读取</button>
              <select v-if="avatarOptions.length" class="mps-input" :value="avatarForm.pick" @change="onPickAvatar($event.target.value)">
                <option value="">选择一个形象…</option>
                <option v-for="o in avatarOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
              </select>
            </div>
            <span class="hint">这里列的是账号「形象资产」的 avatar_id；选中后上面的名称会跟着变。</span>
          </div>
        </div>
        <div class="modal-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" @click="avatarDlg = false">取消</button>
          <button class="btn small primary" type="button" @click="saveAvatarDialog">保存</button>
        </div>
      </div>
    </div>
    <!-- 数字人克隆：只放新建克隆表单（LiveTalking 的 /api/avatar 形象生成管线）；
         提交后按 /api/avatar/task 轮询进度，完成自动把新 avatar_id 写回配置。 -->
    <div v-if="cloneDlg" class="modal-mask">
      <div class="modal dhc-clone-modal">
        <div class="modal-head">
          数字人克隆
          <span v-if="cur" class="dhc-clone-who">{{ cur.label }}</span>
          <button class="close" type="button" @click="closeCloneDialog">×</button>
        </div>
        <div class="modal-body">
          <div class="dhc-clone-form">
            <!-- 2026-12 用户：「LiveTalking 数字人克隆没有数字人名称的」——去掉「名称」一格，
                 形象名直接用 avatar_id（后端 name 缺省也取 avatar_id）。 -->
            <div class="field">
              <span class="lbl">形象 ID（avatar_id）</span>
              <input v-model="cloneForm.id" class="mps-input mono" type="text" placeholder="留空自动生成，例如 xiaoya_01" />
              <span class="hint">LiveTalking 会存到 data/avatars/&lt;id&gt;；只能用字母 / 数字 / 下划线 / 减号。</span>
            </div>
            <div class="field">
              <span class="lbl">生成模型</span>
              <select v-model="cloneForm.model" class="mps-input">
                <option v-for="m in CLONE_MODELS" :key="m.value" :value="m.value">{{ m.label }}</option>
              </select>
              <span class="hint">要和 LiveTalking 启动参数 --model 一致，否则播报时加载不了这个形象。</span>
            </div>
            <div class="field">
              <span class="lbl">形象视频</span>
              <div class="row">
                <button class="btn small" type="button" :disabled="cloneBusy" @click="pickCloneVideo">
                  {{ cloneForm.file ? '重新选择' : '选择视频' }}
                </button>
                <span class="hint">{{ cloneFileLabel }}</span>
              </div>
              <span class="hint">正脸、人别动、闭嘴不说话（视频里在说话会让嘴型对不上）；mp4 / mov / webm，300MB 以内。</span>
            </div>
            <label class="check dhc-clone-adv-toggle">
              <input v-model="cloneForm.advanced" type="checkbox" />高级参数
            </label>
            <div v-if="cloneForm.advanced" class="dhc-clone-adv">
              <template v-if="cloneForm.model === 'wav2lip'">
                <label>图像尺寸 img_size<input v-model="cloneForm.img_size" class="mps-input" type="number" placeholder="256" /></label>
                <label>人脸批大小 face_det_batch_size<input v-model="cloneForm.face_det_batch_size" class="mps-input" type="number" placeholder="16" /></label>
                <label>填充 pads<input v-model="cloneForm.pads" class="mps-input mono" type="text" placeholder="0 10 0 0" /></label>
                <label class="check"><input v-model="cloneForm.nosmooth" type="checkbox" />关闭人脸平滑 nosmooth</label>
              </template>
              <template v-else>
                <label>人脸框偏移 bbox_shift<input v-model="cloneForm.bbox_shift" class="mps-input" type="number" placeholder="0" /></label>
                <label>裁剪边距 extra_margin<input v-model="cloneForm.extra_margin" class="mps-input" type="number" placeholder="10" /></label>
                <label>解析模式 parsing_mode<input v-model="cloneForm.parsing_mode" class="mps-input mono" type="text" placeholder="jaw" /></label>
                <label>MuseTalk 版本 version<input v-model="cloneForm.version" class="mps-input mono" type="text" placeholder="v15" /></label>
              </template>
            </div>
            <div v-if="cloneRunning" class="dhc-clone-progress">
              <div class="dhc-clone-bar"><i :style="{ width: cloneProgress + '%' }"></i></div>
            </div>
            <div class="dhc-clone-actions">
              <span class="hint" :class="{ 'err-text': cloneBad }">{{ cloneMsg }}</span>
              <span class="grow"></span>
              <button class="btn small primary" type="button" :disabled="cloneBusy || cloneRunning || !cloneForm.file" @click="startClone">
                {{ cloneBusy ? '上传中…' : (cloneRunning ? '生成中…' : '开始克隆') }}
              </button>
            </div>
            <div class="hint">克隆在 LiveTalking 那边排队跑（同一时间只跑一条），进度会自动刷新；生成期间可以关掉这个弹窗。</div>
          </div>
        </div>
        <div class="modal-foot">
          <span class="grow"></span>
          <button class="btn small" type="button" @click="closeCloneDialog">关闭</button>
        </div>
      </div>
    </div>
    <!-- 添加自定义数字人服务商（远端 / 本地都按 LiveTalking 协议） -->
    <div v-if="addOpen" class="mps-add-mask">
      <div class="mps-add-dialog panel">
        <span class="panel-title">
          添加数字人服务商
          <span class="actions"><button class="icon-btn" type="button" title="关闭" @click="addOpen = false">×</button></span>
        </span>
        <div class="field">
          <span class="lbl">名称</span>
          <input v-model="addName" class="mps-input" type="text" placeholder="例如：公司数字人 / 远端 LiveTalking" />
        </div>
        <div class="field">
          <span class="lbl">类型</span>
          <select v-model="addKind" class="mps-input">
            <option value="local">本地（本机 / 局域网）</option>
            <option value="remote">远端（远程 API / 服务器）</option>
          </select>
        </div>
        <div class="field">
          <span class="lbl">服务地址</span>
          <input v-model="addUrl" class="mps-input mono" type="text" placeholder="http://127.0.0.1:8010" />
        </div>
        <div class="field">
          <span class="lbl">数字人形象（avatar_id）</span>
          <input v-model="addAvatar" class="mps-input" type="text" placeholder="musetalk_avatar1" />
        </div>
        <div class="row" style="justify-content: flex-end; margin-top: 4px">
          <button class="btn small" type="button" @click="addOpen = false">取消</button>
          <button class="btn small primary" type="button" :disabled="!addName.trim()" @click="addProvider">添加</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 数字人管理（从「数字人」侧栏页的「数字人设置」搬进系统设置，位置在「克隆管理」后面）。
 *
 * 布局照 TtsChannelsView：上面两块全局项并排，下面左「服务商」列表 / 右「服务商配置」。
 * 数据分两路：
 *  - 可编辑的服务商配置写 state.cfg.digital_human.*（store 的 deep watch 会防抖落盘）；
 *  - 运行状态走 GET /api/digital-human（3 秒轮询，组件卸载即停），只读、不回写配置，
 *    所以输入框不会被轮询回包冲掉。
 *
 * 服务商列表 / 字段显隐全部由后端 status.providers 下发（fields / caps / defaults / hint），
 * 前端不写死 live_talking / vidu，以后加服务商只改后端。
 * 注：providers[].hint（「本机跑的 LiveTalking…」那类整段说明）2026-12-03 用户圈图后不再渲染，
 * 后端元数据留着（自定义服务商的配置文件里还会拿它写「用途：」）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { api } from '../lib/http';
import { useDhPreview } from '../lib/dh-preview.js';
import { useDhClone } from '../lib/dh-clone.js';
import { flushSave, modal, onEvent, state, toast } from '../lib/store.js';
import { clampInt, getPath, setPath } from '../lib/util';
/* 右栏「刷新预览」用的是 UiIcon（之前只写了标签没 import，按钮就成了空白方块） */
import UiIcon from '../components/UiIcon.vue';
import { ensureWallHub } from '../lib/videoWall';

/* ───────────── 配置读写（digital_human.*） ───────────── */
const cfgDh = () => (state.cfg && state.cfg.digital_human) || {};

function boolOf(field, dflt) {
  const v = getPath(state.cfg, 'digital_human.' + field);
  return v === undefined || v === null ? !!dflt : !!v;
}

function setDh(field, v) {
  setPath(state.cfg, 'digital_human.' + field, v);
}

/* 数字人 › 云端空闲挂断（2026-12 用户：「空闲挂断这个设置移动到数字人 Vidu 服务商设置页面」）：
 * 从「开播准备 › 回复设置 › 数字人回复」搬到 Vidu 的服务商详情。只有云端服务商（Vidu）读它——
 * 本机 LiveTalking 不按秒计费，改了也不影响。默认 15 秒（后端 DigitalHumanConfig 同步默认 15）。
 * 只在 Vidu 的详情里出这一格（模板里 v-if），字段本身仍是全局 digital_human.remote_idle_seconds。 */
const idleSeconds = computed(() => {
  const n = Number(getPath(state.cfg, 'digital_human.remote_idle_seconds'));
  return Number.isFinite(n) ? n : 15;
});

function updIdle(src) {
  const el = src && typeof src === 'object' && src.target ? src.target : null;
  /* 负值没有意义（后端秒数 <= 0 会被当成「不挂断」）；输入框的 min=0 挡不住手输 */
  const n = Math.max(0, clampInt(el ? el.value : src, 15));
  setDh('remote_idle_seconds', n);
  if (el) el.value = n;
}

/* ───────────── 录制数字人视频缓存（digital_human.auto_cache） ───────────── */
/* 开关就是 auto_cache：开着时每句实时播报顺手录一份 mp4 存进缓存，关掉纯实时。
 * 下面那行数字是缓存目录的现状（GET /digital-human/cache），让「开了到底有没有在录」
 * 一眼看得见——以前只能去「系统设置 › 缓存管理」里数。 */
const autoCacheOn = computed(() => boolOf('auto_cache', true));
const cacheInfo = ref({ files: 0, bytes: 0 });
const cacheBusy = ref(false);

function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return v + ' B';
  if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
  if (v < 1024 * 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + ' MB';
  return (v / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

async function loadCache() {
  if (cacheBusy.value) return;
  cacheBusy.value = true;
  try {
    const r = await api('GET', '/digital-human/cache');
    const files = Array.isArray(r && r.files) ? r.files : [];
    const stats = (r && r.stats) || {};
    cacheInfo.value = {
      files: files.length,
      bytes: Number(stats.bytes || files.reduce((sum, f) => sum + (Number(f && f.size) || 0), 0)) || 0,
    };
  } catch (err) {
    /* 数不出来不打扰主播：开关状态照样能改 */
  } finally {
    cacheBusy.value = false;
  }
}

function onAutoCacheChange(on) {
  setDh('auto_cache', !!on);
  if (on) {
    toast('已开启：数字人每念完一句都会顺手录一份缓存，下次同一句话直接播片', 'ok');
  } else {
    toast('已关闭录制：以后不再新增缓存（已有的缓存照常能用）', 'ok');
  }
  loadCache();
}

/* 某家服务商的字段：没有时给空串，交给 placeholder 提示出厂值 */
function svc(key, field) {
  if (!key) return '';
  const v = getPath(state.cfg, 'digital_human.services.' + key + '.' + field);
  return v === undefined || v === null ? '' : v;
}

function setSvc(key, field, v) {
  if (!key) return;
  setPath(state.cfg, 'digital_human.services.' + key + '.' + field, String(v === undefined || v === null ? '' : v));
  // 地址 / 形象 / 传输类型改了，之前的「检测通过」不再可信
  if (verified.value[key]) verified.value = { ...verified.value, [key]: false };
  streamOk.value = false;
}

/* ───────── 传输类型（画面通道：MJPEG / WebRTC） ─────────
 * 2026-12 用户：「也增加一个传输类型下拉框，支持 mjpeg 和 webRTC」。
 * 同一个引擎两种启动方式都能接（LiveTalking 带 --output mjpeg 就是 MJPEG 那条），
 * 所以这里让用户自己选，存进 services.<key>.stream；没选过就显示这家服务商的出厂默认
 * （后端 meta.stream，见 DigitalHuman.stream()）。 */
const streamOptions = [
  { value: 'mjpeg', label: 'MJPEG（引擎渲染一条，所有窗口共享同一份画面）' },
  { value: 'webrtc', label: 'WebRTC（每个窗口各建一条 PeerConnection）' },
];

/* 这一家现在实际走哪条通道：用户选过的优先，否则跟服务商出厂默认（和后端同一套优先级） */
function streamOf(key) {
  const stored = String(svc(key, 'stream') || '').toLowerCase();
  if (stored === 'mjpeg' || stored === 'webrtc') return stored;
  const row = providers.value.find((p) => p.key === key);
  return String((row && row.stream) || 'webrtc').toLowerCase() === 'mjpeg' ? 'mjpeg' : 'webrtc';
}

/* P1（2026-12）：WebRTC 的唯一会话由隐藏的直播窗口持有，预览只显示它推来的镜像。
 * 检测 / 启用 / 试一句之前确保这个 hub 窗口已开（没进过直播间页时 prewarmWall 还没跑）。 */
/* 只有 Electron 外壳才有隐藏的直播窗口当 hub（浏览器里没有 electronAPI.videoWall）：
 * 浏览器直接试说时仍走预览自己的 WebRTC 会话，不做镜像等待、也不本地放 wav。 */
const HAS_WALL_HUB = !!(typeof window !== 'undefined' && window.electronAPI && window.electronAPI.videoWall);
async function ensureMirrorHub(key) {
  if (!HAS_WALL_HUB) return false;
  const row = providers.value.find((x) => x.key === key);
  if (!row || !isLive(row) || row.kind === 'cloud') return false;
  if (streamOf(key) !== 'webrtc') return false;
  return ensureWallHub();
}

/* 等直播窗口把镜像帧送过来（最多 ms 毫秒）：试一句要投到 hub 那条会话上，太早会报「还没连上」。 */
async function waitMirrorFrame(key, ms = 6000) {
  if (streamOf(key) !== 'webrtc') return true;
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    try {
      const r = await api('GET', '/digital-human/mirror/status?provider=' + encodeURIComponent(key));
      if (r && r.hasFrame) return true;
    } catch (err) { /* 下一拍再问 */ }
    await new Promise((res) => setTimeout(res, 400));
  }
  return false;
}

/* 改通道 = 换一整条画面链路（<img> 与 PeerConnection 不能互换）：作废旧会话、重开预览 iframe，
 * 绿幕窗口那边心跳里看到 stream 变了会自己重开一次（wall.js 的 applyPulseDigital）。 */
function onStreamChange(v) {
  const key = cur.value && cur.value.key;
  if (!key) return;
  const mode = v === 'mjpeg' ? 'mjpeg' : 'webrtc';
  if (streamOf(key) === mode) return;
  setSvc(key, 'stream', mode);
  reloadPreview(true);
  toast(mode === 'mjpeg'
    ? '传输类型已改为 MJPEG：引擎需要带 --output mjpeg 启动，画面由客户端集中分发给所有窗口'
    : '传输类型已改为 WebRTC：引擎按默认（WebRTC）方式启动，每个窗口各连一条 PeerConnection', 'ok');
}

/* ───────────── 运行状态（10 秒兜底轮询） ─────────────
 * 数字人状态变化后端会发 WS（type=digital_human），下面 handleEvent 里会立刻补拉一次；
 * 定时器只当兜底，而且页面不可见 / 不在本页时一律不问（见 onScreen）。
 * 早先 3 秒、后来 5 秒，2026-12 用户看网络面板说请求太多，统一降到 10 秒。 */
const status = ref({});
let pollTimer = null;
let pollBusy = false;

/* 这块现在所在的两页都常驻了（App.vue 的 PINNED_TABS）：切到别的页签时 DOM 只是 display:none，
 * 组件不会卸载，5 秒轮询会一直跑。看不见就不问，回到这页时下一拍自然补上（另见下面的 nudge）。 */
function onScreen() {
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return false;
  if (String((state && state.tab) || '') !== 'settings') return false;
  return String((state && state.settingsTab) || 'model') === 'dh';
}

async function loadStatus() {
  if (pollBusy || !onScreen()) return;
  pollBusy = true;
  try {
    const r = await api('GET', '/digital-human');
    if (r && r.status) status.value = r.status;
  } catch (err) {
    /* 状态轮询失败不打扰主播：连不上时连接徽标自然显示「未连接」 */
  } finally {
    pollBusy = false;
  }
}

/* 数字人状态一变（连上 / 断开 / 换服务商 / 开始口播）后端就在 WS 上推一条 digital_human：
 * 收到就立刻补拉一次，主播不用盯着 10 秒的兜底轮询等。 */
let unsubStatus = null;
function onVisibility() {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') loadStatus();
}
onMounted(() => {
  loadStatus();
  loadCache();
  pollTimer = setInterval(loadStatus, 10000);   // 2026-11-28：3s → 5s；2026-12-05：再降到 10s（WS 已覆盖变化）
  unsubStatus = onEvent((msg) => {
    if (msg && msg.type === 'digital_human') loadStatus();
  });
  document.addEventListener('visibilitychange', onVisibility);
});

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
  if (unsubStatus) unsubStatus();
  unsubStatus = null;
  stopClonePoll();
  document.removeEventListener('visibilitychange', onVisibility);
});

/* 会话池（2026-12 用户：「数字人的会话是不过期的，能不有一个连接会话池，一直都能用」）：
 * 后端池里现在还能用的几条会话，一条一个 chip——播报 / 预览（每家一条）/ 通道（每路一条）。
 * 只展示前 8 位 id 和「多久没动过」，够判断「还热着没有」，也不用把整串 uuid 摊在界面上。 */
const poolChips = computed(() => {
  const pool = (status.value && status.value.sessionPool) || null;
  if (!pool) return [];
  const brief = (e, label) => ({
    key: label + '-' + String(e.sid || ''),
    label,
    sid: String(e.sid || '').slice(0, 8),
    idle: Math.round(Number(e.idle) || 0),
  });
  const out = [];
  if (pool.main) out.push(brief(pool.main, '播报'));
  for (const e of pool.previews || []) out.push(brief(e, '预览 · ' + (e.provider || '')));
  for (const e of pool.channels || []) out.push(brief(e, '通道 · ' + (e.provider || '')));
  return out;
});

/* 徽标跟配置里的开关走（点一下立刻变），status.enabled 只作老配置没这个键时的兜底 */
const enabledNow = computed(() => {
  const v = getPath(state.cfg, 'digital_human.enabled');
  if (typeof v === 'boolean') return v;
  return !!(status.value && status.value.enabled);
});

/* 连接错误只属于「当前启用」的那家：右栏在配置别家（比如还没启用的 LiveTalking）时，
 * 把 Vidu 的「先在数字人管理里填 Vidu 的数字人 id」挂在这里，用户只会以为自己在改的那家坏了。 */
const statusError = computed(() => (activeKey.value !== currentKey.value
  ? ''
  : String(status.value.error || status.value.onlineError || '').trim()));

const { previewBox, previewFrame, previewKey, verified, streamOk, previewErr, previewScale,
  previewNat, wallW, wallH, previewStageStyle, previewFrameStyle, fitPreview, reloadPreview,
  curPreviewSession, previewState, onPreviewMessage, startPreviewLive, clearPreviewNudge, showPreviewLive } = useDhPreview({
  getActiveKey: () => activeKey.value,
  getStatus: () => status.value,
  getCurLive: () => curLive.value,
  getCur: () => cur.value,
  getEnabledNow: () => enabledNow.value,
  loadStatus,
});

/* 切回「系统设置 › 数字人管理」时补两件事（这页常驻，回来不会再走 onMounted）：
 * ① 立刻拉一次运行状态，别等下一拍 5 秒；② 给预览 iframe 递一句 dh-preview-on —— 它可能
 * 因为我们被隐藏而被浏览器限流/暂停，这句话在 wall.js 里是幂等的（已连上就只重算显隐）。 */
watch([() => state.tab, () => state.settingsTab], ([tab, sub]) => {
  if (String(tab || '') !== 'settings' || String(sub || 'model') !== 'dh') return;
  loadStatus();
  /* 2026-12-05 用户：「数字人未启用的时候不用定时扫描 offer 接口」。
     没启用时切回本页不再给预览发 dh-preview-on（那会立刻试一次 /offer）；
     检测通过 / 启用服务商会自己发，不受这条限制。 */
  if (enabledNow.value || curPreviewSession.value) startPreviewLive();
});

/* ───────────── 服务商列表 ───────────── */
/* 兜底信息：只在第一份 status 还没到时用；正常都以 status.providers 为准 */
const FALLBACK = {
  live_talking: {
    label: 'LiveTalking', initial: 'L', color: '#e0483c', kind: 'local', kindLabel: '本地',
    caps: { live: true, preset: true, record: true }, fields: ['server_url', 'avatar_id'],
    avatarApi: true,
    /* 出厂走 WebRTC；传输类型下拉框能选成 MJPEG（引擎带 --output mjpeg 启动时） */
    stream: 'webrtc', streamable: true, streams: ['mjpeg', 'webrtc'],
  },
  vidu: {
    label: 'Vidu', initial: 'V', color: '#3b82f6', kind: 'cloud', kindLabel: '云端',
    caps: { preset: false, record: false }, fields: ['server_url', 'avatar_id', 'api_key', 'model'],
    /* 云端走自己的 RTC，没有「传输类型」这一说 */
    stream: 'webrtc', streamable: false, streams: ['mjpeg', 'webrtc'],
  },
};

const providers = computed(() => {
  const list = status.value && status.value.providers;
  if (Array.isArray(list) && list.length) return list;
  const services = (cfgDh().services) || {};
  /* 后端还没重启到新版本时（老 /api/digital-human 不带 providers、配置里也没有 services），
     至少把出厂两家列出来，别让左栏空着——两家的字段仍然走 FALLBACK。 */
  const keys = Object.keys(services).length ? Object.keys(services) : Object.keys(FALLBACK);
  return keys.map((key) => {
    const f = FALLBACK[key] || {};
    const box = services[key] || {};
    return {
      key,
      label: f.label || key,
      initial: f.initial || String(key).slice(0, 1).toUpperCase(),
      color: f.color || '#64748b',
      kind: f.kind || 'local',
      kindLabel: f.kindLabel || '本地',
      on: !!box.enabled,
      current: false,
      session: '',
      online: null,
      onlineError: '',
      caps: f.caps || { preset: false, record: false },
      avatarApi: !!f.avatarApi,
      stream: String(f.stream || 'webrtc'),
      streamable: !!f.streamable,
      streams: f.streams || ['mjpeg', 'webrtc'],
      defaults: {},
      fields: f.fields || ['server_url', 'avatar_id'],
      hint: '',
    };
  });
});

/* 2026-11-29 用户：区分「实时直播数字人」和「离线渲染」——caps.live 为真才算直播 */
const onlyLive = ref(false);
function isLive(p) {
  return !!(p && p.caps && p.caps.live);
}
const shownProviders = computed(() => (onlyLive.value ? providers.value.filter(isLive) : providers.value));
/* 当前选中这家有没有实时画面（离线渲染型只给占位说明） */
const curLive = computed(() => isLive(cur.value));

/* ───────────── 添加自定义数字人服务商 ───────────── */
const addOpen = ref(false);
const addName = ref('');
const addKind = ref('local');
const addUrl = ref('http://127.0.0.1:8010');
const addAvatar = ref('musetalk_avatar1');
function openAdd() {
  addOpen.value = true;
  addName.value = '';
  addKind.value = 'local';
  addUrl.value = 'http://127.0.0.1:8010';
  addAvatar.value = 'musetalk_avatar1';
}
function addProvider() {
  const name = String(addName.value || '').trim();
  if (!name) return;
  const key = 'dh_custom_' + Date.now().toString(36);
  if (!state.cfg.digital_human.custom_providers) state.cfg.digital_human.custom_providers = [];
  state.cfg.digital_human.custom_providers.push({
    key, name, kind: addKind.value,
    server_url: String(addUrl.value || '').trim(),
    avatar_id: String(addAvatar.value || '').trim(),
  });
  if (!state.cfg.digital_human.services) state.cfg.digital_human.services = {};
  state.cfg.digital_human.services[key] = {
    enabled: false,
    server_url: String(addUrl.value || '').trim(),
    avatar_id: String(addAvatar.value || '').trim(),
  };
  addOpen.value = false;
  sel.value = key;
  toast('已添加数字人服务商：' + name, 'ok');
}

/* 左栏当前选中项：默认跟当前激活的服务商走；点别家只换右栏，不改变激活服务商 */
const sel = ref('');
const currentKey = computed(() => String((status.value && status.value.provider) || cfgDh().provider || ''));
const activeKey = computed(() => sel.value || currentKey.value);

const cur = computed(() => providers.value.find((p) => p.key === activeKey.value) || null);

/* 某一家有没有勾「启用服务商」：以配置为准（点一下立刻变），status 下发的 on 只作老配置兜底。
 * 2026-12 用户：「首次进入数字人设置，应该所有的服务上都是未启用状态的」——出厂一家都不勾，
 * 所以下面「当前使用」徽标 / 开关 / 左栏 ON·OFF 全都得从这里读。 */
function svcOn(key) {
  if (!key) return false;
  const row = providers.value.find((p) => p.key === key);
  const stored = getPath(state.cfg, 'digital_human.services.' + key + '.enabled');
  return !!(stored === undefined ? (row && row.on) : stored);
}

/* 「当前使用」= 这家既是当前服务商、又真的启用了。一家都没启用时，谁都不该顶着这个徽标
 * （以前只看 provider，出厂 provider 默认 live_talking，界面上来就写「当前使用」）。 */
const isCurrent = computed(() => !!cur.value && cur.value.key === currentKey.value && svcOn(cur.value.key));

/* 「说明」弹窗：文案来自后端 providers[].about（功能 / 最低配置 / 优势 / 劣势）。
 * 自定义服务商没有 about，就按 caps 拼一段通用说明，别弹一个空框。 */
function aboutText(p) {
  const a = (p && p.about) || {};
  const lines = [];
  if (a.what) lines.push('用途：' + a.what);
  if (a.require) lines.push('最低配置 / 前置条件：' + a.require);
  if (a.pros) lines.push('优势：' + a.pros);
  if (a.cons) lines.push('劣势：' + a.cons);
  if (lines.length) return lines.join('\n\n');
  const caps = (p && p.caps) || {};
  const capsText = [
    caps.live ? '能实时投音频（边说边出画面）' : '',
    caps.record ? '能按会话录制（可预合成缓存）' : '',
    caps.render ? '离线渲染（单句几十秒到几分钟）' : '',
    caps.preset ? '支持预合成缓存' : '',
  ].filter(Boolean).join('、');
  lines.push('用途：' + String((p && p.hint) || '自定义数字人服务商（按 LiveTalking 协议对接）'));
  if (capsText) lines.push('能力：' + capsText);
  lines.push('说明：这是你自己添加的服务商，安装、模型和常驻都由你那边负责，本项目只按上面的地址去调用；'
    + '建议先用右上角「检测」确认能连上，再打开「启用服务商」。');
  return lines.join('\n\n');
}

async function showAbout() {
  const p = cur.value;
  if (!p) return;
  await modal({
    title: p.label + ' · 说明',
    text: aboutText(p),
    okText: '知道了',
    cancel: false,
    width: 560,
  });
}

function labelOf(key) {
  const hit = providers.value.find((p) => p.key === key);
  if (hit) return hit.label;
  return (FALLBACK[key] && FALLBACK[key].label) || key || '';
}


const onCount = computed(() => {
  const services = (cfgDh().services) || {};
  const keys = Object.keys(services);
  if (keys.length) return keys.filter((k) => services[k] && services[k].enabled).length;
  return providers.value.filter((p) => p.on).length;
});

const globalBadge = computed(() => (enabledNow.value ? '已启用 · ' + onCount.value + ' 个服务商' : '已关闭'));

/* 右栏字段：显隐只认后端下发的 fields，前端不猜某一家。
 * 这里只放「这个字段长什么样」（标签 / 等宽 / 密码框 / 提示），加新引擎不用改前端。 */
const showKey = ref(false);
const viduAvatarInput = ref(null);
const viduAvatarBusy = ref(false);
/* 后端下发的 fields 决定显示哪几格；旧后端还没带 avatar_name 时前端补上，
 * 否则「数字人名称」保存了却看不到（用户 2026-11-28 的反馈） */
const fieldList = computed(() => {
  const p = cur.value;
  if (!p) return [];
  const list = [...(p.fields || [])];
  if (p.key === 'vidu' && list.indexOf('avatar_name') < 0) {
    const at = list.indexOf('avatar_id');
    list.splice(at >= 0 ? at + 1 : list.length, 0, 'avatar_name');
  }
  /* 传输类型（MJPEG / WebRTC）：后端说这家有画面通道（streamable，即 transport=live 的实时
   * 服务商）才出这一格，位置紧跟「服务地址」——和地址一样属于「怎么连」。 */
  if (p.streamable && list.indexOf('stream') < 0) {
    const at = list.indexOf('server_url');
    list.splice(at >= 0 ? at + 1 : 0, 0, 'stream');
  }
  return list;
});

const FIELD_SPEC = {
  server_url: { label: '服务地址', mono: true },
  /* 传输类型：下拉框（见模板里 v-if="f === 'stream'" 那一支），不是输入框 */
  stream: { label: '传输类型' },
  avatar_id: { label: '数字人形象（avatar_id）' },
  avatar_name: { label: '数字人名称' },
  api_key: { label: '密钥（API Key）', mono: true, password: true },
  model: { label: '模型名称', mono: true },
  ref_image: { label: '参考图（人像）', mono: true },
  ref_video: { label: '参考视频 / 口播底片', mono: true },
  data_dir: { label: '数据目录（服务共享目录）', mono: true },
  prompt: { label: '画面描述（英文提示词）' },
};

function specOf(name) {
  return FIELD_SPEC[name] || { label: name };
}

function defaultOf(name) {
  const box = (cur.value && cur.value.defaults) || {};
  const v = box[name];
  return v === undefined || v === null ? '' : String(v);
}

function placeholderOf(name) {
  const preset = defaultOf(name);
  if (preset) return preset;
  if (name === 'ref_image') return '例如 D:\\assets\\host.png（正脸/半身图）';
  if (name === 'ref_video') return '例如 D:\\assets\\base.mp4（口播底片 / 模特视频）';
  if (name === 'data_dir') return '服务进程能看到的共享目录';
  if (name === 'api_key') return 'vda_xxx';
  return '';
}

function hintOf(name) {
  const p = cur.value;
  if (!p) return '';
  if (name === 'avatar_id' && p.key === 'vidu') {
    return '组件版要填「形象资产」的 avatar_id，不是数字人会话的 character_id；没有就点右边的「设置」上传正脸照创建一个。';
  }
  if (name === 'avatar_name') {
    return '给这个形象起个名字（例如「小雅」）：试一句默认填「测试数字人连接」，从「设置」里选形象时也会自动带过来。';
  }
  if (name === 'avatar_id') {
    if (p.kind === 'cloud') return '填 ' + p.label + ' 控制台里建的数字人 id / avatar_id，留空时播报会报「没填形象」。';
    if (p.caps && p.caps.render) return '这个引擎按「参考图 / 底片」出片，一般不用填；填了也不影响。';
    return '填服务端 data/avatars 下的目录名（例如 musetalk_avatar1 / xiaomei）；留空就用它启动时的 --avatar_id。改完保存会按新形象重连。';
  }
  if (name === 'stream') {
    return '要和引擎的启动参数一致：MJPEG = 它带 --output mjpeg 启动（引擎自己渲染一条，客户端分发给所有窗口，'
      + '多开预览 / 取景框 / 上播窗口不会互杀）；WebRTC = 默认启动方式（每个窗口各建一条 PeerConnection，最多 5 条）。'
      + '选错了这边连不上、画面出不来。';
  }
  if (name === 'api_key') return '只存在本机配置里，不经过第三方。';
  if (name === 'ref_image') return '一张正脸或半身人像（png/jpg），越清晰越稳；有脸的单人图。';
  if (name === 'ref_video') return '口播底片 / 模特视频：镜头里的人会按音频对口型，原画面保留。';
  if (name === 'data_dir') return '服务进程挂载的宿主目录：素材要写进去它才看得见（Duix 默认 D:\\duix_avatar_data\\face2face）。';
  if (name === 'prompt') return '这类引擎（Hallo3）要求一句英文画面描述，写「场景 + 人物 + 动作」即可。';
  if (name === 'model') return '调用这个服务商时原样带上；留空用对方的默认模型。';
  return '';
}

/* 该服务商的开关状态：以配置为准（打开 = 已切到这家） */
const curOn = computed(() => svcOn(cur.value && cur.value.key));

/* ───────────── 操作：检测 / 启用服务商 / 说一句 ───────────── */
const probing = ref('');

async function probe(key) {
  const provider = key || currentKey.value;
  if (!provider || probing.value) return null;
  probing.value = provider;
  try {
    /* 先落盘再检测：后端 probe 读的是配置（地址 / 形象），不是界面上的输入框 */
    await nextTick();
    await flushSave();
    const r = await api('POST', '/digital-human/probe', { provider });
    if (r && r.status) status.value = r.status;
    const probed = status.value.probed && status.value.probed.provider === provider
      ? status.value.probed : null;
    const row = (status.value.providers || []).find((p) => p.key === provider);
    const online = probed ? !!probed.online
      : (provider === status.value.provider ? !!status.value.online : !!(row && row.online));
    const onlineError = probed ? String(probed.error || '')
      : (provider === status.value.provider
        ? String(status.value.onlineError || '') : String((row && row.onlineError) || ''));
    if (!online) {
      verified.value = { ...verified.value, [provider]: false };
      await autoStopIfEnabled(provider, onlineError || '连不上数字人服务');
      return false;
    }
    verified.value = { ...verified.value, [provider]: true };
    /* 连上了就让右侧预览直接出画面（用户 2026-12：检测通过 = 预览里要有数字人） */
    await ensureMirrorHub(provider);
    showPreviewLive(provider);
    toast('检测通过：数字人服务已连上，右侧预览正在连画面', 'ok');
    return true;
  } catch (err) {
    verified.value = { ...verified.value, [provider]: false };
    await autoStopIfEnabled(provider, err.message);
    return false;
  } finally {
    probing.value = '';
  }
}

function onProviderSwitch(ev) {
  const key = cur.value ? cur.value.key : '';
  const on = !!(ev && ev.target && ev.target.checked);
  if (!key) return;
  /* 多通道（2026-12）：打开第二家、第三家时不该被「没先检测」挡住——打开后紧跟的 probe() 会
   * 立刻探一次并提示结果。只有这家探过且明确失败（verified === false）时才拦一下。 */
  if (on && verified.value[key] === false) {
    if (ev.target) ev.target.checked = false;
    toast('这家刚检测没通过，先把地址 / 形象填对再启用', 'err');
    return;
  }
  toggleProvider(key, on);
  if (!on) streamOk.value = false;
}

/* ── 「设置」弹窗（2026-11-28 用户要求：上传形象 / 读取形象合成一个弹窗，并加「数字人名称」）── */
const avatarDlg = ref(false);
const avatarForm = ref({ id: '', name: '', pick: '' });
const avatarOptions = ref([]);

function openAvatarDialog() {
  const key = cur.value ? cur.value.key : '';
  avatarForm.value = {
    id: String(svc(key, 'avatar_id') || ''),
    name: String(svc(key, 'avatar_name') || ''),
    pick: '',
  };
  avatarOptions.value = [];
  avatarDlg.value = true;
}

async function loadViduAvatars() {
  const provider = cur.value;
  if (!provider || provider.key !== 'vidu') return;
  try {
    const r = await api('GET', '/digital-human/vidu/avatars');
    const items = Array.isArray(r && r.items) ? r.items : [];
    avatarOptions.value = items.map((it) => ({
      value: String(it.id || ''),
      name: String(it.name || ''),
      label: (it.name ? it.name + ' · ' : '') + it.id,
    }));
    if (!items.length) toast('这个账号下还没有形象：先上传一张正脸照，会当场建一个', 'warn');
  } catch (err) {
    toast('读取 Vidu 形象失败：' + err.message, 'err');
  }
}

/* 选中已有形象：avatar_id 换掉，名称跟着变（用户要求「读取时，选择后数字人名称也变化」） */
function onPickAvatar(value) {
  avatarForm.value.pick = String(value || '');
  const hit = avatarOptions.value.find((o) => o.value === avatarForm.value.pick);
  if (!hit) return;
  avatarForm.value.id = hit.value;
  if (hit.name) avatarForm.value.name = hit.name;
}

async function saveAvatarDialog() {
  const provider = cur.value;
  if (!provider) return;
  setSvc(provider.key, 'avatar_id', String(avatarForm.value.id || '').trim());
  setSvc(provider.key, 'avatar_name', String(avatarForm.value.name || '').trim());
  await nextTick();
  await flushSave();
  avatarDlg.value = false;
  toast('数字人设置已保存', 'ok');
}

/* 上传一张正脸照到 Vidu 建「形象资产」，再自动填回 avatar_id */
function pickViduAvatarFile() {
  if (viduAvatarBusy.value) return;
  viduAvatarInput.value?.click();
}
async function onViduAvatarFile(ev) {
  const input = ev && ev.target;
  const file = input && input.files && input.files[0];
  if (input) input.value = '';
  if (!file) return;
  if (!/^image\//.test(file.type)) {
    toast('请选择图片文件（png / jpg / webp）', 'warn');
    return;
  }
  if (file.size > 20 * 1024 * 1024) {
    toast('图片太大：请控制在 20MB 以内', 'warn');
    return;
  }
  const provider = cur.value;
  if (!provider || provider.key !== 'vidu') return;
  viduAvatarBusy.value = true;
  try {
    const name = String((avatarDlg.value ? avatarForm.value.name : svc(provider.key, 'avatar_name')) || '').trim();
    const res = await fetch('/api/digital-human/vidu/avatar' + (name ? '?name=' + encodeURIComponent(name) : ''), {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'image/png' },
      body: file,
    });
    let data = null;
    try { data = await res.json(); } catch (err) { data = null; }
    if (!res.ok) throw new Error((data && (data.detail || data.error)) || ('HTTP ' + res.status));
    const aid = String((data && data.id) || '').trim();
    if (!aid) throw new Error('Vidu 没有返回形象 ID');
    /* 弹窗里上传：先把值填进表单，点「保存」再落盘；没开弹窗时直接写配置 */
    if (avatarDlg.value) {
      avatarForm.value.id = aid;
      const nm = String((data && data.name) || '').trim();
      if (nm) avatarForm.value.name = nm;
      toast('形象已创建：' + aid + '（点「保存」生效）', 'ok');
    } else {
      setSvc(provider.key, 'avatar_id', aid);
      const nm = String((data && data.name) || '').trim();
      if (nm) setSvc(provider.key, 'avatar_name', nm);
      await nextTick();
      await flushSave();
      toast('形象已创建，avatar_id 已填好：' + aid, 'ok');
    }
  } catch (err) {
    toast('上传形象失败：' + err.message, 'err');
  } finally {
    viduAvatarBusy.value = false;
  }
}


/* 打开 / 关掉一家「启用服务商」（2026-12 用户：「增加一个启用的数字人列表，列表也是复选，
 * 能通过多个数字人通道播放」——所以这里是各自独立的复选，不再互斥）：
 *   · 打开：只把这一家 enabled 置 true；当前 provider 那家要是没启用，就把 provider 挪到刚开的这家
 *     （provider 决定谁排第一、谁出声）；然后探一次连通性 + 右侧预览直接连画面。
 *   · 关掉：只把这一家置 false；一家都不剩时 digital_human.enabled=false。若关的正是 provider，
 *     把 provider 挪到剩下任意一家已启用的，避免配置里出现空 provider。
 * 「数字人素材」那一层用哪一家，是另一个开关（素材弹窗里的「数字人通道」单选，2026-12-03 起
 * 从复选改成单选；选哪家就等于把 provider 切到哪家）。 */
/* 2026-12 用户：「检测不通过，启动服务商自动停止」——任何入口的检测（手动点「检测」
 * 或打开「启用服务商」后的自动 probe）失败时，只要这家还开着，就立刻收回开关并落盘，
 * 避免界面显示已启用、实际连不上。未启用的只提示，不动配置。 */
async function autoStopIfEnabled(provider, reason) {
  const box = (cfgDh().services || {})[provider];
  if (!box || !box.enabled) {
    toast('检测没通过：' + reason, 'err');
    return false;
  }
  const name = labelOf(provider);
  await disableProvider(provider);
  streamOk.value = false;
  previewErr.value = '';
  toast('检测没通过，已自动停止启用「' + name + '」：' + reason, 'err');
  return true;
}

async function disableProvider(key) {
  setPath(state.cfg, 'digital_human.services.' + key + '.enabled', false);
  const services = cfgDh().services || {};
  const rest = Object.keys(services).filter((k) => services[k] && services[k].enabled);
  if (!rest.length) setPath(state.cfg, 'digital_human.enabled', false);
  else if (getPath(state.cfg, 'digital_human.provider') === key) {
    setPath(state.cfg, 'digital_human.provider', rest[0]);
  }
  await nextTick();
  await flushSave();
}

async function toggleProvider(key, on) {
  if (!key) return;
  if (!on) {
    await disableProvider(key);
    toast('已关掉 ' + labelOf(key), 'ok');
    return;
  }
  setPath(state.cfg, 'digital_human.services.' + key + '.enabled', true);
  const services = cfgDh().services || {};
  const curProvider = String(getPath(state.cfg, 'digital_human.provider') || '');
  const curService = services[curProvider];
  if (!curProvider || !curService || !curService.enabled) {
    setPath(state.cfg, 'digital_human.provider', key);
  }
  /* 去掉全局「启用数字人」开关后，打开某家「启用服务商」就等同于启用数字人 */
  setPath(state.cfg, 'digital_human.enabled', true);
  sel.value = key;
  const label = labelOf(key);
  await nextTick();
  await flushSave();
  /* 检测阶段不连流；真正启用后再让右侧预览连数字人，避免点「检测」就开始监听 */
  /* 本地实时服务商（live_talking，以及 stream=mjpeg 的 livestream_avatar）启用后都要连预览；
   * 云端（Vidu）不靠这条路出画面。 */
  /* 本地实时服务商（不管画面通道是 WebRTC 还是 MJPEG）启用后都要连预览；云端（Vidu）不靠这条路出画面。
   * 以前按「是不是 live_talking / 是不是 mjpeg」判，传输类型能改之后这两条都不准了。 */
  const metaOf = providers.value.find((x) => x.key === key);
  if (metaOf && isLive(metaOf) && metaOf.kind !== 'cloud') {
    await ensureMirrorHub(key);
    startPreviewLive();
  }
  /* 2026-12 用户：「检测不通过，启动服务商自动停止」——打开开关会立刻探一次，
   * 探不通就把刚打开的开关收回（并重新落盘），不能界面显示已启用、实际连不上。 */
  const probedOk = await probe(key);
  if (probedOk === false) {
    /* probe 失败时已经由 autoStopIfEnabled() 收回开关并提示，这里只要不再报「已启用」 */
    streamOk.value = false;
    previewErr.value = '';
    return;
  }
  if (probedOk === null) {
    toast('正在检测另一家，稍后点「检测」确认「' + label + '」是否可用', 'warn');
    return;
  }
  const services2 = cfgDh().services || {};
  const total = Object.keys(services2).filter((k) => services2[k] && services2[k].enabled).length;
  toast(total > 1 ? '已启用 ' + label + '（当前共 ' + total + ' 家，可同时启用多家）' : '已启用 ' + label, 'ok');
}

/* 2026-11-29 用户：所有数字人服务默认都填「测试数字人连接」 */
const sayText = ref('测试数字人连接');
const saying = ref(false);
const sayMsg = ref('');
const sayBad = ref(false);

/* 切到另一家就把上一家的试说结果清掉：否则 LiveTalking 的「没启用 / 没连上」会原样挂在
 * Vidu 的配置页上，看着像每一家都报了同一个错（2026-12 用户现场）。 */
watch(activeKey, () => {
  sayMsg.value = '';
  sayBad.value = false;
  /* 预览 iframe 会按 activeKey 重建：上一家的「已连上 / 连不上」不能挂到这一家头上 */
  streamOk.value = false;
  previewErr.value = '';
});

async function say() {
  const text = String(sayText.value || '').trim();
  if (!text || saying.value) return;
  saying.value = true;
  sayMsg.value = '';
  sayBad.value = false;
  try {
    /* 2026-11-29 用户：点「说这句」就让右侧预览发生口播，不要打开直播挂件。
       预览 iframe 建好的会话已经报给后端，后端会把音频投到那个会话（预览带 sound=1 有声）。 */
    /* 先把刚填的 avatar_id / 地址存盘：/digital-human/test 读的是后端配置，
       否则上传完立刻点「说这句」还会拿旧 ID 去建会话（avatar_id not found）。
       **先 nextTick 再 flush**：deep watch 要到下一个 tick 才把「有改动」标上，直接
       await flushSave() 会因为「没脏」当场返回，紧接着的请求后端还是读到上一版配置
       （2026-12 用户：「提示已自动保存，但试说还提示没填 id」）。 */
    await nextTick();
    await flushSave();
    /* P1（2026-12）：WebRTC 预览是镜像、没有自己的音轨——先让直播窗口连好并送帧，
     * 试一句的 wav 再由这里本地播放（MJPEG 仍由预览页的 PCM 出声，保持原样）。 */
    const webrtcLocal = !!(HAS_WALL_HUB && cur.value && cur.value.kind !== 'cloud' && isLive(cur.value)
      && streamOf(activeKey.value) === 'webrtc');
    if (webrtcLocal) {
      await ensureMirrorHub(activeKey.value);
      /* 2026-12：预览位在数字人未启用时不再自动拉镜像（否则每次进页面都冒出「数字人画面不可用」）。
         试一句需要预览登记 /mirror/watch 把服务商推给直播窗口，这里显式发一次预览请求。 */
      startPreviewLive();
      await waitMirrorFrame(activeKey.value, 6000);
    }
    /* 试的是右栏这家（activeKey），不是「当前启用」的那家：以前不带 provider，
     * 后端永远问当前启用的服务商，于是选中 LiveTalking 却弹 Vidu 的错误。 */
    const r = await api('POST', '/digital-human/test', { text, provider: activeKey.value });
    const who = (cur.value && cur.value.label) || (r && r.providerLabel) || '';
    sayMsg.value = '已试说（' + who + '）：' + String((r && r.text) || text);
    if (webrtcLocal && r && r.audioUrl) {
      try {
        const audio = new Audio(r.audioUrl);
        audio.play().catch(() => {});
      } catch (err) { /* 浏览器拦截自动播放时静默 */ }
    }
  } catch (err) {
    sayBad.value = true;
    const who = (cur.value && cur.value.label) || '';
    sayMsg.value = '试说失败' + (who ? '（' + who + '）' : '') + '：' + err.message;
    toast(sayMsg.value, 'err');
  } finally {
    saying.value = false;
  }
}
/* ───────────── 数字人克隆：状态与流程抽到 lib/dh-clone.js ───────────── */
const { CLONE_MAX, CLONE_MODELS, cloneDlg, cloneBusy, cloneMsg, cloneBad, cloneVideoInput, cloneWatch, cloneProvider, cloneTaskId, cloneProgress, cloneRunning, CLONE_WATCH_MAX_MS, cloneForm, emptyCloneForm, cloneFileLabel, openCloneDialog, closeCloneDialog, startClonePoll, stopClonePoll, pollCloneTask, pickCloneVideo, onCloneVideoFile, startClone, applyCloneAvatar } = useDhClone({ getCur: () => cur.value, svc, setSvc, fmtBytes, api, toast, flushSave });
</script>

<style scoped src="./DhChannelsView.css"></style>
