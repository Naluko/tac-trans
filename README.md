# TacTrans — 游戏实时战术翻译控制台

[![CI](https://github.com/Naluko/tac-trans/actions/workflows/ci.yml/badge.svg)](https://github.com/Naluko/tac-trans/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011%20x64-0078D6)](https://github.com/Naluko/tac-trans)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

> 专为 **FPS / 战术射击网游（WARDOGS、CS2、Valorant、Apex、逃离塔科夫等）** 打造的 Windows 实时双语（**中文 ↔ 英语 / 俄语**）交流桌面工具。
> 全程基于 Windows 原生合法桌面 API，**不注入游戏进程、不读取游戏内存、不 Hook 渲染管线**，不抢占游戏显卡显存与帧率。

---

## 界面预览

### 四宫格控制台（主界面）
![TacTrans 四宫格控制台主界面](docs/images/preview-main.png)

### 单页无边框置顶悬浮窗（可调透明度 / 快捷键切页）
![TacTrans 单页无边框置顶悬浮窗](docs/images/preview-overlay.png)

---

## 核心特性

### 四大实战模块
- **P1 画面 / 聊天框 OCR 实时翻译**
  - **跨屏 DPI 感知框选器**：完美支持多屏、4K 高分屏、竖屏负坐标精确框选。
  - **本地 CPU 前置 OCR 零费用去重**：默认内置轻量 **RapidOCR (`eslav_PP-OCRv5`, 0% GPU)**，同时识别 **英语 + 俄语西里尔字母**，在调用大模型**之前**先完成文字提取与模糊去重——聊天框无新消息时 **0 API 调用、0 费用**，出现新消息仅上传纯文本极速翻译；聊天结果以游戏聊天框流式展示，也支持一键切换「云端视觉 VLM 识图」应对复杂艺术字菜单。
  - **双触发方式**：支持自动持续监控、单次快捷键翻译已保存聊天框、以及随时框选屏幕任意区域即时翻译。
- **P2 队友英/俄语音 → 实时中文字幕**
  - 通过 **Windows WASAPI Loopback** 旁路捕获耳机或 **SteelSeries Sonar - Chat** 专用语音通道，内置 **WASAPI 活跃进程通道探测器**，一键识别游戏与语音软件正在哪个设备上发声。
  - 专为「枪声 / 脚步 / 远场 3D 语音同轨混音」打造 **旁路增强管线**：**7.1 智能降混（自动剔除 LFE 低音炮）→ Pre-AGC 远场拉升 → DeepFilterNet3 旁路人声降噪 → Post-AGC → Silero AI 人声检测**；所有处理仅作用于内部识别副本，**100% 不影响你耳机里的游戏原声与脚步定位**。
- **P3 我说中文 → 英/俄语语音发给队友（虚拟麦克风）**
  - 按快捷键直接说中文，自动转译为简短地道的 FPS 语音报点英语或俄语，通过 **DeepSeek 官方国内直连 TTS**（100% 稳定同一人声）或免费 **Edge-TTS**（16 种英文 / 2 种俄语音色，支持语速与音高微调）合成语音，经 **FFT 无混叠重采样** 输出到 **VB-Cable 虚拟麦克风**（支持同步在耳机小声回放确认）。
  - 支持 **双频道语音绑定**（如 WARDOGS 的小队麦 `K` / 公麦 `L`），可配两套独立快捷键并在播报时可选自动按住对应游戏开麦键。
- **P4 快捷文字中译英/俄 & 战术短语墙**
  - 输入中文按 `Enter` 自动翻译并写入剪贴板（游戏内 `Ctrl+V` 安全发送），`Ctrl+Enter` 翻译并直接语音播报（界面直观标注当前播报目标频道）；支持全局热键剪贴板双向互译。
  - 内置 **WARDOGS（26 条英/俄双语独立短语，无歧义拆分）** 与通用 FPS 快捷短语墙，点击复制、点小喇叭直接虚拟麦发声。

### 桌面体验与安全设计
- **原生无边框 WebView2 桌面客户端**：支持四宫格控制台与 **单页置顶无边框悬浮窗** 一键切换；支持八向自由拖拽缩放与透明度调节（55%–100%），并可用游戏内全局快捷键（默认 ``Alt + ` ``）循环切换 `P1 → P2 → P3 → P4`。
- **国内直连低延迟 API 预设**：内置 **DeepSeek（单 Key 通吃全部 4 项功能，晚间/周末 5 折）**、**阿里云百炼 (DashScope)**、**硅基流动 (SiliconFlow)**、**火山方舟 (豆包)** 与自定义 OpenAI 兼容接口，并支持按模块自由混搭。
- **本地加密与实时日志**：所有 API Key 使用 **Windows DPAPI (`CryptProtectData`)** 绑定当前 Windows 用户加密保存在本地 `data/config.json`；内置实时运行日志弹窗，方便随时排查延迟与报错。

---

## 环境要求

- **操作系统**：Windows 10 / Windows 11（64 位，系统自带 Microsoft Edge WebView2）
- **Python 包管理器**：[`uv`](https://docs.astral.sh/uv/getting-started/installation/)（会自动管理 Python 3.11+ 与虚拟环境）
- **Node.js**：Node.js 18+（推荐安装 `pnpm`，若未安装会自动回退使用 `npm`）
- **可选（用于 P3 让队友听见你的语音）**：免费虚拟声卡 [VB-Cable](https://vb-audio.com/Cable/)

---

## 快速部署

### 1. 克隆项目

```powershell
git clone https://github.com/Naluko/tac-trans.git
cd tac-trans
```

### 2. 一键自动构建并启动

**直接双击项目根目录的 `start.bat`**（自动兼容系统自带 PowerShell 与 PowerShell 7），或在终端运行：

```powershell
.\start.ps1
```

首次运行 `start.ps1` 会自动完成：
1. 安装前端依赖并构建控制台静态产物（`frontend/dist`）；
2. 通过 `uv` 自动创建后端虚拟环境并安装 Python 依赖（包含 `pysilero-vad` 人声检测与 Windows 64 位预编译的 `deepfilternet-slim` 降噪模型，无需手工下载权重）；
3. 拉起原生无边框桌面客户端（默认 `920×720`）。

> 首次触发本地 OCR 时，RapidOCR 会自动下载约 7.5 MB 的 `eslav_PP-OCRv5` 英俄双语识别模型到本地虚拟环境，仅需等待几秒，之后完全离线极速运行。配置结构可参考根目录的 [`config.example.json`](./config.example.json)。

### 常用启动 / 调试命令

```powershell
# 日常启动（可自定义窗口初始尺寸）
.\start.ps1
.\start.ps1 -Width 960 -Height 740

# 一键重启（自动关闭旧进程与旧窗口并重新启动，也可直接双击 restart.bat）
.\restart.ps1

# 修改前端代码后一键重新编译并重启
.\restart.ps1 -Build

# 开发者热更新模式（前端 Vite :5173 + 后端 Uvicorn --reload :18765）
.\start.ps1 -Dev
```

---

## 使用与配置指南

### 第一步：配置云端大模型 API
点击右上角 **「设置」→「国内大模型 API」**：
- **推荐一站式：DeepSeek**
  - 只需填写一个 DeepSeek API Key，即可全功能跑通：
    - `deepseek-flash`：负责 P1 画面翻译与 P4 快捷文本（支持上下文缓存，工作日 18:00–09:00 及全天周末/节假日 5 折）
    - `/v1/tools/asr`：自动识别英语、俄语与中文语音（P2 / P3）
    - `/v1/tools/tts`：国内直连稳定语音合成（P3，`Tide` 男声 / `Stella` 女声）
- **其他国内直连预设**：阿里云百炼（`qwen-vl-flash` / `qwen-turbo` / `qwen-omni-turbo`）、硅基流动（`SenseVoiceSmall` + Qwen）、火山方舟（豆包），也支持在「高级混搭」中给 P1 / P2-P3 / P4 分别指定不同厂商。
- 填写后点击 **「测试连通」** 验证延迟，点击 **「保存配置」**（API Key 自动以 Windows DPAPI 加密写入本地 `data/config.json`）。

### 第二步：配置音频与虚拟麦克风（用于 P2 / P3）
1. **听懂队友语音（P2 防枪声与通道探测）**
   - 如果你使用 **SteelSeries Sonar** 等分轨软件，推荐在游戏或 Discord 语音设置中将「语音输出」设为 `SteelSeries Sonar - Chat`，并在 TacTrans 的 P2 面板选择 `★ [默认通信] SteelSeries Sonar - Chat [Loopback]`；也可直接点击 P2 面板的 **「探测」** 按钮扫描当前正在发声的游戏进程并一键绑定通道。
   - 若游戏语音与枪声/脚步混在同一 7.1 声道中，保持开启 P2 顶栏的 **「旁路降噪」** 与 **「AI检测」**（以及「设置 → 音频」中的 **「弱音自动增益 AGC」**）即可；全部处理仅作用于内部识别副本，**100% 不影响你耳机里的脚步声**。
   - 推荐将 **AI 人声阈值** 滑块放在 `15%–30%`，通过进度条左侧的实时诊断标签（`无信号` / `已滤杂音` / `收音中` / `翻译中...`）查看识别链路状态。
2. **让队友听见你的外语报点（P3 虚拟麦克风）**
   - 下载并解压免费虚拟声卡 **[VB-Cable](https://vb-audio.com/Cable/)**，右键 **以管理员身份运行** `VBCABLE_Setup_x64.exe` 安装。
   - 安装后确认 Windows 声音默认输出设备仍为你的耳机（不要停留在 `CABLE Input`）。
   - **避免电流声关键一步**：按 `Win+R` 运行 `mmsys.cpl`，在「播放 → `CABLE Input`」与「录制 → `CABLE Output`」的「高级」标签页，将两边采样率统一设为 **`2 声道, 16 位, 48000 Hz`**。
   - 在 TacTrans「设置 → 音频与虚拟麦克风」中：
     - **我的真实麦克风**：选择你的真实麦克风（仅展示去重后的 Windows WASAPI 设备）；
     - **虚拟麦克风输出**：选择 `CABLE Input (VB-Audio Virtual Cable)`；
     - **TTS 语音引擎**：推荐 `DeepSeek 官方 TTS`（国内直连不掉线、双频道声音完全一致），或切为免费 `Edge-TTS` 自定义音色、语速与音高。
   - 在游戏 / Discord 设置中，将「麦克风输入」设为 **`CABLE Output (VB-Audio Virtual Cable)`**。

### 第三步：语言切换、悬浮窗与快捷键
- **英 / 俄双语切换**：
  - 顶部 **`EN 英 / RU 俄`** 仅切换你**对外说话与打字输出**的目标语言（同时切换 P4 快捷短语为英文或俄文）；
  - **看画面（P1）与听队友（P2）始终同时自动识别英语与俄语**，无需手动切换。
- **单页无边框置顶悬浮窗**：
  - 点击顶部 **`悬浮窗`** 按钮进入紧凑单页置顶模式，每次仅展示 P1 / P2 / P3 / P4 中的一个页面；
  - 按住悬浮窗左上角 **`⋮⋮`** 或顶栏空白处可任意拖动，支持透明度滑块调节与 ``Alt + ` `` 全局热键循环切页（也可在设置中改为 `F11` 等单键）。
- **快捷键录制与游戏内开麦键**：
  - 打开 **「设置 → 游戏词库与热键」**，点击任意快捷键框直接按键盘单键或组合键即可录入（录制期间自动暂停旧热键防误触）。

#### 默认全局快捷键

| 功能 | 默认快捷键 | 说明 |
| :--- | :---: | :--- |
| 单次翻译游戏聊天框 (P1) | `Alt + W` | 扫描已保存的聊天框选区一次（推荐改为 `F8` 或 `Alt+1`） |
| 单次框选任意区域翻译 (P1) | `Alt + Q` | 跨屏临时框选任意菜单/任务/装备词条立即翻译 |
| 小队麦开麦说中文 (P3) | `Alt + V` | 按一次开始录中文，再按一次转外语语音发送 |
| 公麦开麦说中文 (P3) | *(可选录制)* | 独立热键直发公麦频道（如 `Alt+2` / `Alt+3`） |
| 剪贴板中英/俄互译 (P4) | `Alt + T` | 读取剪贴板自动翻译并写回剪贴板 |
| 悬浮窗循环切换页面 | ``Alt + ` `` | 游戏内一键循环切换 `P1 → P2 → P3 → P4` |

---

## 安全与反作弊说明

- 本工具为纯外部桌面程序：截屏使用 `mss` / Windows GDI，音频使用标准 Windows WASAPI / DirectSound，剪贴板使用标准系统接口，**不注入 DLL、不读取游戏内存、不 Hook DirectX/Vulkan**。
- **关于「播报时自动按住游戏开麦键（K/L）」功能**：该开关默认**关闭**，开启后会使用 Win32 `SendInput` 硬件扫描码模拟按下/松开语音键。虽然仅用于语音开麦而非瞄准操作，但部分内核反作弊游戏可能屏蔽非管理员进程的模拟按键或对模拟输入有严格策略；若希望 100% 零模拟输入，建议在游戏内对 `CABLE Output` 虚拟麦开启「自由麦 / 语音激活」（由于虚拟麦平时完全静音，不会泄露任何背景噪声与中文）。

---

## 项目结构

```text
tac-trans/
├── backend/                     # Python 3.11+ 本地核心引擎 (uv 管理)
│   ├── pyproject.toml           # 依赖声明
│   ├── uv.lock                  # 锁定依赖版本
│   ├── tests/                   # Pytest 核心单元测试
│   └── app/
│       ├── desktop.py           # pywebview (WebView2) 原生无边框桌面入口
│       ├── main.py              # FastAPI REST API、WebSocket 与前端静态托管
│       ├── config.py            # 配置模型、国内厂商预设、FPS/WARDOGS 词库与双语短语
│       ├── security.py          # Windows DPAPI 本地 API Key 加密/解密
│       ├── logger.py            # 实时环形日志中心
│       ├── ws_hub.py            # 线程安全 WebSocket 广播与历史回放
│       ├── providers/
│       │   ├── http_client.py   # 共享异步 HTTP 连接池
│       │   ├── llm.py           # 文本翻译与视觉 VLM 统一 OpenAI 兼容客户端
│       │   ├── stt.py           # DeepSeek /tools/asr、Whisper/SenseVoice 与 Qwen-Omni
│       │   └── tts.py           # DeepSeek /tools/tts 与 Edge-TTS 多语言合成
│       └── services/
│           ├── local_ocr.py     # RapidOCR PP-OCRv5 ESLAV 本地 CPU 英俄双语 OCR
│           ├── screen_ocr.py    # 区域截屏、抗背景干扰帧差与请求前模糊去重
│           ├── screen_selector.py # 跨屏 Per-Monitor DPI 感知框选器
│           ├── audio_in.py      # 7.1 降混、Pre/Post AGC、VAD 断句与队友语音捕获
│           ├── audio_probe.py   # WASAPI 活跃播放端点与进程音频路由探测
│           ├── denoiser.py      # DeepFilterNet3 旁路实时人声降噪
│           ├── vad.py           # Silero AI 语音活动检测封装
│           ├── voice_out.py     # 麦克风多接口自动回退 + FFT 重采样虚拟麦双路播放
│           ├── key_sender.py    # 硬件扫描码自动按住游戏开麦键
│           ├── text_trans.py    # 快捷文字翻译与剪贴板互译
│           ├── hotkeys.py       # 全局热键监听与安全调度
│           └── window_ctrl.py   # 悬浮窗置顶、八向拖拽缩放与窗口控制
├── frontend/                    # React 19 + TypeScript + Vite + Tailwind CSS v4
│   └── src/
│       ├── App.tsx              # 四宫格控制台 + 无边框单页悬浮窗主框架
│       └── components/          # P1–P4 面板、SettingsModal、LogsModal、HotkeyRecorder
├── .github/workflows/ci.yml     # Windows CI 自动测试与构建流水线
├── docs/images/                 # README 实机界面预览截图
├── config.example.json          # 默认配置结构参考模板（无密钥）
├── start.bat / start.ps1        # 一键自动构建并启动桌面客户端（支持直接双击）
├── restart.bat / restart.ps1    # 一键重启脚本（支持直接双击）
└── LICENSE                      # MIT 开源协议
```

---

## 常见问题排查

1. **点击开麦键没有触发游戏内 `K` / `L`？**
   - 若游戏以管理员权限运行，Windows 安全机制（UIPI）会阻止普通权限程序发送按键；请右键以**管理员身份**打开终端再运行 `.\restart.ps1`，或改为在游戏内对 `CABLE Output` 开启自由麦。
2. **使用 Edge-TTS 偶尔提示超时或切换声音？**
   - 微软 `speech.platform.bing.com` 在国内网络下偶发 TLS 重置，推荐在「设置 → 音频与虚拟麦克风」直接使用 **DeepSeek 官方 TTS**，国内直连稳定且保证小队麦与公麦始终为同一人声。
3. **如何查看运行报错与延迟详情？**
   - 点击顶部与「设置」并列的 **「日志」** 按钮，可按级别/模块筛选或一键复制日志排查。
4. **本地配置文件保存在哪里？**
   - 保存在项目根目录 `data/config.json`（已被 `.gitignore` 忽略，API Key 经 Windows DPAPI 加密，不会随 Git 提交泄露）。

---

## License

[MIT](./LICENSE)
