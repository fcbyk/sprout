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
byk sprout          # start chatting
byk sprout --config # show current config
byk sprout --set    # interactive configuration
```

## Home directory

Everything Sprout persists lives in one directory:

```
~/.byk/sprout/
├── config.json      # model, api key, api url, stream/rich switches
└── sessions/        # transcript of every chat, one JSONL per session
```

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
