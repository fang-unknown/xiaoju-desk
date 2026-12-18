# XiaoJu Desk（小橘子桌面小终端）

把抽屉里吃灰的旧 OLED 手机，3 分钟改成一台纯黑 `#000000` 桌面小终端，并支持可选升级为喊「小橘子」免手触对话的本地 AI 语音伴侣。

- **桌面端核心（`app.py`）**：零第三方 Python 依赖（Python 3.9+ 标准库即可跑），不用写 App，旧手机浏览器打开即用，支持 PWA 全屏与 OLED 防烧屏像素微漂移。
- **免手触语音模块（`voice/`）**：本地唤醒词（`sherpa-onnx`）+ 本地秒转文字（`SenseVoice-Small int8`）+ 免费语音播报（`edge-tts`），只需填入一个你自己的大模型 API Key（DeepSeek / 豆包 / 通义千问 / OpenAI 兼容接口）即可开口聊，支持**电脑麦克风**与 **Android 旧手机麦克风（`scrcpy`）**双模式。

## 系统框架与能力边界

![XiaoJu Desk 架构总览](./assets/architecture.svg)

项目采用**「展示层 + 零依赖核心服务 + 语音与扩展层」**的解耦设计：

- **01 · 显示终端层（旧手机）**：不安装任何原生 App，通过局域网浏览器「添加到主屏幕」以纯黑 `#000000` PWA 全屏运行，所有动效由 HTML5 Canvas 实时渲染。
- **02 · 开源核心服务（`app.py`，本仓库主体）**：单文件纯 Python 标准库服务，负责 Canvas 前端、跨平台本机监控、实时天气与服务探针，并对外提供标准 HTTP API。
- **03A · 免手触语音模块（`voice/`，本仓库内置）**：运行在电脑后台，监听「小橘子」唤醒词，本地转写并调用你自己的大模型 API，语音播报的同时将动画与字幕同步到旧手机。
- **03B · 私有环境扩展（未打包进本仓库）**：强绑定个人多机硬件拓扑和私有内网服务的能力，已彻底剥离，但保留标准 HTTP 接口供按需自接。

## 开源包含 vs. 未包含内容说明

| 模块 | 本仓库状态 | 说明与接入方式 |
| :--- | :--- | :--- |
| **纯黑 OLED 发光猫眼待机** | ✅ 已包含 | 支持大范围微漂移防烧屏、双击按需前置摄像头追脸（25 秒自动关闭降温）。 |
| **一镜到底像素小猫 & 实时天气营地** | ✅ 已包含 | 点击或定时触发小猫拉出主屏；自动同步昼夜与当地天气（雨撑红伞 / 雪生篝火 / 摸猫飘爱心）。 |
| **本机实时监控 & 自定义服务探针** | ✅ 已包含 | 零依赖采集 macOS / Linux / Windows 的 CPU、内存、磁盘、运行时间与网络延迟；支持 `config.json` 选配 Proxmox VE 与局域网服务。 |
| **免手触语音唤醒与 AI 对话（`voice/`）** | ✅ 已包含 | 开源 `sherpa-onnx` 唤醒词 + `SenseVoice` 本地 ASR + `edge-tts` 播报 + 6 秒免唤醒追问 + 通用查状态/语音定时工具；支持电脑麦与 Android `scrcpy` 手机麦双模式，只需填一个自己的大模型 API Key。 |
| **网易云 / 桌面音乐同步桥接（`extensions/`）** | ✅ 已包含 | 纯黑音乐舞台（18 根频谱柱 + 滚动歌词 + 触控切歌）内置跨平台桥接脚本 `extensions/music_bridge.py`，免登录免 Cookie，电脑开网易云 / QQ 音乐 / Apple Music / Spotify 即自动同步到旧手机。 |
| **跨 Mac/Windows 一麦多用与在座融合** | ❌ 未包含（预留接口） | 演示环境使用了 `BlackHole + VB-CABLE` 将旧手机麦克风同时分流给 Mac/Windows 并融合双机键鼠空闲状态控制全黑休眠。因强绑定个人多机硬件拓扑，不纳入开源；可自行向 `POST /api/presence` 上报空闲秒数。 |
| **私有 NAS 媒体库 & 个人知识库联动** | ❌ 未包含（预留接口） | Navidrome 无损曲库直连、Jellyfin 数据库检索、Home Assistant 智能家居与 Obsidian 个人笔记同步涉及私密内网路径与鉴权信息，已彻底剥离；可通过 `POST /api/music_state`、`/api/music_cover` 或在 `voice/assistant.py` 中添加自定义工具自行接入。 |

## 第一部分：3 分钟跑通桌面小终端（零依赖）

### 方式一：Python 直接运行（推荐）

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
4. 建议在手机系统设置中开启 **充电时保持屏幕常亮**（开发者选项 → 不锁定屏幕），搭配支架放桌角即可。

## 第二部分：3 步开启免手触语音唤醒（喊「小橘子」）

如果你希望像演示视频一样直接开口喊「小橘子」对话（并在旧手机上同步显示纯黑语音舞台和字幕），只需额外跑以下三步：

### 1. 安装语音依赖并下载开源模型（一次性）

```bash
pip install -r voice/requirements.txt
python3 voice/download_models.py
```

> 国内网络如果下载 GitHub Release 较慢，可加镜像前缀：`GITHUB_MIRROR=<镜像前缀> python3 voice/download_models.py`

### 2. 填入你自己的大模型 API Key

编辑 `config.json` 中的 `voice` 字段（支持任何 OpenAI 兼容接口，如 DeepSeek / 豆包 / 通义千问 / OpenAI）：

```json
"voice": {
  "input_mode": "mic",
  "api_host": "api.deepseek.com",
  "api_path": "/v1/chat/completions",
  "api_key": "sk-你的密钥",
  "model": "deepseek-chat",
  "tts_voice": "zh-CN-XiaoxiaoNeural"
}
```

### 3. 启动语音伴侣（两种麦克风模式任选）

- **模式 A：默认使用电脑自带/外接麦克风（MacBook / 笔记本 / 带麦台式机，Android 和 iPhone 旧手机都通用）**
  ```bash
  python3 voice/assistant.py
  ```
- **模式 B：用旧 Android 手机当 24 小时桌面麦克风（适合 Mac mini 等无自带麦克风主机）**
  1. 给 Android 旧手机开启「USB 调试」并插上电脑数据线，安装 `scrcpy` 与 `ffmpeg`。
  2. 先在一个终端把手机麦克风拉成 16kHz PCM 流推给本机 UDP `18092`：
     ```bash
     scrcpy --no-video --audio-source=mic --audio-codec=raw --record-format=wav --record=- | ffmpeg -f wav -i pipe:0 -ar 16000 -ac 1 -f s16le udp://127.0.0.1:18092
     ```
  3. 另一个终端以 `udp` 模式启动语音助手：
     ```bash
     python3 voice/assistant.py --input udp
     ```

启动后直接对着麦克风喊 **「小橘子」**，听到清脆提示音即可开口提问；说完一次后自带 6 秒免唤醒连续追问窗口。想换唤醒词可直接编辑 `voice/keywords_xiaoju.txt`。

## 第三部分：1 分钟接入网易云音乐（同步封面、歌词与触控切歌）

无需登录网易云账号、无需抓 Cookie，电脑上照常打开官方网易云音乐客户端（同时兼容 QQ 音乐、Apple Music、Spotify 及 YesPlayMusic），跑起内置桥接脚本即可把旧手机变成纯黑 OLED 音乐舞台：

### 1. 按系统安装一次媒体读取组件

- **macOS**：`brew install media-control`
- **Windows**：`pip install winrt-Windows.Media.Control`
- **Linux**：`sudo apt install playerctl`

### 2. 启动桥接脚本

```bash
python3 extensions/music_bridge.py
```

- 打开电脑上的网易云音乐放歌，旧手机自动切入纯黑音乐舞台，同步歌名、歌手、专辑封面、实时进度与 18 根律动频谱。
- 切歌时自动按歌曲 ID 直拉网易云时间轴歌词，并支持 `lrclib.net` 自动回退（均无需登录、不碰 Cookie；如不需要歌词可加 `--no-lyrics`）。
- 直接点击旧手机屏幕上的暂停、上一首、下一首按钮，可反向控制电脑切歌。
- **macOS 网易云 3.x 兼容说明**：部分 macOS 网易云 3.1.x 客户端默认不向系统播控（MediaRemote）推送信息，脚本在 `media-control` 读取不到时会自动切换为本地状态直读兜底；若希望毫秒级歌词与进度对齐，可使用 Windows 网易云（原生 SMTC）、Apple Music / Spotify 或开源第三方网易云客户端 **YesPlayMusic**（脚本会自动检测其本地 `27232` 端口直连）。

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

| 接口 | 方法 | 请求体 / 用途说明 |
| :--- | :--- | :--- |
| `/api/status` | `GET` | 获取当前主机、网络、服务与天气聚合 JSON |
| `/api/voice_state` | `POST` | 驱动纯黑语音对话舞台：`{"phase":"listening\|thinking\|speaking\|idle","text":"字幕文本","utterance_id":1}` |
| `/api/music_state` | `POST` | 驱动纯黑音乐舞台：`{"state":"playing\|paused\|stopped","title":"歌名","artist":"歌手","album":"专辑","duration":240,"elapsed":30,"lyrics":[[12,"第一句歌词"]],"has_cover":true,"cover_id":1}` |
| `/api/music_cover` | `POST` | 上传当前歌曲专辑封面（`image/jpeg` 原始二进制） |
| `/api/music_cmd/next` | `GET` | 轮询手机端触控点击产生的切歌/暂停指令（`prev` / `next` / `pause` / `resume` / `stop`） |
| `/api/presence` | `POST` | 上报电脑在座与休眠状态：`{"idle_sec":0,"present":true,"deep_sleep":false,"seated_min":45,"talking":false}` |

## 进阶脑洞：旧手机硬件还能怎么榨干？

旧手机不只是桌角的一块 OLED 副屏，它本身自带摄像头、麦克风、光线传感器、陀螺仪和震动马达。仓库已经预留了 `/api/presence` 等 HTTP 接口，下面这些方向都可以直接往里接：

- **前置摄像头 · 在座检测与真·久坐提醒**：在本地跑轻量人体/人脸检测并上报 `POST /api/presence`，人坐到桌前自动点亮屏幕、离开几分钟自动全黑防烧屏；久坐喝水计时也能跟着“人在/人走”自动暂停，不再人走一小时回来刚好弹提醒。
- **前置摄像头 · 给小橘子装上「眼睛」（视觉问答）**：结合 `voice/` 免手触语音，喊一句「小橘子，看看我手里这个是什么」或举起一页纸、一块开发板，顺手抓一帧画面发给多模态大模型直接回答。
- **前置摄像头 · 坐姿/低头提醒与桌面延时**：低头驼背太久让小猫弹出来提醒一下；或者写代码、拼装手工时低帧率录一段极简桌面延时摄影。
- **光线传感器 + 陀螺仪 + 震动马达**：深夜关灯自动压低 OLED 亮度护眼；手机横屏看营地、竖过来自动切番茄钟；戴着降噪耳机写代码时，用轻微震动替代声音做喝水或构建完成提醒。

## License

本项目自本次协议变更起采用 **GNU Affero General Public License v3.0 (AGPLv3)** 开源协议，完整条款见 [LICENSE](./LICENSE)。

- **二次开发要求**：基于本项目修改并对外分发（包括以网络服务形式对外提供）的衍生作品，须同样以 AGPLv3 协议公开完整源代码。
- **历史版本说明**：协议变更前已按 MIT 协议发布的早期提交不溯及收回；自本次提交起的所有新代码与更新均适用 AGPLv3。
- **名称与形象声明**：`XiaoJu Desk`、`小橘子` 名称、图标及原创像素猫视觉形象仅用于本项目标识，未经许可请勿用于二次分发或商业宣传，二开项目请更换名称与图标。
