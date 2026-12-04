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
  - **本地 CPU 前置 OCR 零费用去重**：默认内置轻量 **RapidOCR (`eslav_PP-OCRv5`, 0% GPU)**，同时识别 **英语 + 俄语西里尔字母**，在调用大模型**之前**先完成文字提取与去重——结合 **低帧差感知 + 保底周期扫描 + 屏幕快照 Diff + 3-gram 抗抖动 + 两帧复核 + 异步后台翻译**，聊天框无新消息时 **0 API 调用、0 费用**，有效防止漏翻与重复复读。
  - **多行折行合并 & 纯净排版**：自动识别 `[队伍]` / `[全部]` / `[小队]` / `[本地]` 等频道标签与发言人前缀，将一句话占多行的游戏聊天气泡自动合成为完整一条再翻译；结果以统一清晰白色人名流式展示，也支持一键切换「云端视觉 VLM 识图」应对复杂艺术字菜单。
  - **双触发方式**：支持自动持续监控、单次快捷键翻译已保存聊天框、以及随时框选屏幕任意区域即时翻译。
- **P2 队友英/俄语音 → 实时中文字幕**
  - 通过 **Windows WASAPI Loopback** 旁路捕获耳机或 **SteelSeries Sonar - Chat** 专用语音通道，内置 **WASAPI 活跃进程通道探测器**，一键识别游戏与语音软件正在哪个设备上发声。
  - 专为「枪声 / 脚步 / 远场 3D 语音同轨混音」打造 **旁路增强管线**：**7.1 智能降混（自动剔除 LFE 低音炮）→ Pre-AGC 远场拉升 → DeepFilterNet3 旁路人声降噪 → Post-AGC → Silero AI 人声检测**；所有处理仅作用于内部识别副本，**100% 不影响你耳机里的游戏原声与脚步定位**。
- **P3 我说中文 → 英/俄语语音发给队友（虚拟麦克风）**
  - **按住说话、松开发送（Hold-to-Talk）**：按住全局快捷键（或鼠标长按面板按键）直接说中文，松开瞬间自动转译为简短地道的 FPS 语音报点英语或俄语，支持 **DeepSeek 官方国内直连 TTS**（稳定同一人声）、**火山豆包语音 TTS 3.0 / 2.0**（流式合成、拟真多语种与声音复刻音色，支持语言/相似度/语速/音量/声调细调）、**Fish Audio TTS**（`s3-pro-free` 等多模型、英/俄独立音色与自定义 `reference_id`、情绪标签与韵律细调）或免费 **Edge-TTS**（16 种英文 / 2 种俄语音色）合成语音，经 **FFT 无混叠重采样** 输出到 **VB-Cable 虚拟麦克风**（支持同步在耳机小声回放确认）。
  - 支持 **双频道语音绑定**（如 WARDOGS 的小队麦 `K` / 公麦 `L`），支持连续按住说自动顺序排队不丢单，并在开麦前预检虚拟麦可用性——设备被禁用或断开时直接中断提示，不会误触游戏开麦键或回退外放。
- **P4 快捷文字中译英/俄 & 战术短语墙**
  - 输入中文按 `Enter` 自动翻译并写入剪贴板（游戏内 `Ctrl+V` 安全发送），`Ctrl+Enter` 翻译并直接语音播报（界面直观标注当前播报目标频道）；支持全局热键剪贴板双向互译。
  - 内置 **WARDOGS（26 条英/俄双语独立短语，无歧义拆分）** 与通用 FPS 快捷短语墙，点击复制、点小喇叭直接虚拟麦发声。

### 桌面体验与安全设计
- **原生无边框 WebView2 桌面客户端**：自带专属桌面窗口与任务栏图标，支持四宫格控制台与 **单页置顶无边框悬浮窗** 一键切换；支持八向自由拖拽缩放与透明度调节（55%–100%），并可用游戏内全局快捷键（默认 ``Alt + ` ``）循环切换 `P1 → P2 → P3 → P4`。
- **多厂商独立密钥池 & 4 套实战混搭方案**：内置 **DeepSeek**、**硅基流动 (SiliconFlow)**、**阿里云百炼 (DashScope)**、**火山方舟 (豆包 Ark)**、**火山豆包语音 (OpenSpeech，支持新版 `X-Api-Key`，专供流式 ASR 2.0 一句话识别 + 说话人分离 & 流式 TTS 3.0/2.0)**、**智谱 BigModel (GLM)**、**MiniMax**、**Google Gemini**、自定义 OpenAI 兼容接口（9 组主密钥池）以及独立的 **Fish Audio TTS** 密钥，互不覆盖；提供「性价比最高 / 花费最少 / 省心一站式 / 性能最好」4 套混搭推荐与未配齐 Key 弹窗拦截引导。
- **本地加密、一键环境检查与滚动日志**：所有 API Key 使用 **Windows DPAPI (`CryptProtectData`)** 绑定当前 Windows 用户加密保存在本地 `data/config.json`；内置 **「设置 → 环境检查」** 只读免计费体检页（自动检测本地 OCR/VAD/降噪模型、显示器、WASAPI/虚拟麦、必需 API Key 与国内接口代理/Fake-IP 异常并支持一键复制脱敏诊断报告），以及实时日志弹窗与本地滚动日志文件 `data/logs/tactrans.log`。

---

## 环境要求

- **操作系统**：Windows 10 / Windows 11（64 位，系统自带 Microsoft Edge WebView2）
- **Python 包管理器**：[`uv`](https://docs.astral.sh/uv/getting-started/installation/)（自动管理 Python 3.11+ 与虚拟环境）
- **Node.js**：Node.js 22+（推荐 `pnpm 9`，未安装时 `start.ps1` 会自动回退使用 `npm`）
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

# 开发者热更新模式（前端 Vite :5173 + 后端 Uvicorn --reload :18765，仅限本机调试）
.\start.ps1 -Dev
```

---

## 使用与配置指南

### 第一步：配置大模型与语音服务（「设置 → 模型设置」）
点击右上角 **「设置」→「模型设置」**，左侧竖向菜单包含 6 个独立子页：
- **一键厂商预设**：
  - 提供 **4 套实战混搭方案**：
    - **性价比最高（黄金混搭推荐）**：DeepSeek 文本/TTS + 硅基流动免费 `SenseVoiceSmall` 语音识别 + 本地 RapidOCR（`¥0.10–0.25/小时`）；
    - **花费最少（零成本白嫖档）**：智谱免费 `glm-4.7-flash` 文本 + 智谱免费 `glm-4.6v-flash` 视觉 + 硅基流动免费 `SenseVoiceSmall` 语音 + 本地 RapidOCR + 免费 Edge-TTS；
    - **省心一站式（单 Key 不折腾）**：仅需 1 个 DeepSeek Key 跑通全部四大功能（工作日 18:00–09:00 及周末/节假日 5 折）；
    - **性能最好（强抗噪 / 重口音顶配）**：DeepSeek 文本/TTS + 阿里云百炼 `qwen-omni-turbo` 全模态一步听译 + `qwen-vl-flash` 极速看图；
  - 以及各厂商**单厂商预设**。若当前方案所需厂商尚未填完 API Key，系统会**弹窗拦截并高亮提示待填写厂商**，一键跳去填写。
- **API Key 管理**：集中管理 **DeepSeek、硅基流动、阿里云百炼、火山方舟、火山豆包语音 (OpenSpeech，支持新版 `X-Api-Key`)、智谱 BigModel、MiniMax、Google Gemini、自定义接口** 共 9 组主密钥与 Base URL，各自独立 DPAPI 加密保存、互不影响，支持直达各平台控制台与单独点击 **「测试连通」**；**Fish Audio TTS** 在语音合成页独立配置与加密保存 API Key。
- **分模块独立设置**：可在 **文本模型设置**、**视觉模型设置**（支持发送测试图实测视觉能力）、**语音识别设置**（自动按厂商匹配识别协议，支持豆包流式 2.0 一句话识别与说话人分离，内置「测试识别模型」按钮）、**语音合成设置**（DeepSeek 官方 TTS / 火山豆包语音 TTS 3.0 & 2.0 / Fish Audio TTS / 免费 Edge-TTS，支持在线试听）中按模块自由混搭。
- **环境检查（「设置 → 环境检查」）**：零费用只读体检，支持一键检查本地 OCR / VAD / 降噪模型、显示器枚举、WASAPI 音频与虚拟麦预检、已启用模块所需 API Key 与 DPAPI 密钥库状态，以及当前已启用云端服务商的 TCP/TLS 连通性（自动识别 TUN 代理 Fake-IP 误分流国内接口）并支持复制脱敏诊断报告。

### 第二步：配置音频与虚拟麦克风（用于 P2 / P3）
1. **听懂队友语音（P2 防枪声与通道探测）**
   - 如果你使用 **SteelSeries Sonar** 等分轨软件，推荐在游戏或 Discord 语音设置中将「语音输出」设为 `SteelSeries Sonar - Chat`，并在 TacTrans 的 P2 面板选择 `★ [默认通信] SteelSeries Sonar - Chat [Loopback]`；也可直接点击 P2 面板的 **「探测」** 按钮扫描当前正在发声的游戏进程并一键绑定通道。
   - 若游戏语音与枪声/脚步混在同一 7.1 声道中，保持开启 P2 顶栏的 **「旁路降噪」** 与 **「AI检测」**（以及「设置 → 音频与虚拟麦克风」中的 **「弱音自动增益 AGC」**）即可；全部处理仅作用于内部识别副本，**100% 不影响你耳机里的脚步声**。
   - 推荐将 **AI 人声阈值** 滑块放在 `15%–30%`，通过进度条左侧的实时诊断标签（`无信号` / `已滤杂音` / `收音中` / `翻译中...`）查看识别链路状态。
2. **让队友听见你的外语报点（P3 虚拟麦克风）**
   - 下载并解压免费虚拟声卡 **[VB-Cable](https://vb-audio.com/Cable/)**，右键 **以管理员身份运行** `VBCABLE_Setup_x64.exe` 安装。
   - 安装后确认 Windows 声音默认输出设备仍为你的耳机（不要停留在 `CABLE Input`）。
   - **避免电流声关键一步**：按 `Win+R` 运行 `mmsys.cpl`，在「播放 → `CABLE Input`」与「录制 → `CABLE Output`」的「高级」标签页，将两边采样率统一设为 **`2 声道, 16 位, 48000 Hz`**。
   - 在 TacTrans「设置 → 音频与虚拟麦克风」中：
     - **我的真实麦克风**：选择你的真实麦克风（仅展示去重后的 Windows WASAPI 设备）；
     - **虚拟麦克风输出**：选择 `CABLE Input (VB-Audio Virtual Cable)`；
     - **TTS 语音合成引擎**：可在「设置 → 模型设置 → 语音合成设置」（或音频页右上角快捷跳转）中选用 `DeepSeek 官方 TTS`、`火山豆包语音 TTS 3.0 / 2.0`（流式合成，支持复刻音色与多参数调节）、`Fish Audio TTS`（支持 `s3-pro-free`、自定义音色与情绪标签）或免费 `Edge-TTS`。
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
| 小队麦开麦说中文 (P3) | `Alt + V` | 按住录中文，松开自动转外语语音发送 |
| 公麦开麦说中文 (P3) | *(可选录制)* | 独立按住说热键，松开直发公麦频道（如 `Alt+2` / `Alt+3`） |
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
│   ├── tests/                   # Pytest 单元测试（含 conftest 隔离与多轮回归测试）
│   └── app/
│       ├── assets/tactrans.ico  # Windows 桌面客户端与任务栏多尺寸图标
│       ├── desktop.py           # pywebview (WebView2) 原生无边框桌面入口与便携模式路径解析
│       ├── main.py              # FastAPI REST API、环境检查接口、WebSocket 与前端静态托管
│       ├── config.py            # 配置模型、多厂商预设与混搭方案、FPS/WARDOGS 词库
│       ├── security.py          # Windows DPAPI 本地 API Key 加密/解密、Origin 校验与日志脱敏
│       ├── logger.py            # 实时环形日志中心与本地滚动日志文件 (data/logs/tactrans.log)
│       ├── ws_hub.py            # 线程安全 WebSocket 广播、有界队列与历史回放
│       ├── providers/
│       │   ├── doubao_auth.py   # 火山豆包语音新版 X-Api-Key 与旧版凭证统一鉴权解析
│       │   ├── http_client.py   # 共享异步 HTTP 连接池（自动跟随事件循环生命周期）
│       │   ├── llm.py           # 文本翻译与视觉 VLM 统一 OpenAI 兼容客户端
│       │   ├── stt.py           # 豆包流式 2.0（一句话识别+说话人分离）、DeepSeek、SenseVoice 与 Qwen-Omni
│       │   └── tts.py           # DeepSeek TTS、火山豆包流式 TTS 3.0/2.0、Fish Audio TTS 与 Edge-TTS
│       └── services/
│           ├── env_check.py     # 只读免计费环境体检服务（模型/显示器/音频/密钥/网络连通性）
│           ├── local_ocr.py     # RapidOCR PP-OCRv5 ESLAV 本地 CPU 英俄双语 OCR 与折行合并
│           ├── screen_ocr.py    # 区域截屏、低帧差触发、快照 Diff 去重与异步翻译
│           ├── screen_selector.py # 跨屏 Per-Monitor DPI 感知框选器（兼容源码与冻结 EXE）
│           ├── audio_in.py      # 7.1 降混、Pre/Post AGC、VAD 断句与队友语音捕获
│           ├── audio_probe.py   # WASAPI 活跃播放端点与进程音频路由探测
│           ├── denoiser.py      # DeepFilterNet3 旁路实时人声降噪
│           ├── vad.py           # Silero AI 语音活动检测封装
│           ├── voice_out.py     # 按住说话队列、虚拟麦可用性预检、TTS 合成与 FFT 重采样播放
│           ├── key_sender.py    # 硬件扫描码自动按住游戏开麦键
│           ├── text_trans.py    # 快捷文字翻译与剪贴板互译
│           ├── hotkeys.py       # 全局点按 / 按住松开热键监听与安全调度
│           └── window_ctrl.py   # 悬浮窗置顶、八向拖拽缩放与窗口图标控制
├── frontend/                    # React 19 + TypeScript + Vite + Tailwind CSS v4
│   ├── public/                  # 网页 Favicon 与界面的高清 Logo 资源
│   ├── tests/                   # 跨端设置草稿契约测试脚本
│   └── src/
│       ├── App.tsx              # 四宫格控制台 + 无边框单页悬浮窗主框架
│       └── components/          # P1–P4 面板、SettingsModal（含 EnvCheckTab 等 settings/ 子页）、LogsModal
├── scripts/
│   └── process-cleanup.ps1      # 仅按项目路径安全清理旧进程的辅助脚本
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
2. **豆包语音 / DeepSeek 等国内接口提示 `ConnectError` 或网络请求失败？**
   - 常见原因是本机开启了 TUN / Clash 全局代理（Fake-IP `198.18.x.x`），将 `openspeech.bytedance.com`、`volces.com`、`deepseek.com` 等国内域名误走了海外节点导致 TLS 握手被重置。可打开 **「设置 → 环境检查」** 一键定位网络与 Fake-IP 状态，并在代理规则中将这些国内域名设为 `DIRECT` 直连。
3. **使用 Edge-TTS 偶尔提示超时或切换声音？**
   - 微软 `speech.platform.bing.com` 在国内网络下偶发 TLS 重置，推荐在「设置 → 模型设置 → 语音合成设置」使用 **DeepSeek 官方 TTS**、**火山豆包语音 TTS 3.0** 或 **Fish Audio TTS**，稳定且音色一致。
4. **如何查看运行报错与本地日志文件？**
   - 点击顶部与「设置」并列的 **「日志」** 按钮可实时筛选与复制，也可点击 **「打开日志目录」** 查看本地滚动日志文件 `data/logs/tactrans.log`；配置文件位于 `data/config.json`（已被 `.gitignore` 忽略，API Key 经 Windows DPAPI 绑定当前 Windows 用户加密保存，不会随 Git 提交泄露）。

---

## License

[MIT](./LICENSE)
