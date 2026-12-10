# 项目说明

Sprout 是一个从零实现的终端 AI Agent，目前定位为实验项目：重点不是做成一个成品应用，而是亲手把 Agent 的核心机制走一遍——工具调用、会话回放、流式输出、中断恢复，以及这些机制背后的工程约束。

设计目标可以概括成四句话：

1. **通用**：不绑定某个具体任务，模型决定何时调用工具，框架只负责执行与回填。
2. **可扩展**：工具通过注册表接入，新增工具不需要改循环代码。
3. **可回放**：每一次回填给模型的消息都会落盘，会话可以原样重放。
4. **不崩**：网络错误、工具错误、用户中断都要有明确的处理路径，下次输入还能继续聊。

## 它能做什么

- 与任意 OpenAI 兼容端点对话，支持流式输出；界面默认是全屏 TUI（可滚动对话、状态栏、补全菜单），也可以退回行模式。
- 让模型读取本地文件：`list_files` 看目录、`grep` 搜内容、`read_file` 按行读片段。三个工具都是只读的。
- 保存并恢复会话：`-c` 接最近一次，`-r` 列表挑，`--session` 按 id 精确恢复；聊天中也能用 `/resume` 切换，恢复时会把历史回填到屏幕上。
- 在无网络的测试环境里用脚本化的假服务验证整个循环，包括用管道无头驱动 TUI。

## 架构一览

```
用户输入
   │
   ▼
cli.py ──┬─► tui/（全屏界面：view 排版 + app 布局键位）
         └─► render.py（行模式）
   │
   ▼
agent.run_turn ─────────────► ai.AIService（OpenAI 兼容端点）
   │      │                          │
   │      │ tool_calls               │ 流式 chunk
   │      ▼                          ▼
   │  tools/registry ─► fs / search  stream.StreamAccumulator
   │      │ observation
   │      ▼
   └─ hooks（TurnHooks / _ChatHooks）
          │
          ├─► transcript.Transcript（JSONL 落盘）
          └─► 界面（TUI 视图 / rich 渲染器）
```

循环本体（`sprout/agent.py`）不认识终端，也不认识磁盘格式：它通过 `Hooks` 把事件交给界面和会话记录，通过 `AIService` 发请求，通过工具注册表执行动作。这个边界是「同一套循环既能跑全屏界面、也能跑行模式，还能被单测无头驱动」的前提。

## 模块清单

| 文件 | 职责 |
|---|---|
| `sprout/cli.py` | 命令行入口、参数解析、行模式聊天循环、界面选择（TUI / 行模式） |
| `sprout/tui/app.py` | 全屏界面：布局、键位、命令、会话切换、协作式取消 |
| `sprout/tui/view.py` | 正文排版：消息块、Markdown 片段、工具卡片、流式尾巴 |
| `sprout/agent.py` | 一轮对话的循环：终止条件、步数上限、回滚、中断 |
| `sprout/ai.py` | OpenAI 兼容客户端封装：连接复用、瞬时错误重试、错误分类与流的关闭 |
| `sprout/messages.py` | 消息契约：只保留协议字段，规范化 `tool_calls` |
| `sprout/stream.py` | 把流式 chunk 归一成一条完整 assistant 消息 |
| `sprout/transcript.py` | JSONL 会话记录、流式读取、清洗、恢复与会话检索 |
| `sprout/render.py` | 行模式的终端输出，以及 Markdown → ANSI 的共用渲染 |
| `sprout/commands.py` | 命令表、补全器、帮助文案（两种界面共用） |
| `sprout/session.py` | 会话装配、恢复提示、会话列表排版 |
| `sprout/textutil.py` | 按显示宽度折行 / 补位 / 截断（中文占两列） |
| `sprout/config.py` | 配置读写、默认值、system prompt 与工具提示 |
| `sprout/tools/registry.py` | 工具注册表、参数校验、错误转文本 |
| `sprout/tools/fs.py` | `list_files` / `read_file` |
| `sprout/tools/search.py` | `grep` |
| `sprout/tools/paths.py` | 读和搜共享的文件判断：路径、二进制、编码、`.gitignore` |

## 数据放在哪

所有持久化状态都在 `~/.byk/sprout/`：

```
~/.byk/sprout/
├── config.json      # 模型、API Key、API URL、stream/rich、max_steps、extra_body
├── history          # 输入历史，跨会话共享，上下键翻看
└── sessions/        # 每次有内容的对话一个 JSONL 文件
```

早期版本把配置直接写成 `~/.byk/sprout` 文件，首次运行会自动迁移到 `config.json`。

## 约定与边界

- **只读工具**：执行器只返回字符串，不写文件、不执行命令。没有沙箱，因为根本没有写操作。
- **错误即输入**：工具失败不会中断循环，而是把 `Error: ...` 作为 observation 回填，让模型自己纠正。
- **回放即现状**：恢复会话时 system prompt 按当前配置重建，不从文件里恢复；换模型或切换 `rich` 后，恢复的这一轮使用新设置。
- **中文优先**：工具提示和终端提示使用中文，模型被要求用中文给出简洁结论。

## 技术栈

Python 3.10+，依赖 `openai`、`prompt-toolkit`、`rich`；测试使用 `pytest`。

更细的机制与取舍见 [设计文档](design.md)，命令与参数见 [使用文档](usage.md)。
