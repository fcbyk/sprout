# 🌱 Sprout

**A General-Purpose AI Agent for the terminal.**

An experimental project exploring AI Agent architectures from scratch — tool use, replayable sessions, streaming output, and what it takes to keep the loop stable.

**Learn by building. Grow through exploration.**

## Install

```bash
byk --scope work@ venv
byk --scope work@ install
byk --scope work@ link
```

## Quick start

```bash
byk sprout                    # start a new chat
byk sprout -c                 # continue the most recent session
byk sprout -r                 # pick a past session
byk sprout --session 144147   # resume by id (suffix is enough)
byk sprout --set              # configure model / API key / options
```

Inside a chat: `/help`, `/sessions`, `/resume`, `/new`, `/exit`. `Ctrl+C` interrupts the current step.

## Docs

- [项目说明](docs/overview.md) — project scope, module map, design goals
- [设计文档](docs/design.md) — agent loop, streaming, tools, sessions, interrupt handling
- [使用文档](docs/usage.md) — installation, configuration, commands, tools, FAQ

## Tests

```bash
python -m pytest
```

The loop runs against a scripted fake service — no network needed.

## License

MIT
