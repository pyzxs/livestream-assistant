/* 直播间画布与绿幕窗口共用的「这一层现在该不该显示」判定。
 *
 * 以前这套判断分散在 wall.js 的 syncDh / syncIdle 里，而且 PREVIEW 一为真就直接放行，
 * 编辑器画布又只过滤 hidden、根本没看「出现时机」，两边各错一半。现在判定只写在这里，
 * 编辑器（Vue）和绿幕窗口（wall.js）都调它——不依赖 DOM / Vue / window。
 *
 * 2026-12-03 用户第四次圈图：「出现时机」那行去掉。那次不只是删了控件：`showWhen` 的
 * 'speech'（只在开口时露脸）**整套下线**——只藏 UI 不删判定的话，老配置里写着 'speech'
 * 的图层会一直「只在开口时出现」，而界面上已经没地方改回来。所以数字人现在只有两种状态：
 * 被眼睛藏起来（hidden），或者只要画面就绪就一直在。
 *
 * 优先级（从高到低）：
 *   1. hidden（素材行的眼睛关掉）——永远不出现
 *   2. forceVisible（编辑器「编排」态 / solo / only=dh 取景框）——方便摆位，但 hidden 仍然优先
 *   3. avatarReady（数字人画面连上了没）
 *   4. busy（正在放关键词 / 礼物视频，数字人让位）
 */

function clamp(value, lo, hi, dft) {
  let n = Number(value);
  if (!isFinite(n)) n = dft;
  return Math.max(lo, Math.min(hi, n));
}

/* 数字人图层。
 * layer: { type:'avatar', hidden, opacity, dhScript, dhReply }
 * rt:    { avatarReady, busy, forceVisible, idleUrl, multi, previewLive, kind }
 * 返回 { visible, holdsIdle, opacity }：holdsIdle 表示这一层此刻占着画面，
 * 初始视频要让位（idleView 用）。 */
export function avatarView(layer, rt) {
  rt = rt || {};
  if (!layer || layer.type !== 'avatar') {
    /* 没有画布图层 ≠ 不该显示。数字人管理 › 数字人画面（/wall?preview=1&solo=1）看的是
       **某一家服务商连上的实时流**，画布上根本没有数字人素材；以前这里无条件返回不可见，
       于是「LiveTalking 检测通过、预览徽标也亮了，右栏却一直是一片空白」（2026-12-05 用户）。
       只有调用方明确要求看人（forceVisible：solo 预览 / only=dh 取景框）时才放行；
       绿幕主窗口没有数字人素材时 forceVisible 恒为 false，仍然不出画
       （「素材删光了窗口里还杵着一个人像」那条口径不变）。 */
    if (rt.forceVisible) return { visible: true, holdsIdle: true, opacity: 1 };
    return { visible: false, holdsIdle: false, opacity: 1 };
  }
  const opacity = clamp(layer.opacity == null ? 1 : layer.opacity, 0.05, 1, 1);
  if (layer.hidden) {
    return { visible: false, holdsIdle: false, opacity: opacity };
  }
  if (rt.forceVisible) {
    /* 编排态：数字人常显，主播才看得见框在哪；hidden 已经在上面判掉了。
       播放视频素材（busy）时也照显，编排要能看到完整构图。 */
    return { visible: true, holdsIdle: true, opacity: opacity };
  }
  if (rt.avatarReady === false) {
    return { visible: false, holdsIdle: false, opacity: opacity };
  }
  if (rt.busy) {
    return { visible: false, holdsIdle: false, opacity: opacity };
  }
  /* 就绪就出画：不再有「只在回复播报时显示」（2026-12-03 整套下线）。
     数字人占着画面时初始视频不播——holdsIdle 与 visible 同进同出。 */
  /* 「直播播报 / 回复播报」两个开关（2026-12-03 用户：「增加2个开关组件……
     如果都不选择，就是在队列中不渲染数字人；如果直播播报开启，播报实时话术；
     如果回复播报开启，回复时渲染数字人」）：看的是**当前这一条属于哪一类**——
     kind='script'（实时话术）只认 dhScript，kind='reply'（回复）只认 dhReply；
     队列空闲（kind=''）不受影响，照常显示。缺省 true，老配置行为不变。 */
  const kind = String(rt.kind || '');
  if (kind === 'script' && layer.dhScript === false) {
    return { visible: false, holdsIdle: false, opacity: opacity };
  }
  if (kind === 'reply' && layer.dhReply === false) {
    return { visible: false, holdsIdle: false, opacity: opacity };
  }
  return { visible: true, holdsIdle: true, opacity: opacity };
}

/* 初始视频：没在播队列、没在放视频素材、数字人也没占着画面时，才循环放它。
 * rt 在 avatarView 的基础上多三个：playing（队列视频在播）、hideHuman（数字人管理页的 ?nohuman=1）、
 * digitalOn（数字人总开关开着且画布上有数字人素材，即 wall_state.digitalEnabled）。 */
export function idleView(layer, rt) {
  rt = rt || {};
  const av = avatarView(layer, rt);
  /* 初始视频是「数字人素材的待机画面」，它挂在数字人那一层上，不是独立的一路画面。
     2026-12 用户：「直播间设置已经素材都删除了。但直播窗口还有视频画面」——
     画布上一个数字人图层都没有（或那一层被眼睛关掉）时，以前会因为
     avatarView(null).holdsIdle === false 直接从 !av.holdsIdle 放行，整窗照播初始视频，
     素材删光了窗口里还杵着一个人像。这里补上「有没有这个图层」的前置条件。 */
  const hasAvatar = !!layer && layer.type === 'avatar' && !layer.hidden;
  /* 2026-12-24 用户：「直播间设置中数字人无连接，但在直播窗口一直存在画面」——
     那张人像是初始视频（idle_video）在顶班，而数字人（LiveTalking）根本没连上。
     数字人启用且有素材时初始视频**不再顶班**：连不上就是空 / 透出背景，和预览一致；
     只有没启用数字人（不接数字人）时才保留「循环放初始视频」的老行为。 */
  /* hideHuman（数字人管理页的 ?nohuman=1）是「只看初始视频」，不是「连初始视频也不放」——
     那是构图预览，画布上有没有数字人图层都得放，也不受 digitalOn 影响。 */
  const visible = !!rt.idleUrl && !rt.playing && !rt.busy
    && (!!rt.hideHuman || (hasAvatar && !rt.digitalOn && !av.holdsIdle));
  return { visible: visible };
}

/* ── 绿幕抠像：这一像素「到底算不算底色」──────────────────────────────
 * 2026-12 用户：「左侧是抠图后，右侧是未抠图，视频元素抠图后透明度变化了。图3透明度应该设置255了」。
 *
 * 老算法只按 RGB 距离做 alpha 斜坡：相似度 400 + 平滑度 400 时，斜坡覆盖 0.4~0.8，
 * 而皮肤离纯绿约 0.60、头发约 0.53、白衬衫约 0.75 —— 全落在斜坡里，人被压成 30%~60% 半透明，
 * 明明「透明度」写的是 255。距离里混了明暗差，是病根。
 *
 * 这里补一路只看色相（忽略明暗）的判据：像素和底色各自按最亮通道归一化再比距离。
 * 距离够远 = 「明显不是这块底色」→ 皮肤 / 头发 / 灰衣服 / 白衬衫，一律全不透明。
 *
 * 「最亮通道和底色一致」时故意返回 false：那多半是被灯打亮的底色本身（过曝绿幕、半透明绿边），
 * 必须留给平滑度去过渡；否则整片过曝的绿会被判成「不是底色」而留下来。
 * 也正因为这条捷径，底色区域（绿通道最亮）的 alpha 一个都没变——老用户调好的抠像范围不受影响。
 */
export const KEY_SOLID = 0.45;
/* 亮度证据（2026-12 用户：「摄像头绿屏抠图后，也像视频一样透明度有问题」，图1 是抠像后、
 * 图2 是没抠像：整块人连背景一起被压成灰蒙蒙的半透明）。
 *
 * 上面那条色相判据只对**有颜色**的底色有效。摄像头前面根本没有绿幕，「自动取色」就把画面里
 * 占比最大的天花板取成了近黑（这台机器上 keyColor = #141519）：近黑归一化后的「色相」约
 * (0.80, 0.84, 1.00)，和皮肤的 (1.00, 0.78, 0.67) 只差 0.39，远低于阈值 0.78 —— 真人一个都
 * 逃不掉，全被相似度 0.4 + 平滑度 0.4 的斜坡压成 25%~46% 不透明。
 *
 * 所以再补一条只看亮度的判据：和底色亮度差得够远，同样是「明显不是这块底色」→ 全不透明。
 * 它必须排在 domChannel 那条捷径**之后**：绿幕过曝、半绿半白这类像素的主通道跟绿底一样，
 * 得继续交给平滑度去过渡（stage-model.test.mjs 里那几条断言就是护着这个的）。
 *
 * 底色是中性色（黑 / 灰）时这条尤其干净：中性像素的 RGB 距离正好等于亮度差，相似度半径
 * （0.4 ≈ 102 级）比亮度门槛（0.25 ≈ 64 级）大，于是「离底色够远」的像素必然也「够亮」，
 * 斜坡区间里一个像素都不剩，不会再出现半透明的人。 */
export const KEY_LUMA = 0.25;
/* 底色最亮通道低于这个 = 暗底（黑 / 深灰）。暗底的色相是被量化噪声放大的：底色 #141519 归一化
 * 是 (0.80,0.84,1.00)，办公室的白墙 (175,175,180) 归一化是 (0.97,0.97,1.00)，两者只差 0.30 ——
 * 谁跟谁是「一家」根本分不出来。所以暗底直接按亮度判，不再看色相。 */
export const KEY_DARK = 96;
/* 「暗底」还必须是**中性**的（黑 / 深灰）：km - min(kr,kg,kb) 小于这个值才按亮度判。
 * 暗绿幕（0,90,0）也「暗」，但它的色相是真的——一律按亮度判会出事：暗绿亮度 53、人的黑头发
 * （25,20,20）亮度 21，差 32 < 门槛 64，头发会被当成底色抠掉；而走色相判据时头发主通道是红、
 * 暗绿是绿，色度距离 1.30 > 0.78，头发稳稳留住。所以暗 + 中性两个条件同时成立才改判亮度。 */
export const KEY_NEUTRAL = 40;
function lumaOf(r, g, b) {
  return 0.299 * r + 0.587 * g + 0.114 * b;
}
function domChannel(r, g, b) {
  return r >= g && r >= b ? 0 : (g >= b ? 1 : 2);
}
/* 抠像「内部填充」：把**人像内部**被抠透的洞补回不透明。
 *
 * 2026-12-12 用户现场：「数字人绿屏抠图后扣的过度了，头发和衣服都透明了」——绿幕抠像是逐像素
 * 判色（绿超量 > 阈值就判透明），人像内部的发丝、黑衣服暗部、压缩噪点一旦偏绿就被抠穿，
 * 背景从人像里透出来，看起来像衣服破了一个个洞。
 *
 * 做法（纯函数，不碰 DOM，wall.js 每帧调一次）：
 *   1) 按 step=4 把 alpha 二值化成一张粗网格（alpha < threshold 记透明）；
 *   2) 从画面四边泛洪，能走到的透明格 = 外部背景；
 *   3) 走不到却又是透明的格子 = 被人像包住的洞 → 原尺寸对应格子的 alpha 拉回 255。
 * 人像与手臂之间的空隙、四周背景都和外面连通，不会被填；只填真正被包住的洞。
 * 返回填充的格子数（0 = 这一帧没有洞）。
 */
export function fillAlphaHoles(data, w, h, step = 4, threshold = 40) {
  if (!data || w < 2 || h < 2) return 0;
  const cw = Math.max(2, Math.ceil(w / step));
  const ch = Math.max(2, Math.ceil(h / step));
  const mask = new Uint8Array(cw * ch);   /* 1 = 透明，2 = 外部背景（已走到） */
  for (let gy = 0; gy < ch; gy++) {
    const sy = Math.min(h - 1, gy * step + (step >> 1));
    for (let gx = 0; gx < cw; gx++) {
      const sx = Math.min(w - 1, gx * step + (step >> 1));
      mask[gy * cw + gx] = data[(sy * w + sx) * 4 + 3] < threshold ? 1 : 0;
    }
  }
  const stack = new Int32Array(cw * ch);
  let sp = 0;
  const push = (idx) => { if (mask[idx] === 1) { mask[idx] = 2; stack[sp++] = idx; } };
  for (let gx = 0; gx < cw; gx++) { push(gx); push((ch - 1) * cw + gx); }
  for (let gy = 0; gy < ch; gy++) { push(gy * cw); push(gy * cw + cw - 1); }
  while (sp > 0) {
    const idx = stack[--sp];
    const gx = idx % cw;
    const gy = (idx / cw) | 0;
    if (gx > 0) push(idx - 1);
    if (gx < cw - 1) push(idx + 1);
    if (gy > 0) push(idx - cw);
    if (gy < ch - 1) push(idx + cw);
  }
  let filled = 0;
  for (let gy = 0; gy < ch; gy++) {
    for (let gx = 0; gx < cw; gx++) {
      if (mask[gy * cw + gx] !== 1) continue;   /* 只剩「内部的洞」还是 1 */
      filled += 1;
      const x0 = gx * step;
      const y0 = gy * step;
      const x1 = Math.min(w, x0 + step);
      const y1 = Math.min(h, y0 + step);
      for (let yy = y0; yy < y1; yy++) {
        for (let xx = x0; xx < x1; xx++) {
          const a = (yy * w + xx) * 4 + 3;
          if (data[a] < 255) data[a] = 255;
        }
      }
    }
  }
  return filled;
}

export function keySolid(r, g, b, kr, kg, kb) {
  const pm = Math.max(r, g, b);
  const km = Math.max(kr, kg, kb);
  if (!(km > 0)) return false;      /* 底色本身是纯黑：没有色相可判，全交给斜坡 */
  if (!(pm > 0)) return true;       /* 纯黑像素不可能是有色底色，保留 */
  const lumaDiff = Math.abs(lumaOf(r, g, b) - lumaOf(kr, kg, kb));
  /* 暗且中性的底（黑 / 深灰）：色相不可信，只看亮度（摄像头没挂绿幕、自动取色取到天花板就是这一支） */
  if (km < KEY_DARK && km - Math.min(kr, kg, kb) < KEY_NEUTRAL) return lumaDiff > KEY_LUMA * 255;
  if (domChannel(r, g, b) === domChannel(kr, kg, kb)) return false;
  const dr = r / pm - kr / km;
  const dg = g / pm - kg / km;
  const db = b / pm - kb / km;
  /* 色度距离 = 根号(d2 / 3)，这里两边都平方，省掉每像素一次开方 */
  if ((dr * dr + dg * dg + db * db) > 3 * KEY_SOLID * KEY_SOLID) return true;
  /* 色相对不上不代表一定是底色：亮度差得够远，同样说明不是这块底色 */
  return lumaDiff > KEY_LUMA * 255;
}

export { clamp };
