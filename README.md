<p align="center">
  <img src="build/icon.png" width="128" alt="鉴翎图标">
</p>

<h1 align="center">PlumeLens / 鉴翎</h1>

<p align="center">
  面向鸟类摄影爱好者的本地选片工具，提供鸟类检测、画质评估、鸟种识别与人工复核。
</p>

<p align="center">
  <a href="https://github.com/wlfcss/PlumeLens/actions/workflows/ci.yml"><img alt="CI 质量检查" src="https://github.com/wlfcss/PlumeLens/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/wlfcss/PlumeLens/actions/workflows/mac-build.yml"><img alt="macOS 构建状态" src="https://github.com/wlfcss/PlumeLens/actions/workflows/mac-build.yml/badge.svg"></a>
  <img alt="版本 0.7.11" src="https://img.shields.io/badge/version-0.7.11-white">
  <img alt="macOS 14+ arm64" src="https://img.shields.io/badge/platform-macOS%2014%2B%20arm64-111111">
  <a href="https://github.com/wlfcss/PlumeLens/actions/workflows/windows-build.yml"><img alt="Windows 构建状态" src="https://github.com/wlfcss/PlumeLens/actions/workflows/windows-build.yml/badge.svg"></a>
  <img alt="Windows x64" src="https://img.shields.io/badge/platform-Windows%20x64-111111">
  <img alt="本地分析" src="https://img.shields.io/badge/inference-local-74F69C">
  <a href="LICENSE"><img alt="GPL-3.0 许可证" src="https://img.shields.io/badge/license-GPL--3.0-FFD45A"></a>
</p>

![鸟种筛选界面](assets/readme/species-filter.png)

## 下载安装

发行版均随附本地分析所需的完整模型。请前往 [GitHub Releases](https://github.com/wlfcss/PlumeLens/releases) 按平台下载安装包和 `.sha256` 校验文件，将两者放在同一目录。下表以 0.7.11 为例，实际文件名以发布页为准。

| 平台                   | 获取方式                                                                                                            | 安装说明                                        |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------- |
| macOS 14+ · Apple 芯片 | [最新发行版](https://github.com/wlfcss/PlumeLens/releases/latest)（`PlumeLens-0.7.11-arm64.dmg` + `.sha256`）       | 打开镜像，将 `PlumeLens.app` 拖入「应用程序」。 |
| Windows x64            | [最新发行版](https://github.com/wlfcss/PlumeLens/releases/latest)（`PlumeLens-0.7.11-Windows-x64.zip` + `.sha256`） | 完整解压到独立文件夹，双击 `PlumeLens.exe`。    |

macOS 可在下载目录执行 `shasum -a 256 -c PlumeLens-0.7.11-arm64.dmg.sha256`。Windows 的校验命令和 AMD 加速设置见 [Windows 指南](WINDOWS.md)。

> **升级前请先退出鉴翎并备份应用数据目录。** 0.7.11 首次打开时会升级图库数据库，已有的评级和鸟种修正会保留。首次更新旧文件夹可能需要更多时间核对原片。macOS 13 用户请继续使用 [0.7.8](https://github.com/wlfcss/PlumeLens/releases/tag/v0.7.8)。

## 主要功能

| 功能       | 说明                                                             |
| ---------- | ---------------------------------------------------------------- |
| 照片筛选   | 按精选、可用、记录、淘汰分档，结合鸟种、飞版和关键词筛选         |
| 深度复核   | 查看检测框、姿态、画质裁切和 EXIF，人工调整评级与鸟种            |
| 分组浏览   | 按场景组织照片，支持连拍堆叠、组视图和平铺视图                   |
| 照片导出   | 按当前筛选或自定档位导出，支持照片格式选择、XMP 元数据与中文清单 |
| 羽迹图鉴   | 汇总鸟种记录，查看保护等级、物种资料与拍摄地点                   |
| 文件夹管理 | 保存工作记录，支持源目录移动后的重新关联                         |
| 诊断日志   | 本地运行日志自主开关，记录硬件与任务耗时并支持一键导出脱敏日志包 |

分析在本机完成，不修改源照片；人工评级与鸟种修正优先于模型结果。

## 界面预览

| 开始                                        | 选片                                            | 羽迹                                          |
| ------------------------------------------- | ----------------------------------------------- | --------------------------------------------- |
| ![开始界面](assets/readme/start-screen.png) | ![选片界面](assets/readme/selection-screen.png) | ![羽迹界面](assets/readme/archive-screen.png) |

截图来自使用随附授权图片构建的演示图库，鸟种与评级已人工确认。图片作者及许可见[第三方图片归因](resources/species-artwork/THIRD_PARTY_ATTRIBUTIONS.md)。

## 0.7.11 更新

- A/B 对比时可以在两侧分别选鸟。重新分析后，清除一只鸟的标注不会再误删其他鸟的标注。
- 重新关联文件夹后，缺少个别照片也能导出其余照片。不同文件夹里的同名照片合并导出时，JPEG、RAW 和 XMP 会保持配对。
- 羽迹地图会在地点解析完成后自动刷新。没有匹配到城市的照片仍可从列表查看。

[0.7.11 发布说明](docs/releases/0.7.11.md) · [完整更新日志](CHANGELOG.md) · [下载已发布版本](https://github.com/wlfcss/PlumeLens/releases/latest)

| 历史版本                          | 主要更新                                               |
| --------------------------------- | ------------------------------------------------------ |
| [0.7.10](docs/releases/0.7.10.md) | 连拍每组留片、头眼清晰度复核、Windows 冷启动           |
| 0.7.9                             | Electron 45、日志与诊断、A/B 复核、Lightroom 导出预设  |
| 0.7.8                             | Windows x64 便携包、AMD 原生加速、RAW 预览与资源自适应 |
| 0.7.7                             | 鸟种多选与筛选导出、人工复核及任务恢复                 |
| 0.7.6                             | 后台导出、格式选择、工作集文件夹移除                   |
| 0.7.5                             | 前端结构整理、离线鸟种封面、安全与测试完善             |
| 0.7.0                             | DINOv3 species v4、姿态与飞版分析、复核及羽迹功能更新  |

## 分析与分级

![本地推理流程](assets/readme/model-pipeline.svg)

| 阶段       | 模型                                       | 输出                                  |
| ---------- | ------------------------------------------ | ------------------------------------- |
| 鸟类检测   | YOLOv26l-bird-det v1.1                     | 鸟类位置与检测框                      |
| 姿态与飞版 | bird_visibility v2.0、flight classifier v1 | 11 个关键点、部位可见性与飞行状态     |
| 画质评估   | CLIPIQA+、HyperIQA                         | 语义画质与技术画质评分                |
| 鸟种识别   | DINOv3 species v4                          | 1591 类鸟种，区分已识别、待审和未识别 |

基础画质分由 `0.40 × CLIPIQA+ + 0.60 × HyperIQA` 计算，系统档位再按姿态可见性与飞行状态调整。人工评级可覆盖系统档位。

| 档位 | 基础分数           |
| ---- | ------------------ |
| 精选 | ≥ 0.75             |
| 可用 | 0.60 ≤ 分数 < 0.75 |
| 记录 | 0.45 ≤ 分数 < 0.60 |
| 淘汰 | < 0.45             |

待审判断可用于选片筛选；羽迹统计仅接收符合档位要求、物种归属可信的照片。模型规格、校准策略与许可见[模型说明](engine/models/README.md)。

## 技术架构与数据

![系统架构](assets/readme/system-architecture.svg)

桌面端使用 Electron 45、React 19 和 TypeScript；后端使用 Python、FastAPI 与 SQLite WAL。检测、姿态、飞版和画质模型由 ONNX Runtime 执行，鸟种识别由 PyTorch 与 transformers 执行。

- 照片分析无需上传原片；地图查询和版本检查可能联网。
- 数据库、缩略图、任务记录及可选的本地运行日志均保存在应用数据目录；日志默认征得用户同意后开启，照片文件名经单向哈希匿名处理，绝不自动上传，可随时在「设置 → 日志与诊断」中开关或导出脱敏诊断包。
- 导出写入单独选择的目标目录，不修改源照片。
- 桌面端通过本地鉴权接口访问后端，缩略图使用受限的本地协议加载。

## 开发与构建

开发环境使用 Node.js 24、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。macOS CI 使用 Python 3.11，Windows CI 使用 Python 3.12；提供 macOS arm64 DMG 与 Windows x64 便携包。

```bash
git clone https://github.com/wlfcss/PlumeLens.git
cd PlumeLens
npm ci
uv sync --locked --extra dev
```

启动桌面端前，按[模型说明](engine/models/README.md)恢复未入 Git 的权重，然后执行 `npm start`。单独启动后端用 `uv run python -m engine`。命令均在仓库根目录执行。

首次运行 Web E2E 前，执行 `npx playwright install chromium` 安装测试浏览器。修改推理与重试逻辑时，可按 [Workbench 规格索引](.wb/README.md) 定位行为约定和对应回归测试。

常用检查：

```bash
npm run typecheck
npm run lint
npm test
npm run build
npm run test:e2e
uv run ruff check .
uv run pyright
uv run pytest -m "not integration"
```

macOS 打包：

```bash
npm run dist:mac
```

Windows AMD 开发与打包（PowerShell）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup-windows-amd.ps1
$env:PLUMELENS_PYTHON = "$pwd\.venv-amd\Scripts\python.exe"
npm run dist:win
```

Windows 发行包解压后运行 `PlumeLens.exe`；首次启用原生 AMD 检测可先运行随包的 `prepare-windows-gpu.cmd`。应用会根据 CPU、内存和可用 GPU 后端设置并发，并在内存紧张时减少新任务。AMD 依赖版本、设备目标与手动覆盖见 [Windows 指南](WINDOWS.md)。

产物位于 `release/`。PR 与主分支由 [CI 质量检查](.github/workflows/ci.yml) 在 Linux 上统一执行静态检查、前后端单元测试、生产构建与 Web Playwright E2E；主分支与手动操作分别触发 [macOS 构建](.github/workflows/mac-build.yml) 与 [Windows 构建](.github/workflows/windows-build.yml) 完成模型 SHA-256 校验、后端冻结、打包与实包冒烟验证；版本标签由 [协同发布工作流](.github/workflows/release.yml) 待双端构建与验收均通过后统一发布至 GitHub Release。

## 许可证

代码采用 [GPL-3.0](LICENSE)。模型权重、分类数据和鸟类图片按各自来源许可使用，详见[模型说明](engine/models/README.md)与[图片归因](resources/species-artwork/THIRD_PARTY_ATTRIBUTIONS.md)。
