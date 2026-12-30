/* 轮播池文本解析（纯函数）：供实时话术页把纯文本 ↔ 表格行互转。 */
export const MAX_ROW_CHARS = 30;
export const POOL_AUDIO_PREFIX = '@audio:';
export const POOL_AUDIO_SUFFIX = /\.(wav|mp3|m4a|flac|ogg)$/i;

export function cleanScene(raw) {
  return String(raw || '')
    .replace(/[\t\r\n]+/g, ' ')
    .replace(/^[【\[]|[】\]]$/g, '')
    .trim()
    .slice(0, 24);
}

/* 把「--- 【开场暖场·建立信任】欢迎…」拆成 { scene, rest }；不是场景标题返回 null */
export function parseSceneHeading(text) {
  const line = String(text || '').trim();
  if (!line) return null;
  let m = line.match(/^(?:[-—–=*#>_]{2,}\s*)?【\s*([^】]{1,24}?)\s*】\s*(.*)$/);
  if (m) return { scene: cleanScene(m[1]), rest: m[2] || '' };
  m = line.match(/^#{1,4}\s+(.{1,24})$/);
  if (m) return { scene: cleanScene(m[1]), rest: '' };
  m = line.match(/^(?:场景|环节|画面)\s*[一二三四五六七八九十\d]*\s*[：:]\s*(.{1,24})$/);
  if (m) return { scene: cleanScene(m[1]), rest: '' };
  return null;
}

/* AI 开场常把提示词要求复述一遍（「以下是一份…约2000字」「语气自然…」「突出卖点…」），这些不是话术 */
export const META_LINE_PATTERNS = [
  /以下是[一]?[份段]/,
  /^\s*约?\s*\d{3,5}\s*字/,
  /分段清晰/,
  /^语气自然/,
  /^突出卖点/,
  /避免绝对化/,
  /^要求[：:]/,
  /^说明[：:]/,
  /^注[：:]/,
];
export function isMetaLine(text) {
  const line = String(text || '').trim();
  return !!line && META_LINE_PATTERNS.some((re) => re.test(line));
}

export function splitScenePrefix(line) {
  const raw = String(line || '');
  const idx = raw.indexOf('\t');
  if (idx < 0) return { hasTab: false, scene: '', text: raw };
  return { hasTab: true, scene: cleanScene(raw.slice(0, idx)), text: raw.slice(idx + 1) };
}

/* 单段超长（标点之间仍超过上限）时按字数硬切；{变量} 整个保留，不切坏 */
export function chunkByLength(text, max) {
  const out = [];
  let buf = '';
  let i = 0;
  while (i < text.length) {
    let token = text[i];
    if (token === '{') {
      const close = text.indexOf('}', i + 1);
      if (close > i) token = text.slice(i, close + 1);
    }
    if (buf && buf.length + token.length > max) {
      out.push(buf);
      buf = '';
    }
    if (token.length > max) {
      let rest = token;
      while (rest.length > max) {
        out.push(rest.slice(0, max));
        rest = rest.slice(max);
      }
      buf = rest;
    } else {
      buf += token;
    }
    i += token.length;
  }
  if (buf) out.push(buf);
  return out;
}

/* 一行 → 若干条 ≤max 字的短句：优先在标点后断句，再把短段贪心合并到上限 */
export function splitLine(line, max = MAX_ROW_CHARS) {
  // 话术正文里不留 TAB：TAB 是「场景 / 话术」的存储分隔符
  const text = String(line || '').replace(/\t/g, ' ').trim();
  if (!text) return [];
  if (text.length <= max) return [text];
  const segs = text.split(/(?<=[。！？!?；;，,、：:])/).map((s) => s.trim()).filter((s) => !!s);
  const out = [];
  let buf = '';
  const flush = () => { if (buf) { out.push(buf); buf = ''; } };
  (segs.length ? segs : [text]).forEach((seg) => {
    if (seg.length > max) {
      flush();
      const chunks = chunkByLength(seg, max);
      if (chunks.length) {
        out.push(...chunks.slice(0, -1));
        buf = chunks[chunks.length - 1];
      }
      return;
    }
    if (buf.length + seg.length <= max) {
      buf += seg;
    } else {
      flush();
      buf = seg;
    }
  });
  flush();
  return out.filter((x) => !!x.trim());
}

export function parsePoolText(text, newRow, options = {}) {
  const rawLines = String(text || '').split(/\r?\n/);
  /* 旧版本按 30 字切句时把 @audio:... 音频行也切碎了：这里先把连续片段拼回去，
     避免刷新一次就把一条音频变成好几行。 */
  for (let i = 0; i < rawLines.length; i += 1) {
    let line = String(rawLines[i] || '');
    if (!line.startsWith(POOL_AUDIO_PREFIX) || POOL_AUDIO_SUFFIX.test(line)) continue;
    let j = i + 1;
    while (j < rawLines.length) {
      const next = String(rawLines[j] || '').trim();
      if (!next || next.startsWith(POOL_AUDIO_PREFIX)) break;
      line += next;
      if (POOL_AUDIO_SUFFIX.test(line)) {
        rawLines.splice(i, j - i + 1, line);
        break;
      }
      j += 1;
    }
  }
  const tabFormat = rawLines.some((line) => line.includes('\t'));
  let lines = rawLines;
  if (options.dropPreamble) {
    const first = rawLines.findIndex((line) => !!parseSceneHeading(splitScenePrefix(line).text));
    if (first > 0) lines = rawLines.slice(first);
  }
  const out = [];
  let runningScene = '';
  lines.forEach((raw) => {
    // 只去掉行首空白：行尾的 TAB 是「场景 + 空话术」的空行标记，trim() 会把它吃掉
    const prefixed = splitScenePrefix(String(raw).replace(/^[ \t]+/, ''));
    const body = prefixed.text.trim();
    if (!body) return;
    if (options.dropMeta && isMetaLine(body)) return;
    const heading = parseSceneHeading(body);
    if (heading) {
      runningScene = heading.scene;
      splitLine(heading.rest).forEach((piece) => out.push(newRow(heading.scene, piece)));
      return;
    }
    const scene = prefixed.hasTab ? prefixed.scene : (tabFormat ? '' : runningScene);
    /* 音频素材行（@audio:... / xxx.wav）整行保留，不能按 30 字切句，否则刷新后会被拆成好几行 */
    if (body.startsWith(POOL_AUDIO_PREFIX) || POOL_AUDIO_SUFFIX.test(body)) {
      out.push(newRow(scene, body));
      return;
    }
    splitLine(prefixed.text).forEach((piece) => out.push(newRow(scene, piece)));
  });
  return out;
}

export function rowsFromText(text, newRow) {
  const out = parsePoolText(text, newRow);
  return out.length ? out : [newRow('', '')];
}
