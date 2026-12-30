# 视频号直播礼物图标来源说明

## gift-001.png（爱心）

- **礼物名称**：爱心（视频号最基础的礼物，1 微信豆）
- **来源**：视频号官方 CDN（真实图标，非 AI 生成）
- **原始地址**：`https://wxapp.tc.qq.com/251/20304/stodownload?m=4aaf09e7845404639085e8eca0bee7a4&filekey=30340201010420301e020200fb0402534804104aaf09e7845404639085e8eca0bee7a402023345040d00000004627466730000000132&hy=SH&storeid=161aa146c0004201b00000000000000fb00004f5053482c56eb40b6572d095&dotrans=0&bizid=1023&adaptivelytrans=0`
- **原始规格**：144×144 PNG，RGBA 透明背景
- **处理**：缩放为 96×96 RGBA，与上级 `douyin` 目录图标规格保持一致
- **数据来源**：CSDN 文章《视频号弹幕分析-主要礼物部分思路分析》(https://blog.csdn.net/loveljsheng/article/details/130693888) 公开的礼物消息 JSON 中的 `thumbnail_file_url`

## 说明

经网络检索，视频号礼物的完整图标列表没有公开的免费资源包：
- 唯一公开真实 CDN 链接的技术文章仅给出了「爱心」一个礼物的完整数据
- 各素材站（千库网、潮国创意、我图网等）的「视频号直播间礼物图标」多为付费 VIP 素材，且非视频号官方原图
- 官方《视频号直播打赏礼物设计规范》页面只提供设计规范和 AE 模板，不提供现成礼物图标

如需获取更多真实图标，可行途径：
1. 登录视频号助手后台，从礼物面板/礼物消息接口（`/cgi-bin/mmfinderassistant-bin/live/msg`）抓取 `reward_gift.thumbnail_file_url`
2. 使用已开源的抓取工具（如 `Get-Tencent-Video-Live-Barrage-Gifts`、`wxlivespy`）扫码登录后采集礼物消息
