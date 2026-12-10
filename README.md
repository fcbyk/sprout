# 🌱 Sprout

**A General-Purpose AI Agent.**

Sprout is an experimental project focused on exploring and implementing AI Agent architectures from the ground up.

The goal is to build a general-purpose, extensible agent while deeply understanding the core concepts and engineering principles behind agent development.

Rather than building a single-purpose AI application, Sprout aims to provide a foundation for exploring agent capabilities, including tool use, memory, planning, and autonomous execution.

**Learn by building. Grow through exploration.**

## Install

```bash
byk --scope work@ venv
byk --scope work@ install
byk --scope work@ link
```

## Usage

```bash
byk sprout            # start a new chat
byk sprout -c         # continue the most recent session
byk sprout -r         # pick a past session from a list
byk sprout --session 144147   # resume by id (any unique suffix works)
byk sprout --config   # show current config
byk sprout --set      # interactive configuration
```

## Sessions

Every message that gets fed back to the model is appended to a JSONL file, so a
session can be replayed instead of re-sent. Resuming loads that file and hands
the messages to the same loop — the model can't tell the difference.

Inside a chat, the same thing is available without restarting:

```
/resume [id]   list past sessions and switch, or jump straight to an id
/sessions      show the recent ones
/new           start a fresh session
/exit          quit
```

Two details that matter:

- **The system prompt is rebuilt, not replayed.** If you switched model or
  toggled `rich` between runs, the resumed turn uses the current settings.
- **Replay is sanitized.** The turn rollback in `agent.py` only rewinds memory —
  the transcript already has the assistant message on disk. So an interrupted
  session can end with `tool_calls` that never got answered, which OpenAI-
  compatible endpoints reject outright. `transcript.sanitize()` drops any
  incomplete tool-call cluster on load.

A session file is created on its first message, so quitting immediately leaves
nothing behind, and sessions with a question but no answer are hidden from the
list.

## Home directory

Everything Sprout persists lives in one directory:

```
~/.byk/sprout/
├── config.json      # model, api key, api url, stream/rich switches
├── history          # input history, shared across runs (up/down to recall)
└── sessions/        # transcript of every chat, one JSONL per session
```

`Tab` on a line starting with `/` completes the command; after `/resume ` it
suggests past sessions by id, with the opening question as a hint.

Older versions kept the config directly in `~/.byk/sprout` as a file. It is
migrated into `~/.byk/sprout/config.json` automatically on first run.

## Tool calling

Sprout is no longer a plain chat CLI: the model decides when to act. Each turn
is a loop — request, execute, feed the observation back, request again — until
the model stops asking for actions.

```
model(messages, tools) → tool_calls? ──yes──> execute → append tool message ──┐
        │                                              ▲                     │
        └──no──> return final answer                   └─────────────────────┘
```

The pieces:

| Module | Responsibility |
|---|---|
| `agent.py` | the loop: termination, `max_steps`, rollback, interrupt |
| `stream.py` | normalizes streaming chunks into one assistant message (aggregates `tool_calls` by `index`) |
| `messages.py` | message contract: `role` / `content` / `tool_calls` / `tool_call_id` |
| `tools/` | registry: name → schema + executor, validation, errors as text；`paths.py` 是 read / grep 共享的文件判断 |
| `render.py` | turns loop events into terminal output (rich and plain) |

Registered tools, all read-only:

| Tool | Reads | Notes |
|---|---|---|
| `list_files` | a directory | 最多 200 项，目录带 `/` |
| `read_file` | a slice of a file | 带行号，`offset` / `limit` 分页 |
| `grep` | file contents | 正则，遵守 `.gitignore`，跳过二进制与隐藏目录 |

No sandbox, and none of them can write: the executor only ever returns a string,
and every failure path is fed back to the model as `Error: ...` so it can correct
itself instead of guessing.

### 为什么读文件要自己分页

`read_file` 自己算预算，不依赖 registry 的兜底截断。兜底截断只会把最后一行
砍成半句 —— 模型既看不出少了什么，也不知道该怎么补。所以工具必须主动报出
「还有 N 行，用 offset=X 继续」，把分页变成一个它自己能走完的循环。

三个共享判断收在 `tools/paths.py`：二进制识别（NUL 字节 + 控制字符占比）、
解码（utf-8 → gb18030 → 有损）、`.gitignore` 解析。读和搜用同一套口径，否则
会出现「读得出来但搜不到」这种自相矛盾的行为。

读 / 搜 / 列的输出各自限在 20k 字符内，registry 还留了 24k 的兜底 —— 那只是
防止新工具忘了限量，不该是正常路径。`grep` 的命中行用 cwd 相对路径输出，
因为模型下一步要拿这个路径去 `read_file`。

Tool calls render on their own line, visually separate from prose. Two or more
tools per question is the normal shape:

```
You: run_turn 在哪定义？
▸ grep({"pattern": "def run_turn", "path": "sprout"}) → 1 处命中 / 1 个文件
▸ read_file({"path": "sprout/agent.py", "offset": 78, "limit": 40}) → 40 行
· · ·
它在 sprout/agent.py:78，是整个循环的入口...
```

### 中断要在三个地方清场

`Ctrl+C` 只回滚当前步，但界面上还有三样东西要手动收拾，否则下一次输入就崩：

1. **rich 的 Live**。`Status` 的刷新线程会一直往 stdout 写转义序列，而
   prompt_toolkit 同时在画输入行 —— 两条写流抢同一块终端，下一个 `prompt()`
   直接抛异常。所以 `TurnInterrupted` 和报错路径上必须先 `renderer.abort()`。
2. **渲染器的半截状态**。`buffer` / `block_lines` / 代码块状态都是实例字段，
   不清的话下一轮正文会接着上一轮那半句往下排。
3. **没读完的 HTTP 流**。生成器被放弃时要在 `finally` 里关掉底层响应，
   否则每中断一次就漏一条连接。

`abort()` 只丢内存里的半截内容，不动已落盘的会话记录 —— 屏幕上看到的和磁盘上
本来就不一致（被打断的那条 assistant 消息从没写进去）。

## Tests

```bash
python -m pytest
```

The loop is tested against a scripted fake service, so no network is needed.
