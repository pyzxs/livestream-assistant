/* 常用过滤规则库（2026-12-08 用户：「很多客户不会写正则」）。
 *
 * 一条预设 = 人话名字 + 例子 + 真正写进配置的那一行。客户只用点，不用看 re:。
 * 数组顺序就是面板里的顺序；recommended 的几条用于「空列表一键补齐」和出厂默认。
 *
 * 规则语法见 src/app/chat/services/filters.py：
 *   不带前缀按「包含」匹配（* 任意多字符、? 单字符），re: 开头按正则。
 * 写预设时的口径：
 *   - 只收「明显不该回」的，宁可少收：误杀正常弹幕，主播只会觉得 AI 坏了；
 *   - 正则都带边界（^ / $）或明确的长串，避免 *关键词* 这种大网（Discord 的
 *     Scunthorpe 教训：*ass* 会命中 class / assist）；
 *   - aliases 只用于认老默认值（例如老配置里的「私聊*」），点添加时仍写 rule。
 */

export const CONTENT_PRESETS = [
  {
    id: 'no-content',
    name: '纯数字 / 纯符号 / 纯表情',
    sample: '666、1111、。。。、😂😂',
    rule: 're:^[\\d\\W_]+$',
    recommended: true,
  },
  {
    id: 'emote-only',
    name: '括号表情 / 表情包',
    sample: '[微笑]、[捂脸]、[打call]',
    rule: 're:^(\\s*\\[[^\\]]{1,20}\\]\\s*)+$',
    recommended: true,
  },
  {
    id: 'wechat',
    name: '加微信 / 加 V',
    sample: '加微信、加v、加微',
    rule: 're:加\\s*[vV微]',
    recommended: true,
  },
  {
    id: 'private-chat',
    name: '私聊',
    sample: '私聊、私聊我',
    rule: '私聊',
    /* 出厂默认写的是「私聊*」（通配符按包含语义，和「私聊」等价），认它别重复添加 */
    aliases: ['私聊*'],
    recommended: true,
  },
  {
    id: 'private-message',
    name: '私信',
    sample: '私信我、私信发你',
    rule: '私信',
  },
  {
    id: 'contact',
    name: 'QQ / 手机号',
    sample: '6 位以上连续数字',
    rule: 're:\\d{6,}',
  },
  {
    id: 'repeat',
    name: '重复刷屏',
    sample: '哈哈哈哈哈哈、666666',
    rule: 're:(.)\\1{5,}',
  },
  {
    id: 'ad',
    name: '引流广告',
    sample: '点我主页、看简介、加粉丝群',
    rule: 're:(点我主页|看简介|粉丝群|福利群|加群)',
  },
];

export const USERNAME_PRESETS = [
  {
    id: 'platform-name',
    name: '平台默认昵称',
    sample: '用户8888、游客1234、抖音用户abc',
    rule: 're:^(用户|游客|抖音用户|快手用户|b站用户|B站用户|小红书用户|视频号用户)',
    recommended: true,
  },
  {
    id: 'fan-viewer',
    name: '粉丝 / 观众',
    sample: '粉丝123、观众abc',
    rule: 're:^(粉丝|观众)',
    recommended: true,
  },
  {
    id: 'placeholder',
    name: '纯数字 / 下划线昵称',
    sample: '12345678、____',
    rule: 're:^[\\d_]+$',
    recommended: true,
  },
  {
    id: 'contact-name',
    name: '昵称带联系方式',
    sample: '微信、vx、加v、QQ',
    rule: 're:微信|[vV][xX]|[Qq][Qq]|加\\s*[vV微]',
  },
  {
    id: 'bot',
    name: '机器人 / 官方号',
    sample: 'bot、机器人、官方',
    rule: 're:([Bb][Oo][Tt]|机器人|官方)',
  },
  {
    id: 'long-digits',
    name: '昵称带长串数字',
    sample: '小明1234567',
    rule: 're:\\d{5,}',
  },
];

/* 输出过滤（P0）：AI 生成的回复里出现导流 / 联系方式 / 链接就拦下不播报。
 * 规则作用在「模型输出的文本」上，不是观众弹幕，所以单独一套预设。 */
export const OUTPUT_PRESETS = [
  {
    id: 'out-wechat',
    name: '加微信 / V',
    sample: '加我微信、加vx',
    rule: 're:加\s*[vV微]',
    recommended: true,
  },
  {
    id: 'out-contact',
    name: '微信号 / QQ 号',
    sample: '微信：abc12345、vx: xiaoliu',
    rule: 're:(微信|vx|wx|QQ|qq)\s*[:：]?\s*[A-Za-z0-9_-]{4,}',
    recommended: true,
  },
  {
    id: 'out-url',
    name: '网址链接',
    sample: 'https://example.com、www.xxx.com',
    rule: 're:(https?://|www\.)',
    recommended: true,
  },
  {
    id: 'out-phone',
    name: '手机号',
    sample: '13800138000',
    rule: 're:1[3-9]\d{9}',
    recommended: true,
  },
  {
    id: 'out-ad',
    name: '引流广告',
    sample: '点我主页、看简介、加粉丝群',
    rule: 're:(点我主页|看简介|粉丝群|福利群|加群)',
  },
];

/** 这一栏该用哪套预设。 */
export function presetsFor(kind) {
  if (kind === 'username') return USERNAME_PRESETS;
  if (kind === 'output') return OUTPUT_PRESETS;
  return CONTENT_PRESETS;
}
