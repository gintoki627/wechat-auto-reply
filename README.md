<div align="center">

# 工作台 · wxauto

**微信接入 AI API Key，实现自动回复 · 轻量、可维护的 PC 微信视觉 AI 自动回复工作台**

*无协议破解 · 无内存注入 · 物理鼠标 0 移动 · 好友/群独立人设防串台 · 群聊支持 `@我` 才回*

![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%20~%203.12-3776AB?style=flat-square)
![WeChat](https://img.shields.io/badge/WeChat-3.x%20%7C%204.x-07C160?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-brightgreen?style=flat-square)

</div>

---

## ✨ 核心特性

- **🖥️ 现代轻量「工作台」桌面端（CustomTkinter）**
  - 左侧导航栏 + 卡片式布局，支持一键切换 **浅色 / 深色模式**；
  - 4 个核心模块：**概览与日志**、**好友与群规则**、**模型与设置**、**仿真沙盒**；
  - 无需安装数百 MB 的重型 GUI 框架，启动快、代码精简易二次开发。
- **👥 好友与群聊独立规则（人设彻底隔离，绝不串台）**
  - 每个好友和群聊可单独配置开关与专属 Prompt，填了专属人设就**完全覆盖默认人设**，同时拥有独立的对话上下文记忆；
  - 严防短名越配（如 `张三` 绝不会误配 `张三丰`），顶栏自动过滤图标/问号等 OCR 误识噪音。
- **🔔 群聊双模式（支持 `@我` 才回）**
  - `mention_only`（推荐）：仅当群消息中命中 `@你的名字`（支持多个别称及自定义额外触发词）时才回复；
  - `all`：群内每条新消息均自动回复；
  - 未加入群白名单的所有群聊一律硬拦截，并自动兼容群人数 `(12)` 动态变化。
- **👻 后台静默抓图 + 虚拟离屏隐形 + 鼠标 0 移动**
  - 通过 Windows `PrintWindow` 后台抓图与自适应分割线校准（兼容微信 3.x / 4.x、深浅主题与高 DPI 缩放）；
  - 通过 `PostMessageW` 静默切窗并发送，支持启动时自动拉起/锁定微信与一键离屏挂载；
  - 发送前二次核验顶栏防止串发，发送后通过绿底气泡差分验收。
- **🔌 兼容主流 OpenAI 协议模型**
  - 内置一键填入预设：**智谱（`glm-4-flash` 免费）**、**DeepSeek**、**MiniMax**、**Gemini**、**本地 Ollama**。
- **🔥 配置热生效 & 仿真沙盒**
  - 支持直接编辑 `config.json` 或在工作台界面保存，监听运行中即时生效；
  - 内置仿真沙盒与 `--dry-run` 模拟模式，先验证触发规则和回复效果再上线。

---

## 🚀 快速开始

### 方式一：直接下载免安装版（推荐）

前往 [Releases 页面](https://github.com/gintoki627/wechat-auto-reply/releases/latest) 下载 `wechat-auto-reply-v1.0.0-win64.zip`，解压后直接双击 **`wxauto-workbench.exe`** 即可打开「工作台」（首次启动会自动根据 `config.example.json` 生成 `config.json`，无需安装 Python）。

### 方式二：从源码运行

#### 1. 环境准备

- **系统**：Windows 10 / 11
- **Python**：**3.10 ~ 3.12**（`rapidocr_onnxruntime` 暂不支持 3.13+）
- **微信**：已登录的 PC 版微信（3.x 或 4.x）

```powershell
git clone https://github.com/gintoki627/wechat-auto-reply.git
cd wechat-auto-reply

# 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\activate

# 安装精简依赖
pip install -r requirements.txt
```

### 2. 初始化配置文件

```powershell
Copy-Item config.example.json config.json
```

### 3. 启动「工作台」

直接双击项目根目录的 **`打开工作台.bat`**，或在终端运行：

```powershell
.\.venv\Scripts\python.exe gui.py
```

进入工作台后：
1. 在 **「模型与设置」** 填入你的模型接口与 API Key（支持一键填入智谱/DeepSeek/MiniMax/Gemini/Ollama 预设）及 **`@我` 识别名**；
2. 在 **「好友与群规则」** 添加要自动回复的好友备注或群名称（不带末尾人数括号），并分别设定独立人设；
3. 先在 **「仿真沙盒」** 测试触发规则和模型回复；
4. 回到 **「概览与日志」** 点击 **「启动监听」**（保持微信登录，**不要最小化到任务栏**，可使用「离屏隐藏微信」）。

---

## ⌨️ 命令行用法（可选）

除了桌面工作台，也可以直接用 `main.py` 在终端操作：

```powershell
# 正式开始监听
.\.venv\Scripts\python.exe main.py

# 模拟运行（识别并生成回复，但绝不发送到微信）
.\.venv\Scripts\python.exe main.py --dry-run

# 实时诊断当前微信窗口识别状态（布局/顶栏/气泡/红点）
.\.venv\Scripts\python.exe main.py --inspect

# 离线测试单条消息的规则判定与 AI 回复
.\.venv\Scripts\python.exe main.py --test "测试群名" "@小明 晚上吃啥"

# 离屏隐藏 / 还原微信窗口
.\.venv\Scripts\python.exe main.py --hide
.\.venv\Scripts\python.exe main.py --show
```

---

## ⚙️ 配置文件说明 (`config.json`)

```json
{
    "api": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4/",
        "api_key": "你的API_KEY",
        "model": "glm-4-flash",
        "temperature": 0.7,
        "timeout_seconds": 20,
        "max_retries": 2
    },
    "bot": {
        "my_names": ["你的群昵称或微信名"],
        "check_interval_seconds": 1.0,
        "settle_seconds": 0.35,
        "cooldown_seconds": 3.0,
        "max_history_turns": 6,
        "auto_switch_red_badge": true,
        "auto_lock_wechat_on_start": true,
        "auto_hide_on_start": false,
        "dry_run": false,
        "reply_prefix": ""
    },
    "default_prompt": "你就是微信账号主人本人，口语化简短回复，不暴露AI身份。",
    "friends": {
        "好友备注A": {
            "enabled": true,
            "prompt": "留空则使用 default_prompt；填写后完全覆盖，绝不串台"
        }
    },
    "groups": {
        "测试群名": {
            "enabled": true,
            "mode": "mention_only",
            "extra_triggers": [],
            "prompt": "群聊专属独立人设"
        }
    },
    "blacklist": [
        "微信团队", "文件传输助手", "腾讯新闻", "微信支付",
        "服务通知", "订阅号消息", "公众号", "服务号"
    ]
}
```

---

## 📁 目录结构

```text
wxauto/
├── gui.py               # 「工作台」现代轻量桌面界面 (CustomTkinter)
├── main.py              # 主循环引擎 & CLI 工具 (--dry-run / --inspect / --test / --hide / --show)
├── rules.py             # 白名单严格匹配、群 @我 触发逻辑、独立人设隔离、去重与冷却
├── wx_vision.py         # 自适应分割线校准、ROI OCR、顶栏去噪、气泡解析、绿底差分验收
├── wx_win32.py          # Win32 窗口定位、PrintWindow 后台抓图、离屏隐藏/还原、静默投递
├── llm_client.py        # OpenAI 兼容客户端（超时重试、按对象隔离记忆、输出清洗）
├── tests.py             # 单元测试套件
├── config.example.json  # 脱敏配置模板
├── requirements.txt     # 极简依赖清单
├── 打开工作台.bat        # 双击启动「工作台」
├── 启动监听.bat          # 双击命令行监听
├── 模拟运行.bat          # 双击 dry-run 模拟运行
├── 诊断当前窗口.bat      # 双击诊断当前微信画面
├── 离屏隐藏微信.bat      # 一键隐藏微信到虚拟离屏
└── 还原微信窗口.bat      # 一键还原微信窗口
```

---

## 🧪 运行测试

```powershell
.\.venv\Scripts\python.exe tests.py
```

---

## ⚠️ 免责声明

1. 本项目仅基于 Windows 标准窗口抓图、OCR 识别与系统消息机制实现，不涉及任何反编译、内存注入或微信协议破解；
2. 请勿将包含个人 `api_key` 与好友备注的 `config.json` 提交到公开仓库（`.gitignore` 已默认排除）；
3. 自动化交互请理性低频使用，建议优先使用测试账号或小范围白名单验证，使用者须自行承担相关使用与合规责任。
