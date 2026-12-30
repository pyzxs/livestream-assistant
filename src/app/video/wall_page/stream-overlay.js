/* 直播窗口左下角的实时消息流（从 wall.js 拆出；2026-12）。
   只看 wall_state.messageStream：关掉时一条不缓存、一个像素不画。
   PREVIEW / EMBED 由 wall.js 创建时传入（预览 iframe 与多路格子不接消息）。 */
export function createStreamOverlay(deps) {
  var PREVIEW = !!deps.preview;
  var EMBED = !!deps.embed;

  /* ── 实时消息流（2026-12 用户：「启动消息流 / 如果启动在直播窗口显示实时流和回复内容」）──
     直播间顶栏「启动消息流」写 video_sync.message_stream → wall_state.messageStream；
     消息正文走 /ws 的 event，回复走同一条连接上的 reply（和「直播平台」页那张实时消息流
     同一份事件）。只有真上播窗口才挂：#stream 是给直播伴侣窗口捕获拍进去的，预览 iframe /
     数字人格子里显示会挡画面，所以 PREVIEW / EMBED 一律不接收、不画。 */
  var STREAM_EL = document.getElementById('stream');
  var STREAM_ON = false;       /* 直播间那个开关（wall_state.messageStream），关着不占内存 */
  var STREAM_ROWS = [];        /* 按时间顺序，最新一条在数组末尾（DOM 上也贴在面板底部） */
  var STREAM_MAX = 8;          /* 最多保留 8 条：再多就把最旧的挤掉，面板不无限长 */
  var STREAM_NAME_COLORS = ['#8fd6ff', '#ffd479', '#9ef0a8', '#ffa6c9', '#c9b3ff', '#7ee8d8'];
  var STREAM_REPLY_KIND = {
    ai_reply: 'chat', keyword_reply: 'chat', welcome: 'member',
    follow: 'social', like: 'like', gift: 'gift', fansclub: 'fansclub'
  };
  var STREAM_REPLY_MEDIA = { audio: '语音回复', video: '视频回复' };

  function streamRoleOk() {
    return !!STREAM_EL && !PREVIEW && !EMBED;
  }

  /* 用户名给一个固定的颜色（同一人每次都是同一种）：从哈希挑，刷新也不会变 */
  function streamNameColor(name) {
    var hash = 0;
    var text = String(name || '');
    for (var i = 0; i < text.length; i += 1) hash = (hash * 31 + text.charCodeAt(i)) % 997;
    return STREAM_NAME_COLORS[hash % STREAM_NAME_COLORS.length];
  }

  /* 每轮 wall_state 都会走到这里：开关一变就清空 / 恢复。消息本身不缓存——关掉后
     窗口里一个像素、一条 DOM 都不留；再打开从下一条新消息开始。 */
  function streamSyncState(s) {
    if (!streamRoleOk()) return;
    var want = !!s.messageStream;
    if (want === STREAM_ON) return;
    STREAM_ON = want;
    if (!STREAM_ON) streamClear();
    streamPaint();
  }

  function streamPaint() {
    if (!STREAM_EL) return;
    var on = STREAM_ON && STREAM_ROWS.length > 0;
    STREAM_EL.classList.toggle('on', on);
    STREAM_EL.setAttribute('aria-hidden', on ? 'false' : 'true');
  }

  function streamClear() {
    STREAM_ROWS.forEach(function (row) {
      if (row.el && row.el.parentNode) row.el.parentNode.removeChild(row.el);
    });
    STREAM_ROWS = [];
  }

  /* 一条事件拼成人能读的一句话（与「直播平台」页 appendEvent 同一套口径） */
  function streamText(ev) {
    var kind = String(ev.kind || '');
    var text = String(ev.content || '').trim();
    if (kind === 'gift') {
      text = '送出 ' + (ev.gift_name || '礼物') + (ev.gift_count ? ' ×' + ev.gift_count : '');
    } else if (kind === 'member') {
      text = '进入直播间';
    } else if (kind === 'social') {
      text = text || '关注了主播';
    } else if (kind === 'like') {
      var n = Math.max(0, Number(ev.like_count) || 0);
      text = text || ('为主播点赞' + (n > 0 ? ' ×' + n : ''));
    } else if (kind === 'emoji') {
      text = text || '发送了表情';
    }
    return text;
  }

  function streamBuildRow(row) {
    var el = document.createElement('div');
    el.className = 'st-row';
    var name = document.createElement('span');
    name.className = 'st-name';
    name.textContent = row.user;
    name.style.color = streamNameColor(row.user);
    var txt = document.createElement('span');
    /* 进场 / 关注 / 礼物 / 点赞用暖色（系统事件），聊天 / 表情用白色 */
    txt.className = 'st-txt' + (row.kind === 'chat' || row.kind === 'emoji' ? '' : ' act');
    txt.textContent = row.text;
    el.appendChild(name);
    el.appendChild(txt);
    /* 回复行先建好、hidden 挂着：reply 事件一到就填字显示，不重新排整块面板 */
    var rep = document.createElement('div');
    rep.className = 'st-reply';
    rep.hidden = true;
    var tag = document.createElement('span');
    tag.className = 'st-rep-tag';
    tag.textContent = '回复';
    var body = document.createElement('span');
    body.className = 'st-rep-txt';
    rep.appendChild(tag);
    rep.appendChild(body);
    el.appendChild(rep);
    row.el = el;
    row.txtEl = txt;
    row.replyEl = rep;
    row.replyTxt = body;
  }

  function streamPush(ev) {
    if (!STREAM_ON || !streamRoleOk() || !ev || !ev.kind) return;
    var kind = String(ev.kind);
    if (kind === 'room_stats' || kind === 'online_stats') return;   /* 统计不是消息 */
    var text = String(streamText(ev) || '').trim();
    if (!text) return;
    var user = String(ev.user || '').trim() || '观众';
    /* ev.ts 是秒（和直播平台页的连点合并同一口径） */
    var ts = Number(ev.ts) || (Date.now() / 1000);
    var likeN = Math.max(0, Number(ev.like_count) || 0);
    /* 连点合并：同一个人 6 秒内的点赞合成一行、赞数累加（平台自带文字时不合并） */
    if (kind === 'like' && !ev.content && likeN > 0) {
      var last = STREAM_ROWS[STREAM_ROWS.length - 1];
      if (last && last.kind === 'like' && last.user === user && Math.abs(ts - last.ts) <= 6) {
        last.likeCount += likeN;
        last.text = '为主播点赞 ×' + last.likeCount;
        last.ts = ts;
        if (last.txtEl) last.txtEl.textContent = last.text;
        return;
      }
    }
    var row = {
      kind: kind, user: user, text: text, ts: ts,
      likeCount: likeN, reply: '', el: null, txtEl: null, replyEl: null, replyTxt: null
    };
    streamBuildRow(row);
    STREAM_ROWS.push(row);
    STREAM_EL.appendChild(row.el);
    while (STREAM_ROWS.length > STREAM_MAX) {
      var old = STREAM_ROWS.shift();
      if (old.el && old.el.parentNode) old.el.parentNode.removeChild(old.el);
    }
    streamPaint();
  }

  /* 回复按「哪一类事件 + 谁 + 说的哪句」贴回原来那一行（和直播平台页 attachReply 同一套规则）：
     聊天行按内容精确匹配，事件行（进场 / 关注 / 点赞 / 礼物 / 粉丝团）贴回该用户最近一条还没回复的行。
     找不到对应行（已被挤掉 / 被过滤）就丢掉，不兜底插入——面板里不出现没有上下文的孤立回复。 */
  function streamReply(ev) {
    if (!STREAM_ON || !streamRoleOk() || !ev || !ev.text) return;
    var kind = String(ev.kind || STREAM_REPLY_KIND[ev.category] || 'chat');
    var user = String(ev.user || '').trim();
    var said = String(ev.message || '').trim();
    for (var i = STREAM_ROWS.length - 1; i >= 0; i -= 1) {
      var row = STREAM_ROWS[i];
      if (row.kind !== kind || row.reply) continue;
      if (user && row.user.trim() !== user) continue;
      if (said && row.text.trim() !== said) continue;
      row.reply = String(ev.text);
      var media = STREAM_REPLY_MEDIA[ev.media];
      row.replyTxt.textContent = media || row.reply;
      if (media) row.replyEl.title = row.reply;
      row.replyEl.hidden = false;
      return;
    }
  }


  return {
    syncState: streamSyncState,
    push: streamPush,
    reply: streamReply
  };
}
