# 内置运行时（ffmpeg / ffplay）

本目录下的可执行文件会由 `release/build.py` 原样复制进安装包的
`resources/backend/_internal/vendor/ffmpeg/`，运行期由
`src/core/ffmpeg.py` 优先命中。**安装后不需要再装 ffmpeg、ffplay，
也不需要它们进 PATH**——这是「装完即用」的硬前提。

| 文件 | 版本 | 大小 | 用途 |
| --- | --- | --- | --- |
| `ffmpeg.exe` | 7.1-essentials_build（gyan.dev，静态单文件） | 87.6 MB | TTS/音频转 wav、变速变调（`src/utils/audio/player.py`） |
| `ffplay.exe` | 8.1.2-essentials_build（gyan.dev，静态单文件） | 103.4 MB | 音画同步的绿幕播放器（`src/app/video/services/video_sync.py`） |
| `LICENSE.txt` | — | 35 KB | FFmpeg 项目许可证说明 |

两个都是 **static** 构建：不依赖任何 av*/sw* dll，没有再分发 dll 的问题，
复制到任何目录双击即可运行（`ffmpeg.exe -version` / `ffplay.exe -version` 自检）。

## 为什么是这两个版本

- `ffmpeg.exe` 采用 gyan.dev 的 essentials 构建：`--enable-gpl --enable-static --enable-sdl2 ...`，
  与项目里调用它的参数保持一致。
- 音画同步播放器用同系列的 gyan.dev essentials 静态 `ffplay.exe`，参数与 `video_sync.py` 里的
  `-window_title / -volume / -loop / -autoexit` 完全对得上。

## 许可证

两个二进制都是 GPL v3 构建（`--enable-gpl --enable-version3`），随包分发即需遵守 GPL：
源码可从 <https://ffmpeg.org/download.html> 获取，构建脚本与完整 configure 见
<https://www.gyan.dev/ffmpeg/builds/>。`LICENSE.txt` 是 FFmpeg 官方许可证原文。

## 升级方式

从 <https://www.gyan.dev/ffmpeg/builds/> 下载 `ffmpeg-release-essentials` 与
`ffplay-release-essentials`（static 版），替换本目录同名文件后重新打包；
`release/build.py` 会打印复制进包的实际大小，`release/install.py` 会在打包前
校验这两个文件是否存在，打包后校验它们是否真的进了包。
