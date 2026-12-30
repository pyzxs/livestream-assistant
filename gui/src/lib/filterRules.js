/* 过滤规则：文本解析 + 人话标签（2026-12-08 用户：「很多客户不会写正则」）。
 *
 * 配置里存的仍是「一行一条」的纯文本（语法见 src/app/chat/services/filters.py）：
 *   - 不带前缀：通配符匹配，按「包含」语义，* = 任意多字符，? = 单字符
 *   - re: 开头：正则
 *   - # 开头 / 空行：注释，后端跳过；前端不展示，但删改规则时原样保留
 * 这里只做三件事：把文本拆成规则行、给规则起一个能看懂的名字、按行增删。
 * 不改存储格式 —— 老配置、老版本、客服发来的规则包都还能直接粘贴进来。
 */

export const RE_PREFIX = /^re:/i;

/** 按行拆分（只认 \n / \r\n，和后端的 splitlines 对齐）。 */
export function splitLines(raw) {
  return String(raw == null ? '' : raw).split(/\r?\n/);
}

/** 规则行的「身份」：去掉首尾空白，re: 前缀统一成小写、去掉前缀后的空白。 */
export function normalizeRuleLine(raw) {
  const text = String(raw == null ? '' : raw).trim();
  if (!RE_PREFIX.test(text)) return text;
  return 're:' + text.slice(3).trim();
}

/** 转义成正则字面量（只转义 JS 正则元字符，中文/字母原样）。 */
export function escapeRegExp(text) {
  return String(text == null ? '' : text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** 通配符 → 正则：和后端 filters.Rule.match 的「包含」语义保持一致。 */
export function globToRegExp(glob) {
  const core = escapeRegExp(glob).replace(/\\\*/g, '.*').replace(/\\\?/g, '.');
  return new RegExp(core);
}

/**
 * 把配置文本解析成规则行。
 * 返回的 index 是它在原文里的行下标（删行用），line 是 1 起算的行号（报错用）。
 */
export function parseRuleLines(raw) {
  const out = [];
  splitLines(raw).forEach((line, index) => {
    let text = line.trim();
    let disabled = false;
    /* 「#!」= 前端存的「已关闭规则」：后端只认 # 开头是注释，天然会跳过；
       普通 # 注释仍不进列表。放在 # 判断之前，别让停用的规则被当注释吞掉。 */
    if (text.startsWith('#!')) {
      disabled = true;
      text = text.slice(2).trim();
      if (!text) return;
    } else if (!text || text.charAt(0) === '#') {
      return;
    }
    const base = { index, line: index + 1, raw: text, disabled };
    if (RE_PREFIX.test(text)) {
      out.push({ ...base, kind: 'regex', pattern: text.slice(3).trim() });
      return;
    }
    out.push({ ...base, kind: 'glob', pattern: text });
  });
  return out;
}

/** 追加一条规则：保留原有注释与空行，只在末尾接一行（不写多余的空行）。 */
export function appendRule(raw, rule) {
  const line = String(rule == null ? '' : rule).trim();
  const text = String(raw == null ? '' : raw);
  if (!line) return text;
  const body = text.replace(/\s+$/, '');
  return body ? body + '\n' + line : line;
}

/**
 * 启用 / 停用一条规则：停用写成「#! 规则」。
 * 好处是后端 filters.py 不用改（# 开头本来就跳过），老版本读到也只是当注释，
 * 降级不会把停用的规则重新放出来。
 */
export function setRuleDisabled(raw, index, disabled) {
  const lines = splitLines(raw);
  if (!Number.isInteger(index) || index < 0 || index >= lines.length) return String(raw == null ? '' : raw);
  const text = lines[index].trim();
  const body = text.startsWith('#!') ? text.slice(2).trim() : text;
  if (!body) return String(raw == null ? '' : raw);
  lines[index] = disabled ? '#! ' + body : body;
  return lines.join('\n');
}

/** 删掉原文第 index 行（index 来自 parseRuleLines 的 index）。 */
export function removeRuleAt(raw, index) {
  const lines = splitLines(raw);
  if (!Number.isInteger(index) || index < 0 || index >= lines.length) return String(raw == null ? '' : raw);
  lines.splice(index, 1);
  return lines.join('\n');
}

/** 文本里是不是已经有这条规则（re: 前缀与首尾空白不算区别）。 */
export function hasRule(raw, rule) {
  const want = normalizeRuleLine(rule);
  if (!want) return false;
  return parseRuleLines(raw).some((item) => normalizeRuleLine(item.raw) === want);
}

/** 命中预设（含别名，例如老默认值里的「私聊*」）。 */
export function findPresetFor(raw, presets) {
  const want = normalizeRuleLine(raw);
  if (!want) return null;
  for (const preset of presets || []) {
    if (normalizeRuleLine(preset.rule) === want) return preset;
    const aliases = preset.aliases || [];
    if (aliases.some((alias) => normalizeRuleLine(alias) === want)) return preset;
  }
  return null;
}

/**
 * 给一条规则起个人话名字。
 * 认识的预设直接叫预设名；普通词叫「包含」；再简单一点的正则（^词 / 词$ / ^词$）
 * 翻译成中文；剩下真正复杂的正则才显示「自定义正则」并把原文露出来。
 */
export function describeRule(rule, presets) {
  const preset = findPresetFor(rule.raw, presets);
  if (preset) return { label: preset.name, sub: '' };
  if (rule.kind === 'glob') {
    const glob = /[*?]/.test(rule.pattern);
    return { label: (glob ? '通配「' : '包含「') + rule.pattern + '」', sub: '' };
  }
  const simple = simpleRegexLabel(rule.pattern);
  if (simple) return { label: simple, sub: '' };
  return { label: '自定义正则', sub: rule.raw };
}

/** 简单正则翻成人话；复杂的一律回空串，交给「自定义正则」。 */
function simpleRegexLabel(pattern) {
  /* 只翻译「字面量 + 锚点」这几种，带任何元字符（含反斜杠）都不猜，避免翻错。 */
  const hit = /^(\^)?([^^$\\[\](){}|+*?.]+)(\$)?$/.exec(String(pattern == null ? '' : pattern));
  if (!hit) return '';
  const body = hit[2];
  const head = !!hit[1];
  const tail = !!hit[3];
  if (head && tail) return '整条就是「' + body + '」';
  if (head) return '以「' + body + '」开头';
  if (tail) return '以「' + body + '」结尾';
  return '';
}

/** 规则的「匹配方式」徽标：包含 / 通配 / 正则 / 写错。 */
export function ruleKindLabel(rule, bad) {
  if (bad) return '写错';
  if (rule.kind === 'regex') return '正则';
  return /[*?]/.test(rule.pattern) ? '通配' : '包含';
}

/**
 * 把「包含 / 开头 / 正则」变成实际写进配置的一行。
 * 包含遇到 * ?（通配符）时改用正则转义，免得客户输入的字面量被当成通配符。
 */
export function buildRule(mode, input) {
  const text = String(input == null ? '' : input).trim();
  if (!text) return '';
  if (mode === 'regex') return RE_PREFIX.test(text) ? text : 're:' + text;
  const escaped = escapeRegExp(text);
  if (mode === 'starts') return 're:^' + escaped;
  return /[*?]/.test(text) ? 're:' + escaped : text;
}

/** 添加面板里的「将添加：……」预览文案。 */
export function describeBuilder(mode, input) {
  const text = String(input == null ? '' : input).trim();
  if (!text) return '';
  if (mode === 'starts') return '以「' + text + '」开头';
  if (mode === 'regex') return '正则：' + (RE_PREFIX.test(text) ? text : 're:' + text);
  return '包含「' + text + '」';
}
