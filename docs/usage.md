# 使用文档

## 安装

项目使用 `byk` 管理虚拟环境：

```bash
byk --scope work@ venv
byk --scope work@ install
byk --scope work@ link
```

也可以用标准方式安装：`pip install -e .`，之后会有 `sprout` 命令可用。

## 首次配置

第一次启动如果没有 API Key，会自动进入交互式设置。也可以主动运行：

```bash
byk sprout --set       # 或直接 sprout --set
byk sprout --config    # 查看当前配置（API Key 打码）
```

可配置项：

| 项 | 说明 |
|---|---|
| `model` | 模型名，默认 `deepseek-flash` |
| `api_key` | API Key，必填；输入时不回显 |
| `api_url` | OpenAI 兼容端点，默认 `https://api.deepseek.com/chat/completions`；带 `/chat/completions` 后缀也能识别 |
| `stream` | 流式输出，默认开 |
| `rich` | 富文本渲染（Markdown、语法高亮、状态动画），默认开 |
| `extra_body` | 附加 JSON 请求体，可选；格式无效会保留原值 |
| `max_steps` | 一轮最多执行多少步工具调用，默认 8 |

配置保存在 `~/.byk/sprout/config.json`。

## 启动与恢复

```bash
byk sprout                    # 新会话
byk sprout -c                 # 继续最近一次会话
byk sprout -r                 # 从列表里挑一次会话
byk sprout --session 144147   # 按 id 恢复，唯一后缀即可
```

`-c`、`-r`、`--session` 三者互斥。按 id 恢复时写完整 id、唯一片段或直接给 `.jsonl` 路径都行；片段匹配到多个会话会列出候选，让你写得更具体。

启动横幅会显示当前模型、`rich` / `stream` 开关、`max_steps` 和已注册的工具。恢复会话时会回显最近 4 行上文；如果会话记录时的目录和当前目录不同，会提示工具按当前目录执行。

## 聊天中的命令

| 命令 | 作用 |
|---|---|
| `/resume [id]` | 列出会话并切换；带 id 直接切 |
| `/sessions`（`/ls`） | 查看最近的可恢复会话 |
| `/new` | 开一个新会话 |
| `/help` | 显示命令帮助 |
| `/exit`（`exit`、`quit`、`/q`） | 退出 |

行首输入 `/` 会弹出命令补全；`/resume ` 后面会补会话 id，并把第一条提问作为提示显示。会话列表有缓存，切换会话后会自动刷新。

`Ctrl+C` 中断当前步骤：已完成的步骤保留在会话里，当前步回滚。下次输入可以接着聊。

## 工具使用

模型可以使用三个只读工具，不需要手动调用——直接提问即可，模型会自行决定何时使用。了解它们的行为有助于写出更容易得到准确回答的问题：

| 工具 | 参数 | 行为 |
|---|---|---|
| `list_files` | `path`（可选，默认当前目录） | 列目录，目录名带 `/`；最多 200 项 |
| `grep` | `pattern`（必填）、`path`、`glob`、`ignore_case`、`max_results` | Python 正则搜索，输出 `路径:行号: 内容`；默认 50 条命中，上限 200 |
| `read_file` | `path`（必填）、`offset`、`limit` | 带行号读文件；默认从 1 行起读 200 行，单次最多 2000 行 |

一些实际约束：

- `grep` 遵守 `.gitignore`，自动跳过隐藏目录、`.git`、`node_modules`、`__pycache__` 等常见目录，以及二进制文件；超过 2MB 的文件不搜。
- `read_file` 单次输出上限 20k 字符，单行超过 2000 字符会截断；文件超过 20MB 时拒绝读取。输出末尾如果还有内容，会提示 `用 offset=N 继续`。
- 找东西的高效顺序是「先 `grep` 定位行号，再 `read_file` 读那一段」。长文件让模型按 `offset` 分页，而不是一次读完。
- 工具失败会把 `Error: ...` 回填给模型，它通常会自己改参数重试。

## 数据目录

```
~/.byk/sprout/
├── config.json      # 配置
├── history          # 输入历史，上下键翻看，跨会话共享
└── sessions/        # 会话记录，一个 JSONL 文件一次对话
```

会话文件是追加写的 JSONL：第一行是 session 头，之后每行是一条消息。聊两句就退出的空会话不会留下文件；只有提问没有回答的会话不会出现在恢复列表里。

早期版本把配置直接写成 `~/.byk/sprout` 文件，首次运行会自动迁移到 `config.json`。

## 常见问题

**终端渲染异常退出**：对话已经落盘，用 `sprout -c` 继续上次会话即可。换个兼容的终端或减少富文本特性（`--set` 里关掉 `rich`）通常能解决。

**提示已达最大步数**：模型连续调用了 8 次工具还没给出答案。可以简化问题、缩小文件范围，或者用 `--set` 调大 `max_steps`。

**API 相关错误**：`AIServiceError` 会把常见失败翻译成 `网络错误`、`API Key 错误`、`后端逻辑错误`，方便先判断是配置问题还是服务端问题。

**恢复后工具读不到原来的文件**：会话头记录了创建时的 `cwd`，工具始终按当前目录执行。启动时若两者不同会有提示；必要时切回原目录再恢复。

## 测试

```bash
python -m pytest
```

循环使用脚本化的假服务，不需要网络。

更多机制说明见 [设计文档](design.md)，模块划分见 [项目说明](overview.md)。
