# XiaoJu Desk（小橘子桌面小终端）

把抽屉里吃灰的旧 OLED 手机，3 分钟改成一台纯黑 `#000000` 桌面小终端。

**零第三方 Python 依赖**（只需 Python 3.9+ 标准库），不用写 App，旧手机浏览器打开即用，支持 PWA 全屏与 OLED 防烧屏像素微漂移。

## 系统框架与能力边界

![XiaoJu Desk 架构总览](./assets/architecture.svg)

项目采用**「展示层 + 零依赖核心服务 + HTTP 扩展层」**的三层解耦设计：

- **01 · 显示终端层（旧手机）**：不安装任何原生 App，通过局域网浏览器「添加到主屏幕」以纯黑 `#000000` PWA 全屏运行，所有动效由 HTML5 Canvas 实时渲染。
- **02 · 开源核心服务（`app.py`，本仓库主体）**：单文件纯 Python 标准库服务，负责提供 Canvas 前端、跨平台本机硬件监控、实时天气与网络/服务探针，并对外暴露一组标准 HTTP API。
- **03 · 进阶扩展层（按需自接，未打包进本仓库）**：语音伴侣、私有曲库、多机音频桥接等重度依赖个人硬件环境和大体积模型的能力，通过 `POST /api/*` 与核心服务解耦通信。

## 开源包含 vs. 未包含内容说明

很多朋友看完演示视频会关心「为什么里面没有本地语音唤醒 / 双机共享麦克风 / Navidrome 自动续播」，这里把本仓库的边界提前说明清楚，避免大家踩坑：

| 模块 | 本仓库状态 | 说明与接入方式 |
| :--- | :--- | :--- |
| **纯黑 OLED 发光猫眼待机** | ✅ 已包含（开箱即用） | 支持大范围微漂移防烧屏、双击按需前置摄像头追脸（25 秒自动关闭降温）。 |
| **一镜到底像素小猫 & 实时天气营地** | ✅ 已包含（开箱即用） | 点击或定时触发小猫拉出主屏；自动同步昼夜与当地天气（雨撑红伞 / 雪生篝火 / 摸猫飘爱心）。 |
| **本机实时监控 & 自定义服务探针** | ✅ 已包含（开箱即用） | 零依赖采集 macOS / Linux / Windows 的 CPU、内存、磁盘、运行时间与网络延迟；支持 `config.json` 选配 Proxmox VE 与局域网服务。 |
| **音乐舞台 / 语音舞台 / 喝水提醒 UI** | ✅ 已包含（开箱即用） | 纯黑 Canvas 舞台界面、18 根频谱柱、滚动歌词、小猫张嘴字幕动画与网页端 60 分钟久坐提醒均已内置，支持 URL 参数一键预览。 |
| **免手触语音唤醒与 AI 对话引擎** | ❌ 未包含（预留接口） | 演示视频中的「喊一声小橘子免手触聊天」依赖电脑后台常驻进程（`sherpa-onnx` 唤醒词模型 + `SenseVoice` 本地 ASR + 个人大模型 API + Function Calling + TTS）。因涉及数百 MB 模型权重、系统麦克风权限与个人私有工具绑定，不打包进零依赖版。你可用任意语言编写语音脚本并推送至 `POST /api/voice_state` 即可点亮同款语音舞台。 |
| **跨 Mac/Windows 一麦多用与在座融合** | ❌ 未包含（预留接口） | 演示环境使用了 `scrcpy + ffmpeg + BlackHole + VB-CABLE` 将旧手机麦克风同时分流给多台电脑，并融合双机键鼠空闲状态控制屏幕全黑休眠。因强绑定个人硬件拓扑，不纳入开源；如需联动可自行定时向 `POST /api/presence` 上报空闲秒数。 |
| **私有 NAS 媒体库 & 个人知识库联动** | ❌ 未包含（预留接口） | Navidrome 无损曲库直连、Jellyfin 数据库检索、Home Assistant 与 Obsidian 个人笔记同步涉及私密内网路径与鉴权信息，已彻底剥离。你可通过 `POST /api/music_state` 与 `/api/music_cover` 接入自己的音乐播放器（如 Navidrome / Apple Music / Spotify）。 |

## 3 分钟极速上手

### 方式一：Python 直接运行（推荐，零依赖）

```bash
git clone git@github.com:fang-unknown/xiaoju-desk.git
cd xiaoju-desk
cp config.example.json config.json   # 可选：把 weather_city 改成你的城市拼音
python3 app.py
```

启动后终端会打印本机局域网地址（`Phone URL`）。

### 方式二：Docker Compose 一键运行

```bash
cp config.example.json config.json
docker compose up -d
```

### 旧手机全屏设置（Android / iOS 通用）

1. 让旧手机和电脑连在同一个 Wi-Fi 下。
2. 用旧手机浏览器（推荐 Chrome / Edge / Via）打开终端里显示的 `Phone URL`。
3. 在浏览器菜单中选择 **「添加到主屏幕」**，再从桌面新生成的图标打开，即可进入无地址栏全屏模式（支持自动横屏）。
4. 建议在手机系统设置中开启 **充电时保持屏幕常亮**（开发者选项 → 不锁定屏幕），搭配支架和充电线放桌角即可。

## 一键体验所有特效（URL 预览参数）

在手机或电脑浏览器地址栏末尾直接拼接参数，即可立刻预览全部舞台与天气效果：

- `?view=camp`：直接进入像素小猫营地 + 监控主屏
- `?weather=rain`：预览下雨撑红伞特效
- `?weather=snow`：预览下雪 + 篝火取暖特效
- `?phase=night` / `?phase=dusk`：预览夜晚星空 / 黄昏场景
- `?demo=music`：预览纯黑 OLED 音乐舞台（滚动歌词 + 18 根频谱柱）
- `?demo=hydrate`：预览久坐 1 小时小猫端水杯提醒
- `?demo=voice`：预览小橘子语音对话舞台

## 进阶接入协议（HTTP API）

你可以用任何语言（Python / Node / 快捷指令 / Home Assistant）向 `app.py` 推送状态，将你自己的音乐播放器、语音助手或键鼠监测脚本无缝接入旧手机屏幕：

| 接口 | 方法 | 请求体 / 用途说明 |
| :--- | :--- | :--- |
| `/api/status` | `GET` | 获取当前主机、网络、服务与天气聚合 JSON |
| `/api/voice_state` | `POST` | 驱动纯黑语音对话舞台：`{"phase":"listening\|thinking\|speaking\|idle","text":"字幕文本","utterance_id":1}` |
| `/api/music_state` | `POST` | 驱动纯黑音乐舞台：`{"state":"playing\|paused\|stopped","title":"歌名","artist":"歌手","album":"专辑","duration":240,"elapsed":30,"lyrics":[[12,"第一句歌词"]],"has_cover":true,"cover_id":1}` |
| `/api/music_cover` | `POST` | 上传当前歌曲专辑封面（`image/jpeg` 原始二进制） |
| `/api/music_cmd/next` | `GET` | 轮询手机端触控点击产生的切歌/暂停指令（`prev` / `next` / `pause` / `resume` / `stop`） |
| `/api/presence` | `POST` | 上报电脑在座与休眠状态：`{"idle_sec":0,"present":true,"deep_sleep":false,"seated_min":45,"talking":false}` |

## License

MIT License
