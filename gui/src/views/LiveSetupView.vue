<template>
  <!-- 开播准备：开播前在这里把「这一场怎么播」定好，直播中不再改。页内 3 个 tab：
       - 主播设置（host）：人设与提示词（系统提示词，常开）+ 示例对话 + 商品设置（本场商品，事实约束，可关）
       - 回复设置（reply）：原「AI 回复」页去掉人设 / 示例后的全部内容（回复策略、过滤、测试回复）
       - 礼物管理（gift）：礼物映射
       实时话术页与 AI 回复都只吃前两层：人设决定「谁在说」，商品决定「能说什么事实」。
       2026-12 用户：商品设置从独立 tab 并进主播设置（4 个 tab 变 3 个），合并后的页面自然滚动。 -->
  <div class="page active ls-page" :class="'ls-tab-' + tab">
    <div v-if="!ready" class="panel">
      <span class="panel-title">开播准备</span>
      <div class="hint">正在加载配置……</div>
    </div>

    <template v-else>
      <div class="ls-bar">
        <div class="seg">
          <button :class="{ active: tab === 'host' }" @click="tab = 'host'">主播设置</button>
          <button :class="{ active: tab === 'reply' }" @click="tab = 'reply'">回复设置</button>
          <button :class="{ active: tab === 'gift' }" @click="tab = 'gift'">
            礼物管理
            <span v-if="giftRuleCount" class="ls-tab-badge">{{ giftRuleCount }}</span>
          </button>
        </div>
        <span class="grow"></span>
        <span
          class="badge commerce-badge clickable"
          :class="commerce.enabled ? 'ok' : 'mute'"
          :title="commerce.enabled ? '本场商品已启用；点一下去主播设置里的商品设置' : '本场商品未启用：AI 回复与实时话术都不会出现价格 / 库存。点一下去主播设置里的商品设置'"
          role="button" tabindex="0"
          @click="openProductSetup" @keydown.enter="openProductSetup"
        >{{ commerce.enabled ? '商品已启用' : '商品未启用' }}</span>
      </div>

      <!-- ══════════════ Tab 1：主播设置（人设，系统提示词，常开；商品设置也在这支里） ══════════════ -->
      <!-- 2026-12 用户：「商品设置在人设和提示词卡片右侧，同一行」——主播设置这一支左右两列：
           左列 = 人设与提示词 + 示例对话，右列 = 商品设置（全局设置 + 本场商品两栏）。
           提示词内部仍是左侧三颗 tab / 右侧一个文本框。 -->
      <div v-if="tab === 'host'" class="ls-stack">
        <div class="ls-host-cols">
          <div class="ls-host-col">
          <div class="panel ls-panel">
            <span class="panel-title">
              人设与提示词
              <span class="actions">
                <span class="badge ok no-dot">系统提示词 · 常开</span>
                <!-- 2026-12 用户：查看最终提示词放到「恢复默认」前面，改成弹窗展示（正文区域自己滚） -->
                <button class="btn small" title="查看模型真正收到的整段提示词" @click="openPreview">查看最终提示词</button>
                <button class="btn small" @click="resetPrompt">恢复默认</button>
              </span>
            </span>

            <div class="ls-presets">
              <span class="ls-presets-label">快速套用</span>
              <div class="ls-presets-chips">
                <button v-for="p in PRESETS" :key="p.key" class="chip" @click="applyPreset(p)">{{ p.label }}</button>
              </div>
            </div>

            <!-- 三段提示词改成「左侧三颗 tab + 右侧文本框」（2026-12 用户要求）：点哪颗只显示哪一段的多行文本框 -->
            <div class="ls-prompt-wrap">
              <div class="ls-prompt-tabs" role="tablist" aria-label="提示词分段">
                <button
                  v-for="f in PROMPT_FIELDS"
                  :key="f.key"
                  type="button"
                  role="tab"
                  :aria-selected="promptTab === f.key"
                  :class="{ active: promptTab === f.key }"
                  @click="promptTab = f.key"
                >
                  <span class="ls-prompt-tab-label">{{ f.label }}</span>
                  <span class="ls-prompt-tab-count">{{ lenOf(ps[f.key]) }} 字</span>
                </button>
              </div>

              <div class="ls-prompt-main">
                <div
                  v-for="f in PROMPT_FIELDS"
                  :key="f.key"
                  v-show="promptTab === f.key"
                  class="ls-field ls-prompt-pane"
                  :data-prompt="f.key"
                  role="tabpanel"
                >
                  <textarea v-model="ps[f.key]" rows="10" :placeholder="f.placeholder"></textarea>
                  <div class="ls-tip">{{ f.tip }}</div>
                </div>
              </div>
            </div>
          </div>

          <div class="panel ls-panel">
            <span class="panel-title">
              示例对话
              <span class="actions">
                <span class="hint">{{ examples.length }}/{{ EXAMPLE_LIMIT }} 组</span>
                <button class="btn small" @click="addExample">新增一组</button>
                <button v-if="examples.length" class="btn small" @click="clearExamples">清空</button>
              </span>
            </span>
            <!-- 2026-12 用户：这段说明去掉（头像/组数徽标和「新增一组」已经说明用法） -->
            <div v-if="!examples.length" class="empty" style="padding: 14px">
              <div class="t">还没有示例对话</div>
              <div class="s">点右上角「新增一组」，例如观众「这个能便宜点吗」→ 主播「已经是最低价啦，今天拍下就发」</div>
            </div>
            <template v-else>
              <div class="ls-ex-head">
                <span></span>
                <span>观众问</span>
                <span></span>
                <span>主播答</span>
                <span></span>
              </div>
              <div v-for="(ex, i) in examples" :key="i" class="ls-ex-row">
                <span class="ls-ex-no">{{ i + 1 }}</span>
                <input v-model="ex.user" placeholder="观众说：这个能便宜点吗" spellcheck="false" />
                <span class="ls-ex-arrow">→</span>
                <input v-model="ex.assistant" placeholder="主播答：已经是最低价啦，今天拍下就发" spellcheck="false" />
                <button class="btn small" @click="removeExample(i)">删除</button>
              </div>
            </template>
          </div>
          </div><!-- /.ls-host-col：左列 = 人设与提示词 + 示例对话 -->

          <!-- ══════════════ 商品设置（2026-12 从独立 tab 并入主播设置；再放到人设卡片右侧同一行） ══════════════ -->
          <!-- 2026-12 用户：新增 / 编辑商品改成弹窗——右列现在是「全局设置」卡片 + 本场商品清单，
               点「新增商品」或行内编辑图标开弹窗；不再常驻表单。 -->
          <div class="ls-host-col ls-host-side">
          <div ref="prodHead" class="ls-prod-head">
            <span class="ls-prod-head-title">商品设置</span>
            <span class="hint">给 AI 回复和实时话术提供本场商品事实；总闸关着就整段不带商品信息</span>
          </div>

        <!-- 一张卡片，和下面「本场商品」同一种面板：带标题、白底（用户要求「也要像本场商品一样有标题，
             元素放到白色背景」）。上面是「提示词里放多少商品」三个参数，下面是总闸，
             中间一条细线隔开——同属「本场商品怎么进提示词」。2026-12 用户：标题改为「全局设置」、卡片加高 -->
        <div class="panel ls-cfg-card">
          <span class="panel-title" title="全局设置：这张卡决定商品信息怎么进提示词：能放多少字、几件、说不准时念哪句，以及这场开不开、给谁用">
            全局设置
          </span>
        <!-- 第 1 行：提示词里放多少商品。兜底话术是要念的整句，用多行文本框，行数跟着内容长 -->
        <div class="ls-cfg-row">
          <label class="ic" title="拼进提示词的商品段最多多少字，超出就按讲解顺序截断">
            <span>商品段字数上限</span>
            <input :value="commerce.max_chars" type="number" min="0" step="50" placeholder="600"
              @change="updInt(commerce, 'max_chars', $event, 600)" />
          </label>
          <span class="cfg-sep"></span>
          <label class="ic" title="一次最多带几件商品进提示词，超出的排在后面不参与">
            <span>最多带几件</span>
            <input :value="commerce.max_products" type="number" min="1" step="1" placeholder="5"
              @change="updInt(commerce, 'max_products', $event, 5)" />
          </label>
          <!-- 2026-12 用户：「兜底话术输入再下一行」——去掉参数行之间的竖线，让它在下面单独占一整行 -->
          <label class="ic grow ls-fallback-field" title="护栏命中（报了商品卡里没有的价格 / 卡片没写库存却说「最后 N 件」）时，整句换成这句；最多 100 字">
            <span>兜底话术</span>
            <input :value="commerce.fallback_line" class="grow" :maxlength="FALLBACK_MAX" placeholder="具体价格和库存以购物车为准哈" spellcheck="false" @input="onFallbackInput" />
            <span class="ls-cfg-count">{{ lenOf(commerce.fallback_line) }}/{{ FALLBACK_MAX }}</span>
          </label>
        </div>

        <!-- 第 2 行：总闸（同一张卡片的下半截，细线分隔）。2026-12 用户：去掉「用于 AI 回复 / 用于实时话术」
             两个控制组件——总闸一开，AI 回复与实时话术都会自动带本场商品信息 -->
        <div class="ls-scope-all">
          <label class="switch" title="总闸：关掉后本场商品信息不进 AI 回复、也不进实时话术（商品还留着，下次开播再打开）">
            <input v-model="commerce.enabled" type="checkbox" /><span class="track"></span><b>本场启用商品信息</b>
          </label>
          <span class="ls-gate-state">{{ commerceStateText }}</span>
        </div>
        </div>

        <!-- 2026-12 用户：新增 / 编辑商品改成弹窗，商品列表不再和表单并排 -->
        <div class="panel ls-panel ls-prod-left">
            <span class="panel-title">
              本场商品
              <span class="actions">
                <span class="badge no-dot" :class="commerce.enabled ? 'ok' : 'mute'">{{ commerce.enabled ? '已启用' : '未启用' }}</span>
                <button class="btn small" @click="newProduct">新增商品</button>
              </span>
            </span>

            <!-- 四列：主图 / 描述 / 状态 / 操作。顺序就是进提示词的顺序，所以上移下移和删除都放在操作列 -->
            <div v-if="products.length" class="prod-head">
              <span class="c-thumb">主图</span>
              <span class="c-desc">描述</span>
              <span class="c-state">状态</span>
              <span class="c-ops">操作</span>
            </div>
            <div class="prod-list">
              <div v-if="!products.length" class="empty" style="padding: 14px">
                <div class="t">还没有商品</div>
                <div class="s">点「新增商品」打开弹窗，至少填商品名和价格后保存；「在售」的才会进提示词。</div>
              </div>
              <div v-for="(p, i) in products" :key="p.id" class="prod-row" :class="{ off: !p.active, editing: editingId === p.id }">
                <!-- 2026-12 用户：「商品列表，有图显示图，视频显示视频，列就为主图」——主图列：有图显示图（优先），没图有视频显示视频（首帧），都没有写「无图」 -->
                <span class="prod-thumb" title="主图（点开弹窗编辑）" @click="editProduct(p)">
                  <img v-if="p.image" :src="productImageUrl(p.image)" alt="主图" loading="lazy" />
                  <video v-else-if="p.video" :src="productVideoUrl(p.video) + '#t=0.1'" muted playsinline preload="metadata"></video>
                  <span v-else class="prod-thumb-empty">无图</span>
                </span>
                <span class="prod-main" title="点开弹窗编辑" @click="editProduct(p)">
                  <span class="prod-order">{{ i + 1 }}</span>
                  <span class="prod-text">
                    <span class="prod-name">{{ p.name }}</span>
                    <span class="prod-meta">{{ p.link_no ? p.link_no + ' 号链接' : '未设链接号' }} · {{ priceText(p) }}{{ p.stock_text ? ' · ' + p.stock_text : '' }}{{ p.image ? ' · 有图' : '' }}{{ p.video ? ' · 有视频' : '' }}</span>
                  </span>
                </span>
                <span class="prod-state" :title="p.active ? '在售：这件会进提示词' : '停售：留在列表里，但不进提示词'">
                  <label class="switch"><input :checked="p.active" type="checkbox" @change="toggleActive(p)" /><span class="track"></span></label>
                </span>
                <span class="prod-ops">
                  <button class="btn small icon" :title="'编辑「' + p.name + '」'" aria-label="编辑商品" @click.stop="editProduct(p)">
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M12 20h9" /><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                    </svg>
                  </button>
                  <button class="btn small icon" :disabled="i === 0" title="上移（排在前面的先进提示词）" @click="moveProduct(i, -1)">↑</button>
                  <button class="btn small icon" :disabled="i === products.length - 1" title="下移讲解顺序" @click="moveProduct(i, 1)">↓</button>
                  <button class="btn small icon danger" :title="'删除「' + p.name + '」（不用先点开它）'" @click.stop="deleteRow(p)">
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M4 7h16" /><path d="M9.5 7V5.2h5V7" /><path d="M6.5 7l.9 12.1A1.9 1.9 0 0 0 9.3 21h5.4a1.9 1.9 0 0 0 1.9-1.9L17.5 7" /><path d="M10 11v6M14 11v6" />
                    </svg>
                  </button>
                </span>
              </div>
            </div>

            <!-- 这里原来还挂着「刷新商品上下文 + 一段原始上下文预览」，用户 2026-12 要求去掉：
                 那段是给模型看的拼装结果，主播看它没有意义；真正想确认「模型收到什么」就看
                 「主播设置 › 查看最终提示词」，那里是整段拼好的。 -->
          </div>

          </div><!-- /.ls-host-side：右列 = 商品设置 -->
        </div><!-- /.ls-host-cols -->
      </div>
      <!-- ══════════════ Tab 2：回复设置 ══════════════
           2026-12 用户给的版式，2026-11-27 再调整：现在是两栏（原来右边的设置挪到了左侧）——
             左 = 回复策略 → 随机插播 → 播报间隔；右 = 过滤规则 / 插播文本 / 关键词回复。
           三栏由 .rs-grid 排，AiView / BcSettings 的根与它们原来的左右栏 display:contents 拆平，
           卡片直接成为网格项（见下面 .rs-grid 的 :deep 规则）。 -->
      <div v-else-if="tab === 'reply'" class="ls-embed rs-page">
        <div class="rs-grid">
          <AiView />
          <BcSettings />
        </div>
      </div>
      <!-- ══════════════ Tab 3：礼物管理 ══════════════ -->
      <div v-else class="ls-embed">
        <BcGiftRules />
      </div>
    </template>

    <!-- 最终提示词弹窗：一整段纯文本，模型收到的就是这些字，不再拆成一堆卡片；
         弹窗高度有限，提示词放在自己的滚动区域里，长文案不会把标题栏 / 关闭按钮顶走 -->
    <div v-if="showPreview" class="modal-mask" @click.self="closePreview">
      <div class="modal ls-final-dialog" role="dialog" aria-modal="true" aria-label="最终提示词">
        <div class="modal-head">
          最终提示词
          <button class="close" title="关闭" @click="closePreview">×</button>
        </div>
        <div class="modal-body">
          <div class="hint">共 {{ previewChars }} 字（约 {{ previewTokens }} token）：模型真正收到的就是下面这一段，已按发送顺序拼好。</div>
          <pre class="preview ls-final-prompt">{{ previewText }}</pre>
          <div v-if="previewNotes.length" class="hint preview-notes">{{ previewNotes.join(' · ') }}</div>
        </div>
        <div class="modal-foot">
          <button class="btn" @click="closePreview">关闭</button>
        </div>
      </div>
    </div>

    <!-- 新增 / 编辑商品弹窗（2026-12 用户：新增商品和编辑商品用弹窗；列表上的编辑图标也开它） -->
    <div v-if="prodDialog" class="modal-mask ls-prod-mask" @click.self="closeProductDialog">
      <div class="modal ls-prod-dialog" role="dialog" aria-modal="true" :aria-label="editingId === 'new' ? '新增商品' : '编辑商品'">
        <div class="modal-head">
          <span>{{ editingId === 'new' ? '新增商品' : '编辑商品' }}</span>
          <span v-if="editingId !== 'new'" class="ls-form-cur">{{ form.name || '未命名' }}</span>
          <span v-if="dirty" class="badge warn no-dot">未保存</span>
          <button class="close" title="关闭" @click="closeProductDialog">×</button>
        </div>
        <div class="modal-body">
                <div class="ls-form-sec">
                  <div class="ls-form-title">基本信息<span class="ls-form-note">别名写主播口头怎么叫，模型靠它对上这件商品</span></div>
                  <div class="form-grid ls-fg ls-fg-basic">
                    <div class="field">
                      <div class="fld-head"><span class="lbl">商品名</span><span class="cnt req">必填</span></div>
                      <input ref="nameInput" v-model="form.name" placeholder="例如：新疆灰枣 500g" spellcheck="false" />
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">别名 / 关键词</span><span class="cnt" title="顿号或空格分隔">顿号或空格分隔</span></div>
                      <input v-model="form.alias" placeholder="灰枣、红枣、大枣" spellcheck="false" />
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">链接号</span><span class="cnt" title="对应讲解顺序里的按钮号">按钮号</span></div>
                      <input v-model="form.link_no" placeholder="1" spellcheck="false" />
                    </div>
                    <!-- 商品是常驻的、不分场次：一件商品自己的状态就是「在售 / 停售」，新增和编辑都在这里标 -->
                    <div class="field sale-field">
                      <div class="fld-head"><span class="lbl">售卖状态</span><span class="cnt" title="停售的仍留在列表里，只是不进提示词、不参与讲解">停售也留着</span></div>
                      <label class="switch ls-sale" :class="{ on: form.active }">
                        <input v-model="form.active" type="checkbox" /><span class="track"></span>
                        <span>{{ form.active ? '在售 · 进提示词' : '停售 · 不进提示词' }}</span>
                      </label>
                    </div>
                  </div>
                </div>

                <div class="ls-form-sec">
                  <div class="ls-form-title">商品图 / 视频<span class="ls-form-note">上传后随商品保存；图片建议 1:1，视频建议 9:16</span></div>
                  <div class="form-grid ls-fg ls-fg-media">
                    <div class="field">
                      <div class="fld-head"><span class="lbl">商品图</span><span class="cnt">点击占位符上传</span></div>
                      <div
                        class="ls-media-slot"
                        :class="{ has: !!form.image, busy: uploadingImage }"
                        role="button"
                        tabindex="0"
                        title="点击上传 / 更换商品图"
                        @click="pickProductImage"
                        @keydown.enter="pickProductImage"
                      >
                        <img v-if="form.image" :src="productImageUrl(form.image)" alt="商品图" />
                        <span v-else-if="uploadingImage" class="ls-media-empty">上传中…</span>
                        <span v-else class="ls-media-empty">点击上传商品图</span>
                        <span v-if="form.image && !uploadingImage" class="ls-media-hint">点击更换</span>
                      </div>
                      <button v-if="form.image" class="ls-media-remove" @click.stop="clearProductImage">移除商品图</button>
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">商品视频</span><span class="cnt">点击占位符上传</span></div>
                      <div
                        class="ls-media-slot"
                        :class="{ has: !!form.video, busy: uploadingVideo }"
                        role="button"
                        tabindex="0"
                        title="点击上传 / 更换商品视频"
                        @click="pickProductVideo"
                        @keydown.enter="pickProductVideo"
                      >
                        <video
                          v-if="form.video"
                          :src="productVideoUrl(form.video)"
                          controls
                          preload="metadata"
                          @click.stop
                        ></video>
                        <span v-else-if="uploadingVideo" class="ls-media-empty">上传中…</span>
                        <span v-else class="ls-media-empty">点击上传商品视频</span>
                        <span
                          v-if="form.video && !uploadingVideo"
                          class="ls-media-hint is-btn"
                          @click.stop="pickProductVideo"
                        >点击更换</span>
                      </div>
                      <button v-if="form.video" class="ls-media-remove" @click.stop="clearProductVideo">移除商品视频</button>
                    </div>
                  </div>
                </div>

                <div class="ls-form-sec">
                  <div class="ls-form-title">价格与库存<span class="ls-form-note">这里写的价格就是护栏的允许值</span></div>
                  <div class="form-grid ls-fg ls-fg-price">
                    <div class="field">
                      <div class="fld-head"><span class="lbl">售价（元）</span><span class="cnt">必填</span></div>
                      <input v-model="form.price" placeholder="39.9" spellcheck="false" />
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">日常价（元）</span><span class="cnt">可不填</span></div>
                      <input v-model="form.original_price" placeholder="59.9" spellcheck="false" />
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">库存说法</span><span class="cnt" title="留空则不许说库存">留空不许说</span></div>
                      <input v-model="form.stock_text" placeholder="现货 200 单" spellcheck="false" />
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">规格</span><span class="cnt">500g / 袋</span></div>
                      <input v-model="form.spec" placeholder="500g / 袋，两袋装" spellcheck="false" />
                    </div>
                    <div class="field promo-field">
                      <div class="fld-head"><span class="lbl">优惠</span><span class="cnt" title="拍下立减、赠品等">拍下立减、赠品</span></div>
                      <input v-model="form.promo" placeholder="拍 2 发 3" spellcheck="false" />
                    </div>
                  </div>
                </div>

                <div class="ls-form-sec">
                  <div class="ls-form-title">卖点与问答<span class="ls-form-note">模型只会照这里写的说，没写的不会编</span></div>
                  <div class="form-grid ls-fg ls-fg-duo">
                    <div class="field">
                      <div class="fld-head"><span class="lbl">卖点</span><span class="cnt">每行一条</span></div>
                      <textarea v-model="form.selling_points" rows="4" placeholder="皮薄肉厚，核小&#10;产地直发，坏果包赔"></textarea>
                    </div>
                    <div class="field">
                      <div class="fld-head"><span class="lbl">常见问题</span><span class="cnt">格式：问题 → 答案</span></div>
                      <textarea v-model="form.faq" rows="4" placeholder="怎么发货？ → 48 小时内发出&#10;甜不甜？ → 甜度 20 以上"></textarea>
                    </div>
                  </div>
                </div>

                <!-- 备注自成一段：它明确不进提示词，和上面三段「模型会照说的」分开，别混在一起填 -->
                <div class="ls-form-sec">
                  <div class="ls-form-title">备注<span class="ls-form-note">不进提示词，只有自己看</span></div>
                  <div class="field">
                    <textarea v-model="form.notes" rows="2" placeholder="供应商、佣金、返场要不要讲……"></textarea>
                  </div>
                </div>
        </div>
        <div class="modal-foot">
          <span class="ls-dlg-hint">只有「在售」的才进提示词</span>
          <span class="grow"></span>
          <button class="btn" @click="closeProductDialog">取消</button>
          <button class="btn primary" :disabled="saving" @click="saveProduct">{{ saving ? '保存中…' : '保存商品' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/* 开播准备页：把「人设」「本场商品」从系统设置与散落的开关里收进来，成为直播前的一步。
 *
 * 为什么拆两层：
 * - 人设（role_prompt / room_info / forbidden_words / examples）是**系统提示词**，常开，
 *   回复、话术、改写、测试四个场景都无条件吃（src/app/ai/services/ai_client.py 的
 *   persona_head / forbidden_block）；它回答的是「谁在说、怎么说话、不许说什么」。
 * - 商品是**事实约束**，可关（commerce.enabled），因为不是每场都带货；它回答的是「能报什么价、
 *   有什么卖点」，只在开启时追加到提示词里，并受 max_chars / max_products 限制。
 * 2026-12 用户：两个通道勾选（inject_replies / inject_scripts）已从界面去掉——总闸一开，
 * AI 回复与实时话术都会自动带本场商品信息（后端也不再读 inject_*，旧字段只为老配置兼容保留）。
 *
 * 配置全部直接绑 state.cfg（ai.prompt_settings.* / commerce.*），App.vue 的 installAutoSave 会
 * 700ms 防抖落盘；商品本身是独立资源，走 /products 接口即时落库，所以列表操作立刻生效。
 * 提示词预览不在这里抄拼装逻辑：商品段直接问 GET /products/context（后端同一函数算的）。 */
import { computed, nextTick, onMounted, ref } from 'vue';
import { modal, state, toast } from '../lib/store';
import { api } from '../lib/http';
import { clampInt } from '../lib/util';
import { pickFile, uploadImage, uploadVideo } from '../lib/media.js';
import { imagePreviewOf } from '../lib/previewCache.js';
import AiView from './AiView.vue';
import BcSettings from '../components/BcSettings.vue';
import BcGiftRules from '../components/BcGiftRules.vue';

const cfg = computed(() => state.cfg || {});
/* 页内三个 tab 存 state.liveTab（不是本地 ref）：这样 App.vue 的 goto('live:reply')
 * 和「上次停在 AI 回复页」的老 localStorage 值都能直接落到「回复设置」子页签。
 * 2026-12 商品设置并进主播设置后，'product'、'material' 这些旧值都不再是 tab 值，一律落到主播设置。 */
const tab = computed({
  get: () => {
    const v = state.liveTab;
    return v === 'reply' || v === 'gift' ? v : 'host';
  },
  set: (v) => {
    state.liveTab = v;
  },
});

/* 2026-12 用户：「把商品设置界面移动到主播设置中」——页头那颗「商品已启用 / 商品未启用」徽章
 * 改成页内快捷入口：切到主播设置，再滚到商品设置那一段（tab 用 v-if，切过去后节点才存在，所以 nextTick 再滚）。 */
const prodHead = ref(null);
function scrollToProduct() {
  const el = prodHead.value;
  if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
function openProductSetup() {
  if (tab.value === 'host') {
    scrollToProduct();
    return;
  }
  tab.value = 'host';
  nextTick(scrollToProduct);
}
const ready = computed(() => !!(state.cfg && state.cfg.ai && state.cfg.ai.prompt_settings && state.cfg.ai_reply));

/* 礼物管理 tab 上那个小数字：**当前直播源已启用**的礼物映射数。
 * 2026-12 用户：原来显示的是所有源加起来的条数（选了「演示数据」也显示 116），
 * 和右边表格对不上；现在跟着当前源走，默认不启动的那批不计入。 */
const giftRuleCount = computed(() => {
  const list = (state.cfg && state.cfg.gift_rules) || [];
  if (!Array.isArray(list)) return 0;
  const alias = { douyin_web: 'douyin', kspdd: 'kuaishou' };
  const cur = String(state.giftSource || (state.cfg.sources && state.cfg.sources.current) || '').toLowerCase();
  const now = alias[cur] || cur;
  return list.filter((rule) => {
    if (rule.enabled === false) return false;
    const src = String(rule.source || '').toLowerCase();
    const key = alias[src] || src;
    return !key || key === now;
  }).length;
});

/* 人设与提示词：对象缺字段时补一份（老配置可能没有 examples） */
const ps = computed(() => {
  const ai = state.cfg.ai;
  if (!ai.prompt_settings) ai.prompt_settings = { role_prompt: '', room_info: '', forbidden_words: '', examples: [] };
  if (!Array.isArray(ai.prompt_settings.examples)) ai.prompt_settings.examples = [];
  return ai.prompt_settings;
});

/* 三段提示词（2026-12 用户：「人设与说话方式、直播间介绍、禁止事项 ... 增加三个 tab，
 * 点击那个才显示那个的多文本输入框」）：标签 / 占位 / 说明都收在这张表里，模板渲染三颗 tab + 三块 pane（v-show 互斥）。
 * key 就是 ai.prompt_settings 里的字段名；tab 切换只改 promptTab（不拆/不改配置结构）。 */
const PROMPT_FIELDS = [
  {
    key: 'role_prompt',
    label: '人设与说话方式',
    placeholder: '你是资深的电商带货主播，说话热情自然、一句话点出卖点并引导下单。',
    tip: '写「你是谁、怎么说话」：身份、语气、口头禅、怎么跟观众互动。这段永远排在最前面发送；具体商品和价格别写这儿。',
  },
  {
    key: 'room_info',
    label: '直播间介绍',
    placeholder: '只写定位与背景：这个直播间是干什么的、观众是谁、这场播什么方向。',
    tip: '只写定位与背景：这个直播间是干什么的、观众是谁、这场播什么方向。价格、库存、发货时效别写这里——那是「本场商品」的事实卡管的，两处都写模型会按这里的旧价说。',
  },
  {
    key: 'forbidden_words',
    label: '禁止事项',
    placeholder: '禁止涉及医疗功效、绝对化用语、贬低同行。',
    tip: '写不能碰的话题、用词和承诺（医疗功效、绝对化用语、贬低同行……）。这段在提示词里永远排在最后发送，「演示数据」的弹幕也按这里的词来问。',
  },
];
/* 默认显示第一段；只是界面状态，不进配置、不上传 */
const promptTab = ref('role_prompt');

/* 兜底话术输入框：最多 100 字（2026-12 用户「文本输入框要控制长度」）；与后端 CommerceConfig 的截断上限一致 */
const FALLBACK_MAX = 100;

/* 商品开关与限制：后端 GET /config 已经下发整份 commerce，老配置（字段缺失）在这里补齐默认值 */
const commerce = computed(() => {
  if (!state.cfg.commerce) {
    state.cfg.commerce = { enabled: false, inject_replies: true, inject_scripts: true, max_chars: 600, max_products: 5, fallback_line: '' };
  }
  const c = state.cfg.commerce;
  /* 老配置里超长的兜底话术也截到上限，保存时自然落盘；其它字段不动 */
  if (String(c.fallback_line || '').length > FALLBACK_MAX) {
    c.fallback_line = String(c.fallback_line).slice(0, FALLBACK_MAX);
  }
  return c;
});

function lenOf(text) {
  return String(text || '').length;
}

/* 兜底话术输入：输入 / 粘贴 / 输入法提交都一次性截到 100 字（maxlength 只是浏览器层的第一道） */
function onFallbackInput(e) {
  const raw = String(e.target.value || '');
  const v = raw.slice(0, FALLBACK_MAX);
  if (raw !== v) e.target.value = v;
  commerce.value.fallback_line = v;
}

/* ───────────── 出厂默认与预设（原 AiView 里整块搬过来，文案一字未改） ───────────── */
const FALLBACK_DEFAULTS = {
  role_prompt: '你是一个资深的电商带货主播，回复要自然、简洁、能促成互动。',
  room_info: '直播间定位：新手带货直播，主打物美价实、互动感强。',
  forbidden_words: '禁止涉及敏感、违规、医疗承诺、夸大宣传等内容。',
};

const promptDefaults = computed(() => {
  const d = (state.meta && state.meta.aiPromptDefaults) || {};
  return {
    role_prompt: d.role_prompt || FALLBACK_DEFAULTS.role_prompt,
    room_info: d.room_info || FALLBACK_DEFAULTS.room_info,
    forbidden_words: d.forbidden_words || FALLBACK_DEFAULTS.forbidden_words,
  };
});

const PRESETS = [
  {
    key: 'seller',
    label: '带货主播',
    role_prompt: '你是资深的电商带货主播，说话热情自然、简洁有力。观众问什么就先答什么，一条回复只讲一个卖点，讲完就停；不要每句都喊「看这款」「去拍」「点小黄车」。',
    room_info: '直播间定位：新手带货直播，主打物美价实、互动感强，主推xxx商品。',
    forbidden_words: '禁止涉及敏感、违规、医疗承诺、夸大宣传、绝对化用语等内容。\n- 不要每句都喊「看这款」「这个」「去拍」，同一条回复里这类词最多出现一次\n- 不要连续几条用同一个开头或结尾',
  },
  {
    key: 'expert',
    label: '专业讲解',
    role_prompt: '你是产品讲解型主播，语气专业克制。先正面回答问题，再给一句话建议，不确定的直接说「这个我确认下」；不夸大、不硬推、不喊带货口号。',
    room_info: '直播间定位：xxx商品讲解，观众以比价、问参数、问售后为主。',
    forbidden_words: '禁止承诺绝对效果、禁止贬低同行品牌、禁止透露未公开价格与内部信息。\n- 不用「看这款」「最后几件」「错过就没了」这类催促话术\n- 不要连续几条用同一个开头或结尾',
  },
  {
    key: 'chat',
    label: '轻松陪聊',
    role_prompt: '你是亲和力强的陪聊型主播，回复口语化、有情绪、偶尔开个玩笑。观众说什么就接什么，把话题留在聊天里；不推销、不引导看款、不提「这款」「这个」「链接」。',
    room_info: '直播间定位：晚间闲聊，氛围轻松，以涨粉、养互动为主。',
    forbidden_words: '禁止讨论政治、宗教与个人隐私，禁止承诺中奖、返现或额外赠品。\n- 有表情符的时候不用回复\n- 不出现「这款」「这个」「看款」「瞅瞅」「链接」「去拍」这类引导词，不引导下单\n- 商品问题只回答、不主动推销\n- 不要每句话都用同一个结尾',
  },
  {
    /* 2026-12 用户要求「再增加一个热门场景」：同城到店团购是当下最热的场景之一，
       问法和货架式带货完全不同（问位置 / 问人数 / 问时间 / 问券怎么用），单独立一个预设。 */
    key: 'local',
    label: '本地生活',
    role_prompt: '你是本地生活探店型主播，说话像带朋友逛店：热情、具体、不硬推。观众问什么就先答什么——位置好不好找、几个人够坐、几点人少、券怎么用，答完再补一句「适合谁去」；不确定的直接说「我帮你问下店里」，不替商家打包票。',
    room_info: '直播间定位：同城到店团购（吃喝玩乐），观众是想找地方消费的本地人，主要问套餐里有什么、几个人够吃、能用券的时间段和门店位置。',
    forbidden_words: '禁止承诺一定有座、禁止替商家承诺退款与赠品、禁止诱导绕开平台私下交易或加私人微信。\n- 价格、套餐内容、营业时间一律以本场商品为准，不确定就说「以券面为准」\n- 不出现「这款」「链接」「拍下」「小黄车」这类货架用语，不喊「最后几单」\n- 不要每句话都用同一个结尾',
  },
];

async function applyPreset(preset) {
  const r = await modal({
    title: '套用「' + preset.label + '」预设',
    text: '会覆盖当前的人设、直播间介绍和禁止事项（模型与商品都不动），确定继续吗？',
    okText: '套用',
  });
  if (!r) return;
  const box = ps.value;
  box.role_prompt = preset.role_prompt;
  box.room_info = preset.room_info;
  box.forbidden_words = preset.forbidden_words;
  toast('已套用「' + preset.label + '」预设', 'ok');
}

async function resetPrompt() {
  const r = await modal({
    title: '恢复默认提示词',
    text: '会把人设、直播间介绍和禁止事项恢复成出厂文案，确定继续吗？',
    okText: '恢复',
  });
  if (!r) return;
  const box = ps.value;
  const d = promptDefaults.value;
  box.role_prompt = d.role_prompt;
  box.room_info = d.room_info;
  box.forbidden_words = d.forbidden_words;
  toast('提示词已恢复默认', 'ok');
}

/* ───────────── 三个提示词框：固定高度（CSS 负责，不量高度） ───────────── */
/* 2026-12 前期按用户要求让三个框吃掉屏幕剩余高度；并入商品设置后页面变整页滚动，
   又按用户要求改成三颗 tab 一次只显示一个文本框（固定 280px 高）。别在这里加回量 scrollHeight 的代码。 */

/* ───────────── 示例对话（few-shot，最多 8 组，成对生效） ───────────── */
const EXAMPLE_LIMIT = 8;
const examples = computed(() => ps.value.examples);

function addExample() {
  const list = ps.value.examples;
  if (list.length >= EXAMPLE_LIMIT) {
    toast('最多 ' + EXAMPLE_LIMIT + ' 组示例对话，先删掉不用的', 'warn');
    return;
  }
  list.push({ user: '', assistant: '' });
}

function removeExample(index) {
  ps.value.examples.splice(index, 1);
}

async function clearExamples() {
  const r = await modal({ title: '清空示例对话', text: '会删掉全部示例对话（不影响人设与直播间介绍），确定继续吗？', okText: '清空' });
  if (!r) return;
  const list = ps.value.examples;
  list.splice(0, list.length);
  toast('示例对话已清空', 'ok');
}

/* ───────────── 最终提示词预览（拼成模型真正收到的那一段纯文本） ───────────── */
const showPreview = ref(false);

/* 按发送顺序排好的五段；sent=false 的段不参与拼接，一个字都不占 */
const previewSections = computed(() => {
  const box = ps.value;
  const c = commerce.value;
  const maxChars = Number(cfg.value.ai_reply.max_chars) || 80;
  const role = String(box.role_prompt || '').trim();
  const room = String(box.room_info || '').trim();
  const forbidden = String(box.forbidden_words || '').trim();
  /* 2026-12 用户：不再分通道开关——总闸开着，预览里就带商品段（与 AI 回复 / 实时话术一致） */
  const commerceOn = !!c.enabled;
  return [
    { key: 'role', sent: !!role, text: role },
    { key: 'room', sent: !!room, text: room ? '【直播间信息】\n' + room : '' },
    { key: 'output', sent: true, text: '【输出要求】只输出主播要念出来的那一句话，不要解释、不要编号、不要表情符号，最多 ' + maxChars + ' 个字。' },
    { key: 'commerce', sent: !!(commerceOn && ctx.value.block), text: commerceOn ? String(ctx.value.block || '') : '' },
    { key: 'forbidden', sent: !!forbidden, text: forbidden ? '【禁止内容】\n' + forbidden : '' },
  ];
});

const previewText = computed(() => {
  const parts = previewSections.value.filter((s) => s.sent && s.text).map((s) => s.text);
  if (parts.length <= 1) return parts[0] || '（人设、直播间介绍、禁止事项都还空着，现在只会发送「输出要求」这一段。）';
  return parts.join('\n\n');
});
/* 没发送的段在这里一句话交代，不混进正文 */
const previewNotes = computed(() => {
  const c = commerce.value;
  if (!c.enabled) return ['商品总闸关着，商品段不发送'];
  if (!ctx.value.block) return ['还没有在售的商品，商品段为空'];
  return [];
});
const previewChars = computed(() => previewText.value.length);
const previewTokens = computed(() => Math.ceil(previewChars.value / 2));

function openPreview() {
  showPreview.value = true;
  if (commerce.value.enabled) refreshContext();
}

function closePreview() {
  showPreview.value = false;
}

/* ───────────── 商品列表 ───────────── */
const products = ref([]);
const ctx = ref({ block: '', chars: 0, truncated: false, product: null });
const saving = ref(false);
/* 2026-12 用户：新增 / 编辑商品改成弹窗——prodDialog 控开关；'new' = 新增空白，否则是正在编辑的商品 id */
const editingId = ref('new');
const prodDialog = ref(false);
/* 商品图 / 商品视频上传中（禁用按钮，避免连点） */
const uploadingImage = ref(false);
const uploadingVideo = ref(false);

/* 商品图 / 视频存相对 data/视频 的路径；外链原样用，本机素材走后端取流接口 */
function productImageUrl(path) {
  const raw = String(path || '').trim();
  if (!raw) return '';
  if (/^(https?:|data:|blob:)/i.test(raw)) return raw;
  /* 本次会话刚上传的商品图直接用本地预览（lib/previewCache.js），不等服务端再取一遍 */
  return imagePreviewOf(raw) || ('/api/video/wall/background?name=' + encodeURIComponent(raw));
}
function productVideoUrl(path) {
  const raw = String(path || '').trim();
  if (!raw) return '';
  if (/^(https?:|data:|blob:)/i.test(raw)) return raw;
  return '/api/video/wall/media?name=' + encodeURIComponent(raw);
}
async function pickProductImage() {
  if (uploadingImage.value) return;
  const file = await pickFile('.png,.jpg,.jpeg,.webp,.gif,.bmp');
  if (!file) return;
  uploadingImage.value = true;
  try {
    const saved = await uploadImage(file);
    form.value.image = saved.rel;
    toast('商品图已上传，点「保存商品」生效', 'ok');
  } catch (err) {
    toast('上传失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    uploadingImage.value = false;
  }
}
async function pickProductVideo() {
  if (uploadingVideo.value) return;
  const file = await pickFile('.mp4,.mov,.mkv,.avi,.webm,.flv');
  if (!file) return;
  uploadingVideo.value = true;
  try {
    const saved = await uploadVideo(file, '商品视频');
    form.value.video = saved.rel;
    toast('商品视频已上传，点「保存商品」生效', 'ok');
  } catch (err) {
    toast('上传失败：' + (err && err.message ? err.message : err), 'err');
  } finally {
    uploadingVideo.value = false;
  }
}
function clearProductImage() {
  form.value.image = '';
}
function clearProductVideo() {
  form.value.video = '';
}

const blankForm = () => ({
  name: '', alias: '', price: '', original_price: '', promo: '', spec: '',
  link_no: '', selling_points: '', faq: '', stock_text: '', notes: '',
  image: '', video: '', active: true,
});

const form = ref(blankForm());

const nameInput = ref(null);

/* 「未保存」：拿当前表单和载入时那一份比。用固定顺序拼串，别让对象键序影响判断 */
function formKey(f) {
  return [f.name, f.alias, f.price, f.original_price, f.promo, f.spec, f.link_no,
    f.selling_points, f.faq, f.stock_text, f.notes, f.image, f.video, f.active ? '1' : '0']
    .map((v) => String(v == null ? '' : v)).join('\u0001');
}
const baselineKey = ref(formKey(blankForm()));
const dirty = computed(() => formKey(form.value) !== baselineKey.value);

const activeProducts = computed(() => products.value.filter((p) => p.active));

const commerceStateText = computed(() => {
  const c = commerce.value;
  if (!c.enabled) return '未启用 · AI 回复与话术中不会出现商品信息';
  if (!activeProducts.value.length) return '已启用 · 但没有在售的商品';
  return '已启用 · ' + activeProducts.value.length + ' 件在售';
});

function priceText(p) {
  const price = Number(p.price) || 0;
  const old = Number(p.original_price) || 0;
  if (!price) return '未定价';
  return price + ' 元' + (old > price ? '（日常价 ' + old + '）' : '');
}

function applySnapshot(res) {
  if (!res || !Array.isArray(res.products)) return;
  products.value = res.products;
}

async function loadProducts() {
  try {
    applySnapshot(await api('GET', '/products'));
  } catch (err) {
    products.value = [];
  }
}

async function refreshContext() {
  try {
    const r = await api('GET', '/products/context');
    ctx.value = { block: r.block || '', chars: r.chars || 0, truncated: !!r.truncated, product: r.product || null };
  } catch (err) {
    ctx.value = { block: '', chars: 0, truncated: false, product: null };
  }
  return ctx.value;
}

function fillProductForm(p) {
  editingId.value = p.id;
  form.value = {
    name: p.name || '', alias: p.alias || '', price: p.price == null ? '' : String(p.price),
    original_price: p.original_price == null ? '' : String(p.original_price), promo: p.promo || '',
    spec: p.spec || '', link_no: p.link_no ? String(p.link_no) : '', selling_points: p.selling_points || '',
    faq: p.faq || '', stock_text: p.stock_text || '', notes: p.notes || '',
    image: p.image || '', video: p.video || '', active: !!p.active,
  };
  baselineKey.value = formKey(form.value);
}

/* 新增：空白表单 + 打开弹窗，并把光标放进「商品名」——加商品十有八九是先打字 */
async function newProduct() {
  editingId.value = 'new';
  form.value = blankForm();
  baselineKey.value = formKey(form.value);
  prodDialog.value = true;
  await nextTick();
  if (nameInput.value) nameInput.value.focus();
}

/* 编辑：把这一件带进表单 + 打开弹窗（列表行 / 行内编辑图标都走它） */
function editProduct(p) {
  fillProductForm(p);
  prodDialog.value = true;
}

/* 关掉弹窗（取消 / 右上角关闭 / 保存成功后都走这里）：表单和当前编辑的商品一并回到干净状态，
 * 列表里那行的 .editing 高亮也跟着消掉 */
function closeProductDialog() {
  prodDialog.value = false;
  editingId.value = 'new';
  form.value = blankForm();
  baselineKey.value = formKey(form.value);
}

async function saveProduct() {
  const f = form.value;
  if (!String(f.name || '').trim()) {
    toast('商品名不能为空', 'warn');
    return;
  }
  const payload = {
    name: f.name, alias: f.alias, price: f.price, original_price: f.original_price,
    promo: f.promo, spec: f.spec, link_no: f.link_no, selling_points: f.selling_points,
    faq: f.faq, stock_text: f.stock_text, notes: f.notes,
    image: f.image, video: f.video, active: !!f.active,
  };
  saving.value = true;
  try {
    const isNew = editingId.value === 'new';
    const res = isNew
      ? await api('POST', '/products', payload)
      : await api('PUT', '/products/' + editingId.value, payload);
    applySnapshot(res);
    await refreshContext();
    /* 2026-12 用户：表单是弹窗，存完就关；列表由 applySnapshot 立刻更新 */
    closeProductDialog();
    toast('商品已保存', 'ok');
  } catch (err) {
    toast('保存失败：' + err.message, 'err');
  } finally {
    saving.value = false;
  }
}

/* 列表行上的删除图标：二次确认后直接删。
 * 删的正好是弹窗里正在编辑的那件时（正常被遮罩挡住点不到这里），关掉弹窗，免得表单留着已不存在的 id。 */
async function deleteRow(p) {
  if (!p) return;
  const r = await modal({
    title: '删除商品',
    text: '删除「' + p.name + '」后不可恢复；本场提示词里也不会再出现这件。确定删除吗？',
    okText: '删除',
  });
  if (!r) return;
  try {
    applySnapshot(await api('DELETE', '/products/' + p.id));
    if (editingId.value === p.id) closeProductDialog();
    await refreshContext();
    toast('已删除「' + p.name + '」', 'ok');
  } catch (err) {
    toast('删除失败：' + err.message, 'err');
  }
}

async function toggleActive(p) {
  try {
    const res = await api('PUT', '/products/' + p.id, { active: !p.active });
    applySnapshot(res);
    if (editingId.value === p.id) form.value.active = !p.active;
    await refreshContext();
  } catch (err) {
    toast('切换失败：' + err.message, 'err');
  }
}

async function moveProduct(index, delta) {
  const list = products.value.slice();
  const target = index + delta;
  if (target < 0 || target >= list.length) return;
  const tmp = list[index];
  list[index] = list[target];
  list[target] = tmp;
  products.value = list;
  try {
    applySnapshot(await api('POST', '/products/reorder', { ids: list.map((p) => p.id) }));
  } catch (err) {
    toast('调整顺序失败：' + err.message, 'err');
    await loadProducts();
  }
}

/* 「开新一场」已去掉（用户要求）：它当时只做两件事——把商品总闸关掉、清空 AI 记忆。
 * 总闸就在上面这张卡里，直接关即可；清空 AI 记忆挪到了「回复设置 › 回复策略 › 清空记忆」，
 * 那里才是 AI 对话记忆的归属地。 */

/* 数字输入统一 :value + @change：空值/非法值回落默认值并写回输入框（与 AiView 的 updInt 同款） */
function rawOf(src) {
  if (src && typeof src === 'object' && src.target) return src.target.value;
  return src;
}

function updInt(obj, key, src, dflt) {
  const n = clampInt(rawOf(src), dflt);
  obj[key] = n;
  if (src && typeof src === 'object' && src.target) src.target.value = n;
}

onMounted(async () => {
  await loadProducts();
  await refreshContext();
});
</script>

<style scoped src="./LiveSetupView.css"></style>
