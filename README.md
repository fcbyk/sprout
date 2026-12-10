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
| `tools/` | registry: name → schema + executor, argument validation, errors as text |
| `render.py` | turns loop events into terminal output (rich and plain) |

Currently registered tools: `list_files`. Read-only, no sandbox — the executor
only ever returns a string, and every failure path is fed back to the model as
`Error: ...` so it can correct itself instead of guessing.

Tool calls render on their own line, visually separate from prose:

```
You: sprout 包里有什么？
▸ list_files({"path": "sprout"}) → sprout (12 项)
· · ·
sprout/ 下有 agent.py、ai.py、stream.py 等 10 个源文件...
```

## Tests

```bash
python -m pytest
```

The loop is tested against a scripted fake service, so no network is needed.
