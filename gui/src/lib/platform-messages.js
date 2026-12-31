import { computed, nextTick, reactive, ref, watch } from 'vue';
/* 平台页实时消息流：类型过滤、行数上限、去重、连点合并、播报回复回贴。
 * 从 PlatformView.vue 抽出的组合式，绑定名与模板保持一致。 */
export function usePlatformMessages({ state, getPath, setPath, clockOf }) {
  /* ───────────── 实时消息流 ───────────── */
  /* config.py 的 MessageFilters 字段名：chat/gift/like/social/member/fansclub/room_stats/online_stats/emoji */
  function boolModel(path) {
    return computed({
      get: () => getPath(state.cfg, path) !== false,
      set: (v) => setPath(state.cfg, path, !!v),
    });
  }

  const filterChat = boolModel('message_filters.chat');
  const filterGift = boolModel('message_filters.gift');
  const filterLike = boolModel('message_filters.like');
  const filterSocial = boolModel('message_filters.social');
  const filterMember = boolModel('message_filters.member');
  const filterFansclub = boolModel('message_filters.fansclub');
  const filterStats = boolModel('message_filters.room_stats');
  const filterOnline = boolModel('message_filters.online_stats');
  const filterEmoji = boolModel('message_filters.emoji');
  /* AI 回复总闸只认「开播准备 › 回复设置」里那个开关（views/AiView.vue），
   * 这里只读不回写：以前这页也放了一个同名开关，两处写同一个键容易打架，
   * 用户 2026-12 明确「以开播准备 › 回复设置里启动的 AI 回复为准」。 */
  const aiReply = computed(() => getPath(state.cfg, 'ai_reply.enabled') !== false);

  /* 九个消息类型一键全开/全关：按钮文案跟着当前状态走（与 config.MessageFilters 的 9 个键一致） */
  const FILTERS = [filterChat, filterGift, filterLike, filterSocial, filterMember, filterFansclub, filterStats, filterOnline, filterEmoji];
  const allFiltersOn = computed(() => FILTERS.every((f) => f.value !== false));
  function toggleAllFilters() {
    const next = !allFiltersOn.value;
    FILTERS.forEach((f) => {
      f.value = next;
    });
  }

  /* 消息表格最多保留多少行：2026-12 用户先问「超过 1000 条是不是会大量吃 CPU/内存」，
   * 紧接着问「这个上限用户能不能自己改」——所以从写死的常量改成配置项。
   * 存 ui_settings.max_msg_rows（落 data/livestream.db，走 save_config 那条路），
   * 后端 src/config/settings.py 的 UISettings 有同一份护栏：非法值 300，范围 50..2000。
   * 只影响这张表显示多少行，不影响平台连接、落库和播报。 */
  const ROWS_DEFAULT = 300; // 与旧前端一致：出厂最多保留 300 行
  const ROWS_MIN = 50;
  const ROWS_MAX = 2000;
  /* 2026-12 用户：最新一条显示在最上面。内部顺序直接按「最新在最前」存（msgs[0] = 最新）：
   * 以前内部正序 + 渲染时 slice().reverse() 倒一遍，每来一条消息（点赞一秒几十个）都要整表
   * 拷贝一份、再让 Vue 把整张表的 DOM 顺序全挪一遍；现在 unshift 到头部，带 :key 的 v-for
   * 只插一个节点、其余行原地不动。序号仍然随消息递增（最新那条序号最大），编号口径没变。 */
  const msgs = ref([]);
  const msgWrap = ref(null);
  let msgSeq = 0;

  function clampRows(raw) {
    const n = Number.parseInt(raw, 10);
    if (!Number.isFinite(n)) return ROWS_DEFAULT;
    return Math.min(ROWS_MAX, Math.max(ROWS_MIN, n));
  }
  const maxRows = computed(() => clampRows(getPath(state.cfg, 'ui_settings.max_msg_rows')));
  /* 超上限就从最老的那头裁（最老的现在在尾部）：新消息插完裁一次，用户把上限改小、
   * 或者别处把配置改小也立刻跟着裁 */
  function trimMsgs() {
    const max = maxRows.value;
    if (msgs.value.length > max) msgs.value.splice(max);
  }
  watch(maxRows, trimMsgs);
  /* 标题栏那个输入框用 @change 而不是 @input：边打字边落配置会把「3」先存成 50、光标跟着乱跳 */
  function onRowsChange(ev) {
    const n = clampRows(ev && ev.target ? ev.target.value : maxRows.value);
    if (ev && ev.target) ev.target.value = String(n);
    setPath(state.cfg, 'ui_settings.max_msg_rows', n);
    trimMsgs();
  }

  /* 本次会话按类型收到的条数（清空消息时归零）。统计放在过滤判断之前：
   * 关掉某一类只是不显示，不该让它的计数变成 0，否则「礼物 0」就分不清是没收到还是被关了。 */
  const kindStats = reactive({});
  function cnt(kind) {
    return kindStats[kind] || 0;
  }

  /* 界面侧重复消息拦截：同类型 + 同人 + 同内容，6 秒内只显示一次 */
  const MSG_DUPE_MS = 6000;
  const recentMsgAt = new Map();
  const MSG_TRIM = /^[\s　：:，,。.！!？?~～"'“”‘’()（）[\]【】]+|[\s　：:，,。.！!？?~～"'“”‘’()（）[\]【】]+$/g;
  function isRepeatMsg(kind, user, text) {
    const now = Date.now();
    /* 归一化：抹掉空白、去掉首尾标点——Hook 给的是干净 JSON，DOM 抓的是 innerText，
     * 同一条弹幕两边常差一个空格或句末感叹号 */
    const key = kind + '\x1f' + String(user).replace(/\s+/g, '') + '\x1f' + String(text).replace(/\s+/g, '').replace(MSG_TRIM, '');
    const last = recentMsgAt.get(key) || 0;
    if (recentMsgAt.size > 400) {
      recentMsgAt.forEach((ts, k) => {
        if (now - ts > MSG_DUPE_MS) recentMsgAt.delete(k);
      });
    }
    if (now - last < MSG_DUPE_MS) return true;
    recentMsgAt.set(key, now);
    return false;
  }
  /* 事件类型的中文名：顶部 chip 的悬停提示和「事件」列共用一份，别写两处 */
  const KIND_LABEL = {
    chat: '聊天',
    gift: '礼物',
    like: '点赞',
    social: '关注',
    member: '进场',
    fansclub: '粉丝团',
    room_stats: '观看统计',
    online_stats: '在线人数',
    emoji: '表情',
  };
  function kindName(kind) {
    return KIND_LABEL[kind] || kind || '-';
  }
  function chipTip(kind) {
    const n = cnt(kind);
    const on = eventVisible(kind);
    const head = (KIND_LABEL[kind] || kind) + '：' + (n ? '这次已收到 ' + n + ' 条' : '这次还没收到');
    return on ? head + '（点一下不再显示）' : head + '（当前被隐藏，点一下显示）';
  }

  function eventVisible(kind) {
    const f = getPath(state.cfg, 'message_filters') || {};
    if (kind in f) return f[kind] !== false;
    return true;
  }

  function scrollFeedTop() {
    const el = msgWrap.value;
    if (el) el.scrollTop = 0;
  }

  /* 后端合批后一个 WebSocket 帧里可能有几十条弹幕；每来一条都 nextTick 一次会排队几十个
   * 回调，干的却是同一件事（滚到顶）。合并成一拍：这一批里只要有一条要滚，就够。 */
  let feedScrollQueued = false;
  function queueScrollFeedTop() {
    if (feedScrollQueued) return;
    feedScrollQueued = true;
    nextTick(() => {
      feedScrollQueued = false;
      scrollFeedTop();
    });
  }

  function appendEvent(ev) {
    if (!ev || !ev.kind) return;
    /* 统计类事件先刷新顶部数字（即使勾掉了显示），统计值取 content 里的整数。
     * 注意 LiveEvent.to_dict() 不带 raw，所以在线人数只能靠 online_stats 事件的 content。 */
    if (ev.kind === 'online_stats') {
      const online = parseInt(ev.content, 10);
      if (Number.isFinite(online) && online >= 0) state.online = online;
    } else if (ev.kind === 'room_stats') {
      const viewers = parseInt(ev.content, 10);
      state.viewers = Number.isFinite(viewers) ? viewers : ev.content || ev.user || '-';
    }
    let text = ev.content || '';
    if (ev.kind === 'gift') text = '送出 ' + (ev.gift_name || '礼物') + (ev.gift_count ? ' ×' + ev.gift_count : '');
    if (ev.kind === 'member') text = '进入直播间';
    if (ev.kind === 'social') text = text || '关注了主播';
    /* 点赞 / 表情这类事件本身没有文字（后端只给 kind + user，raw 里的赞数在 to_dict 时被剥掉了），
     * 但「内容」列空着看起来像丢了一条消息（用户：「这个点赞是不是也有内容」）。
     * 和进场 / 关注一样在这里补一句人能读的话；平台真的带了文字就用平台的。 */
    const likeN = Math.max(0, Number(ev.like_count) || 0);
    if (ev.kind === 'like') text = text || ('为主播点赞' + (likeN > 0 ? ' ×' + likeN : ''));
    if (ev.kind === 'online_stats') text = '在线人数 ' + (ev.content || '-');
    if (ev.kind === 'emoji') text = text || '发送了表情';
    /* 连一句文案都拼不出来的聊天行没有信息量（真机上见过「观众」+ 空内容的白行），
     * 直接不占一行；计数也不加，免得 chip 数字和表格行数对不上。 */
    if (!String(text).trim()) return;
    /* 最后一道去重：同类型 + 同人 + 同内容在 6 秒内只留一行。
     * 后端已经在 emit 里做跨通道去重（Hook / DOM / WSS），这里再兜一层，
     * 因为「消息不能重复」是硬要求——任何一条链路抽风都不该让屏幕上的话刷两遍。 */
    if (isRepeatMsg(ev.kind, ev.user || '', text)) return;
    kindStats[ev.kind] = (kindStats[ev.kind] || 0) + 1;
    if (!eventVisible(ev.kind)) return;
    /* 连点合并：同一个人在 6 秒内的多次点赞并成一行、赞数累加。
     * 抖音观众是拿手指狂点的，一条一条刷几秒就能把整屏顶掉；平台自己带了文字
     * （快手那种「XX 点亮了」）就不合并，那条文字本身就是信息。 */
    if (ev.kind === 'like' && !ev.content && likeN > 0) {
      const last = msgs.value[0]; // 最新一条（内部顺序是最新在前）
      if (last && last.kind === 'like' && last.user === (ev.user || '-') && Math.abs(ev.ts - (last.ts || 0)) <= 6) {
        last.likeCount = (last.likeCount || 0) + likeN;
        last.text = '为主播点赞 ×' + last.likeCount;
        last.ts = ev.ts;
        return;
      }
    }
    msgSeq += 1;
    /* 插到头部：内部顺序最新在最前，见 msgs 的注释 */
    msgs.value.unshift({
      id: msgSeq,
      seq: msgSeq,
      kind: ev.kind,
      time: clockOf(ev.ts),
      ts: ev.ts,
      user: ev.user || '-',
      text: text,
      likeCount: likeN,
      reply: '',
    });
    trimMsgs();
    queueScrollFeedTop();
  }

  const REPLY_ROW_KIND = { ai_reply: 'chat', keyword_reply: 'chat', welcome: 'member', follow: 'social', like: 'like', gift: 'gift', fansclub: 'fansclub' };
  const REPLY_MEDIA_LABEL = { audio: '音频回复', video: '视频回复' };

  function replyLabel(m) {
    if (!m || !m.reply) return '';
    return REPLY_MEDIA_LABEL[m.replyMedia] || m.reply;
  }

  function replyTitle(m) {
    if (!m || !m.reply) return '';
    const label = REPLY_MEDIA_LABEL[m.replyMedia];
    return label ? label + '：' + m.reply : m.reply;
  }

  /* 后端播报真的入队后推一条 reply（带 kind / user / media），按「哪一类事件 + 谁」把播报贴回原来那一行：
   * 聊天行再按「说的哪句」精确匹配，事件行（进场 / 关注 / 点赞 / 礼物 / 粉丝团）贴回该用户最近一条
   * 还没回复的行。用户 2026-12：「进场、关注、点赞、礼物 AI回复都没有」——以前这里只认 chat，
   * 事件行永远贴不上。找不到对应行（已被裁掉 / 被过滤掉）就丢掉，不做兜底插入——
   * 不然消息流里会冒出没有上下文的孤立回复。 */
  function attachReply(ev) {
    if (!ev || !ev.text) return;
    const kind = String(ev.kind || REPLY_ROW_KIND[ev.category] || 'chat');
    const user = String(ev.user || '').trim();
    const said = String(ev.message || '').trim();
    /* 从最新一条往前找（内部顺序最新在前），贴回该用户最近一条还没回复的行 */
    for (let i = 0; i < msgs.value.length; i += 1) {
      const m = msgs.value[i];
      if (m.kind !== kind || m.reply) continue;
      if (user && m.user.trim() !== user) continue;
      if (said && m.text.trim() !== said) continue;
      m.reply = ev.text;
      /* 回复念的是文字还是现成素材：音频 / 视频素材在列里只标类型（原文在 title 里），
       * 免得一列里混着「哈哈 ×10」这种文件名看不出是回复。 */
      m.replyMedia = REPLY_MEDIA_LABEL[ev.media] ? ev.media : 'text';
      // spoken=false：播报没开始时的预览回复（只展示，不出声）
      m.replySpoken = ev.spoken !== false;
      return;
    }
  }

  function clearMsgs() {
    msgs.value = [];
    msgSeq = 0;
    Object.keys(kindStats).forEach((k) => {
      kindStats[k] = 0;
    });
    recentMsgAt.clear();
  }

  return { boolModel, filterChat, filterGift, filterLike, filterSocial, filterMember, filterFansclub, filterStats, filterOnline, filterEmoji, aiReply, FILTERS, allFiltersOn, toggleAllFilters, ROWS_DEFAULT, ROWS_MIN, ROWS_MAX, msgs, msgWrap, clampRows, maxRows, trimMsgs, onRowsChange, kindStats, cnt, MSG_DUPE_MS, isRepeatMsg, KIND_LABEL, kindName, chipTip, eventVisible, scrollFeedTop, queueScrollFeedTop, appendEvent, REPLY_ROW_KIND, REPLY_MEDIA_LABEL, replyLabel, replyTitle, attachReply, clearMsgs };
}
