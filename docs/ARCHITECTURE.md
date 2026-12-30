# 架构说明

## 项目定位

LivestreamAssistant 是一个本地运行的直播助手：Python（FastAPI）后端负责直播源采集、弹幕事件处理、AI 回复、TTS 播报和画面同步；前端是 Vue 3 + Vite 构建后由后端托管的界面，桌面版由 Electron 外壳启动。

## 目录结构

| 路径 | 作用 |
| --- | --- |
| `main.py`（根） | 桌面端/打包后的进程入口：日志分流后启动 `src/main.py` 的 FastAPI 应用 |
| `src/main.py` | FastAPI 应用与 lifespan：启动顺序、挂载静态前端、WebSocket、`/health` |
| `src/app/routes.py` | API 路由总表：18 个业务域统一注册到 `/api` |
| `src/app/<域>/` | 单个业务域的 `views.py`（HTTP 接口）与 `services/`（业务逻辑） |
| `src/core/` | 基础设施：`runtime.py` 运行期总装、`bootstrap.py` 启动初始化、`db/`（SQLite 存储包）、`events.py`、日志、调度等 |
| `src/config/` | Pydantic 配置模型（`models/` 按业务域拆分的包）、`migrations.py` 一次性迁移、读写与默认值 |
| `src/utils/` | 可复用能力：音频设备/播放、TTS 引擎、直播源适配、数字人渲染、媒体处理 |
| `gui/` | Vue 3 + Vite 前端与 Electron 外壳 |
| `gui/public/wall_page/` | 绿幕/直播窗口的独立静态页面（按画布数据渲染） |
| `scripts/` | 打包辅助脚本（随包附带，如抖音 companion 解锁脚本） |
| `vendor/` | 随包分发的第三方运行时（ffmpeg 等） |
| `release/` | 打包构建脚本（`build.py` / `install.py` / `fetch_ffmpeg.py` / `build_lock.py`）与构建产物（`release/dist`、安装包、`release/build`） |

## 后端分层与数据流

```
main.py (根)
  └─ src/main.py  FastAPI + lifespan
       ├─ src/core/bootstrap.py  启动：建库 + 一次性迁移
       ├─ src/app/routes.py      /api 路由注册
       │    └─ src/app/<域>/views.py   接口/参数校验
       │         └─ src/app/<域>/services/   业务逻辑
       └─ src/core/runtime.py   Runtime 单例（组装全部部件）
            ├─ tts / player / mic / recorder / video / digital / phone
            ├─ ai / broadcaster / tasks(TaskEngine) / script / sources
            └─ cookies / sessions / registry / cache_store
```

- **接口层与运行期**：`views.py` 直接调用 `runtime`（例如 `runtime.start_broadcast`、`runtime.video.status`），不直接组装底层部件；`runtime` 是唯一总装点。
- **服务层依赖注入**：服务尽量通过构造函数接收依赖（如 `TaskEngine(cfg, ai, broadcaster, video=...)` 的视频服务由 Runtime 注入），不要在服务内部反向 import `runtime`。
- **事件链路**：直播源采集 → `runtime.on_event` → 过滤（`chat/services/filters.py`）→ `TaskEngine`（AI/关键词/礼物动作）→ `Broadcaster`（TTS 合成与排队）→ `TTSManager` / `VideoSync` / 数字人。
- **配置**：`src/config/settings.py` 负责加载、校验、保存与迁移；`Runtime.apply_config(cfg)` 下发到全部部件并落盘，`Runtime.reload_config()` 从库重读并就地刷新（不写盘、不换对象，部件都持有同一份引用）。
- **本地数据**：`src/core/db/`（SQLite，按域拆分的存储包，`__init__.py` 统一重导出）为主存储，`data/config/*.json` 为按业务域拆分的镜像；`bootstrap_storage()` 按固定顺序跑建库与迁移，任一步失败都降级为内存配置继续启动。
- **错误约定**：接口层统一用 `src/core/errors.py` 的 `fail()` 返回结构化的中文错误。

## 启动与关闭顺序

`src/main.py` 的 lifespan：

1. 安装 Windows 断连噪音过滤、创建数据目录、初始化日志
2. `bootstrap_storage(runtime.cfg)`：`db.bootstrap()` → 素材默认值/清理 → `reload_config` → 端口/默认值/礼物墙/音色目录/缓存目录等一次性迁移 → 清理历史数据 → 配置镜像
3. 安装运行期日志 sink、事件循环卡顿 watchdog、环境自检
4. `await runtime.start()`（收尾残留场次、按需启动手机摄像头服务）
5. 退出时：停 watchdog → `runtime.stop()`（依次关闭登录中心、场次、播报、直播源、画面、手机、话术、数字人、TTS、录音、麦克风）→ `db.shutdown()` → 关闭 API 层的长连接（`close_api_clients()`）

健康检查：根路径 `GET /health` 给 Electron 外壳和打包冒烟使用；`GET /api/health` 在业务域内提供带时间戳的状态。两个都保留。

## 前端结构

- `gui/src/App.vue`：启动等待 → 主界面；顶栏、侧栏页签与全局模态框。
- `gui/src/lib/store.js`：全局响应式状态、配置自动保存（防抖 + 版本号防覆盖）、WebSocket 与状态轮询。
- `gui/src/lib/http.js`：原生 fetch 封装（自动 `/api` 前缀、超时、统一错误）；前端禁止引入第三方 HTTP 库。
- `gui/src/views/`：按业务域拆分的页面（直播平台、实时消息、话术、TTS、数字人、视频画布、备份还原等）。
- `gui/src/components/`：可复用件（画布舞台、素材/模型对话框、平台推送面板等）。
- `gui/src/lib/`：画布/滤镜/场景等领域模型与工具。
- `gui/electron/`：Electron 主进程（窗口管理、后端进程拉起、托盘、打包路径）；`paths.cjs` 负责数据根目录与旧目录迁移。

## 扩展约定

- 新增业务域：在 `src/app/<域>/` 下提供 `views.py`（导出 `routers` 列表）与 `services/`，然后在 `src/app/routes.py` 的 `DOMAIN_ROUTERS` 登记；需要开放接口的域把 `open_router` 放在业务 `router` 前面。
- 修改启动迁移：在 `src/core/bootstrap.py` 中按依赖顺序追加，不要散落到应用入口。
- 修改配置字段：同时更新 `src/config/models/`（按域分片，`__init__.py` 重导出）与默认值/迁移逻辑；下发使用 `runtime.apply_config`，不要在其他模块自行写盘。
- 大文件拆分约定：服务层大模块按职责拆为 mixin / 纯函数辅助模块并在原位置保留显式重导出（旧导入路径不变）；前端大组件把状态与交互逻辑抽为 `gui/src/lib/*.js` 组合式（绑定名与模板不变）、大样式块抽为同名 `.css`（通过 `style scoped src` 引用）。
- 前端接口调用统一走 `lib/http.js` 与 `lib/store.js`；需要全局保存的配置直接写 `state.cfg` 并依赖自动保存。

## 已知取舍

- `src/app/tts/services/voice_assets.py` 仍直接读取全局 `runtime`（音色目录解析需要当前 TTS 配置），属于待收敛的耦合点。
- 已拆分的大文件：后端 `video_sync` / `digital_human` / `broadcast_service` / `task_engine` / `db` / `models` / `settings` / `bilibili` / `web_base` / `meituan_pike` / `ai_client`；前端多个大 Vue 的样式与逻辑已抽为 `lib/*.js` 组合式。
- 仍偏大的文件：`src/app/video/wall_page/wall.js`（约 4300 行，单个 IIFE 内大量共享闭包状态，继续拆分需先梳理状态边界）、若干 Vue 视图（1000~1600 行，主要是模板与业务编排本身）。
