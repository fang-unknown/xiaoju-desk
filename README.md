# XiaoJu Desk（小橘子桌面小终端）

把抽屉里吃灰的旧 OLED 手机，3 分钟改成一台纯黑 `#000000` 桌面小终端。

**零第三方 Python 依赖**（只需 Python 3.9+ 标准库），不用写 App，旧手机浏览器打开即用，支持 PWA 全屏与 OLED 防烧屏像素微漂移。

## 核心特性

- **纯黑 OLED 发光猫眼待机**：自带大范围缓慢漂移防烧屏，支持双击开启按需前置摄像头追脸（25 秒自动关闭降温）。
- **一镜到底像素小猫拉屏**：轻点屏幕（或每 10 分钟自动触发），发光猫眼原地显形为像素小猫，迈步跑到右侧把整个主屏拉出来。
- **实时昼夜 + 天气像素营地**：自动同步当地天气与昼夜——晴天晒太阳/看流星、下雨自动撑小红伞、黄昏或下雪自动生起篝火，随手摸小猫还会飘爱心。
- **开箱即用本机监控（可选接入 Homelab）**：默认自动采集当前运行电脑（macOS / Linux / Windows）的 CPU、内存、磁盘、运行时间与网络延迟；在 `config.json` 填入 Proxmox VE 或自定义服务后自动切换集群监控。
- **音乐舞台与久坐喝水提醒**：内置 18 根律动频谱柱 + 顶部滚动歌词 + 极简触控切歌界面，以及连续 1 小时像素小猫端水杯喝水提醒。
- **标准 HTTP API 扩展**：预留 `/api/music_state`、`/api/voice_state`、`/api/presence` 接口，方便接入 Navidrome、本地音乐同步或 AI 语音助手。

## 3 分钟极速上手

### 方式一：Python 直接运行（推荐，零依赖）

```bash
git clone https://github.com/fang-unknown/xiaoju-desk.git
cd xiaoju-desk
cp config.example.json config.json   # 可选：把 weather_city 改成你的城市拼音
python3 app.py
```

启动后终端会打印本机局域网地址（例如 `<电脑局域网IP>:8088`）。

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

在手机或电脑浏览器地址栏末尾直接拼接参数，即可立刻体验所有状态：

- `?view=camp`：直接进入像素小猫营地 + 监控主屏
- `?weather=rain`：预览下雨撑红伞特效
- `?weather=snow`：预览下雪 + 篝火取暖特效
- `?phase=night` / `?phase=dusk`：预览夜晚星空 / 黄昏场景
- `?demo=music`：预览纯黑 OLED 音乐舞台（滚动歌词 + 18 根频谱柱）
- `?demo=hydrate`：预览久坐 1 小时小猫端水杯提醒
- `?demo=voice`：预览小橘子语音对话舞台

## 进阶接入（HTTP API）

你可以用任何语言（Python / Node / 快捷指令 / Home Assistant）向服务推送状态，让小终端联动你的音乐播放器或 AI 语音助手：

| 接口 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/api/status` | `GET` | 获取当前主机、网络、服务与天气汇总 |
| `/api/music_state` | `POST` | 推送播放状态 `{state, title, artist, album, duration, elapsed, lyrics}` |
| `/api/music_cover` | `POST` | 推送当前歌曲专辑封面（JPEG 二进制） |
| `/api/voice_state` | `POST` | 推送语音状态 `{phase: "listening"\|"thinking"\|"speaking"\|"idle", text, utterance_id}` |
| `/api/presence` | `POST` | 推送电脑键鼠空闲与在座状态 `{idle_sec, present, deep_sleep, seated_min}` |

## License

MIT License
