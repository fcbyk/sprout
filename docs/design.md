# 设计文档

这份文档记录 Sprout 的核心机制，以及每个机制背后要解决的问题。代码位置以 `sprout/` 下的模块为准。

## 1. 一轮对话的生命周期

`agent.run_turn()` 是一轮对话的入口。它原地修改调用方持有的 `messages`，循环执行「请求 → 执行动作 → 回填 observation」，直到模型不再请求动作。

```
                ┌──────────────────────────────────────────┐
                │                                          │
请求 messages ──►│ 模型请求（带 tools）                       │
                │      │                                  │
                │      ├─ 无 tool_calls ─► 返回最终答案      │
                │      │                                  │
                │      └─ 有 tool_calls ─► 逐个执行工具      │
                │                              │           │
                │              observation 回填到 messages ─┘
                └──────────────────────────────────────────┘
```

几个关键细节：

- **终止条件**：没有 `tool_calls` 就结束。正文为空也按终止处理（`stop_reason="empty"`），否则模型可能空转到步数上限。步数用尽返回 `stop_reason="max_steps"`，默认 8 步，可在配置里调整。
- **hooks 是唯一出口**：`Hooks` 定义了 `on_step_start / on_text / on_step_end / on_tool_call / on_message` 五个事件。循环本身既不打印终端，也不写文件——TUI 用 `TurnHooks` 把事件写进视图和会话记录，行模式用 `_ChatHooks` 分发给渲染器；单测里用默认空实现，不需要伪造终端。
- **两级回滚**：进入一轮时记下 `turn_mark = len(messages)`，每一步请求前记下 `step_mark`。中断只删掉当前步新增的消息（`del messages[step_mark:]`），已完成的步骤保留；其他异常则回滚整轮（`del messages[turn_mark:]`）。这样交给服务端的永远是一个合法的 wire 序列——不会出现只有 `tool_calls` 却没有对应 `tool` 消息的孤儿 assistant。行模式的 `Ctrl+C`（`KeyboardInterrupt`）和 TUI 的协作式取消（hooks 抛 `TurnInterrupted`）走的是同一个回滚分支。
- **工具列表按需传入**：`tools = schemas() or None`，没有注册工具时不传 `tools` 字段。

## 2. 流式响应与工具调用的聚合

流式 chunk 不能直接当消息用，尤其是工具调用：`id` 和 `name` 通常只在首片出现，后续分片只补 `arguments`，而且 `arguments` 是分片字符串。

`stream.StreamAccumulator` 的处理方式：

- `feed(chunk)` 按 `index` 把 `tool_calls` 累积到槽位里，`arguments` 逐片拼接，最后按 index 顺序输出；正文片段逐片收集，同时返回给 `hooks.on_text` 用于即时显示。
- `finish()` 产出一条完整的 assistant message 和 `finish_reason`。纯工具调用的轮次 `content` 为 `None`。
- `choices` 为空的收尾 chunk（只带 usage）直接跳过。
- `_request()` 用 `try/finally` 包住消费过程：中断或主动 `close()` 时调用 `close_quietly(response)` 关掉底层 HTTP 流，否则每中断一次就漏一条连接。

非流式路径则只取第一个 choice，`model_dump()` 后走同一条消息规范化逻辑。

## 3. 消息协议边界

供应商经常在 message 里塞 `annotations`、`refusal`、`audio` 等扩展字段，原样回填会让部分端点返回 400。`messages.WIRE_FIELDS` 把边界收紧到协议认识的五个字段：`role / content / tool_calls / tool_call_id / name`。

`to_wire()` 负责两件事：

1. 只保留上述字段中值非 `None` 的项；
2. assistant 消息保证有 `content`（缺则补 `None`），`tool_calls` 为空时移除该字段，非空时逐条规范化——`arguments` 即使供应商给成了 dict，也转成 JSON 字符串。

`transcript.py` 落盘时用同样的字段白名单，避免出现「磁盘上能读出来，发给服务端却被拒」的不一致。

## 4. 工具系统

### 注册表

`tools/registry.py` 是一个全局字典：`name → ToolSpec`。`ToolSpec` 包含名称、描述、JSON Schema 参数、执行器。模块导入即注册（`tools/__init__.py` 导入 `fs` 和 `search`），新增工具只要实现执行器并 `register()`，循环代码不用改。对外提供的 `schemas()` 直接生成 OpenAI 兼容的 tools 数组。

### 失败是输入，不是异常

`execute_tool_call()` 承诺永远返回 `ToolResult`，绝不向外抛异常：

- 幻觉的工具名 → `Error: 未知工具 'x'，可用工具: ...`；
- 参数不是合法 JSON、缺必填项、类型不对 → `Error: ...`；
- 执行器内部抛错 → `Error: TypeError: ...`。

`ToolResult` 刻意把 `observation`（回填给模型的完整文本）和 `summary`（终端一行摘要）分开：模型需要细节，人只需要一行。所有观测还有一个 24k 字符的兜底截断，防止新工具忘记限量把请求撑爆——但那只是保险，正常工具应自己控制输出。

### 读文件为什么要自己分页

`read_file` 自己算预算，不依赖 registry 的兜底截断。兜底截断只会把最后一行砍成半句，模型既看不出少了什么，也不知道该怎么补。所以工具必须主动报出「还有 N 行，用 `offset=X` 继续」，把分页变成一个模型自己能走完的循环。

读 / 搜 / 列的输出各自限制在 20k 字符内。`grep` 的命中行输出 cwd 相对路径，因为模型下一步要拿这个路径去 `read_file`；相对 root 的路径在子目录搜索时会读不到。

### 共享的文件判断

`tools/paths.py` 收拢了三件共享的脏活：

- **二进制识别**：NUL 字节是铁证，控制字符占比超过 15% 是旁证；
- **解码**：`utf-8-sig → gb18030 → utf-8 有损替换`。中文旧文件大量是 GBK/GB18030，直接按 utf-8 会整篇乱码；
- **`.gitignore` 解析**：只实现注释、目录尾斜杠、basename / 相对路径匹配的常用子集，不处理反选和嵌套规则——宁可少忽略几个文件，也不要错误地藏起用户要找的文件。

读和搜用同一套口径，否则会出现「读得出来但搜不到」这种自相矛盾的行为。`grep` 遍历目录的顺序是确定的（文件名排序），避免同样的搜索两次给出不同顺序，让模型误以为文件变了。

## 5. 会话记录与恢复

`Transcript` 把每条回填给模型的消息按 JSONL 追加落盘，第一条消息到达时才写 session 头（`type/id/started_at/cwd`）。懒创建是为了不让聊两句就退出的空会话在恢复列表里堆一堆空壳。

恢复流程：

1. `load_messages(path)` 逐行读 message 记录，过滤字段；
2. `sanitize()` 清洗；
3. CLI 用一个新拼的 system prompt 加上回放消息，构造本轮 `messages`。

**为什么必须 sanitize**：`run_turn` 的回滚只回滚内存（`del messages[step_mark:]`），transcript 早就落盘了。中断或报错的会话可能留下「有 `tool_calls` 但没有对应 `tool` 消息」的 assistant，原样回放会让兼容端点直接 400。`sanitize()` 从前往后扫描：遇到不完整的工具调用簇就整簇丢掉，顺带丢掉没有 assistant 认领的孤儿 tool 消息。

**读文件和扫目录不是一回事**：`_records()` 用文件句柄逐行迭代，不把整份 jsonl 读进内存；`describe()` 也只在一趟遍历里累计字段，不把记录摊成几个列表。`sprout -r` 要扫过 sessions 目录里的每个文件，峰值内存和单个会话有多大就该无关。解码用 `errors="replace"`：进程被打断时最后一行可能停在半个汉字上，严格解码会抛 `UnicodeDecodeError`，而它是 `ValueError` 不是 `OSError`，原来的 `except OSError` 接不住 —— 那一下会把整个 `-r` 打崩。

**会话发现**：`find_session()` 支持完整路径、完整 id 和唯一后缀片段；匹配多个时抛 `AmbiguousSession` 让用户写长一点。`list_sessions()` 按 `started_at` 倒序列出，只有同时存在 user 和 assistant 消息的会话才算可恢复——只有提问没有回答的会话没有恢复价值。恢复时如果记录的 `cwd` 与当前目录不同，CLI 会提示工具按当前目录执行。

## 6. 中断要在三个地方清场

`Ctrl+C` 只回滚当前步，界面上还有三样东西要手动收拾，否则下一次输入就崩：

1. **rich 的 Live**：`Status` 的刷新线程会持续往 stdout 写转义序列，而 `prompt_toolkit` 同时在画输入行——两条写流抢同一块终端，下一个 `prompt()` 直接抛异常。所以 `TurnInterrupted` 和报错路径都要先 `renderer.abort()`。
2. **渲染器的半截状态**：`buffer` / `block_lines` / 代码块状态都是实例字段，不清的话下一轮正文会接着上一轮那半句往下排。
3. **没读完的 HTTP 流**：见第 2 节，生成器被放弃时要在 `finally` 里关掉底层响应。

`abort()` 只丢内存里的半截内容，不动已落盘的会话记录——屏幕上看到的和磁盘上本来就不一致（被打断的那条 assistant 消息从没写进去）。

TUI 里没有第 1 条的问题（没有 rich 的 Live，转圈画在自己的状态行里、走 prompt_toolkit 的重绘），但第 2、3 条同样成立：`TurnHooks.abort()` 丢掉流式尾巴，生成的流在 `finally` 里关掉。

## 7. 界面层：全屏 TUI

界面分成三层，互相不知道对方的实现：

- `tui/view.py`：纯内容与排版。把「用户消息 / assistant 的 Markdown / 工具调用 / 提示」变成块，按终端宽度排成 prompt_toolkit 片段，没有应用对象，单测里可以直接断言文本。
- `tui/app.py`：布局与交互。顶部状态行、可滚动正文、补全菜单、输入框、底部状态行，外加键位、命令、会话切换和取消。
- `TurnHooks`：循环事件的接收方，把事件写进 view 和 transcript。

几个值得记下来的取舍：

**Markdown 先渲染成 ANSI，再交给 TUI。** `render.render_markdown_lines(text, width)` 用一个绑在 `StringIO` 上的 rich `Console` 把 Markdown 渲染成 ANSI 行，view 再把它解析成片段、把相邻同色的字符合并成一段。代码块、表格、标题的排版继续由 rich 负责，TUI 只做「贴行」这一件事——在 TUI 里另写一套 Markdown 排版，迟早和行模式的观感分叉。排版结果按宽度分桶缓存：终端一拉宽就重排，平时读缓存。

**run_turn 在工作线程里跑。** 它是阻塞的，直接压在事件循环上连光标都不闪。任务用 `asyncio.to_thread` 丢到线程池，hooks 回调里只改状态再 `app.invalidate()`——`invalidate()` 内部是 `call_soon_threadsafe`，可以在工作线程里调。状态栏的转圈是一个 `loop.call_later` 自循环，只在忙碌时跑。

**取消是协作式的，不是信号。** 全屏模式下 `Ctrl+C` 是一个按键事件，不会产生 `KeyboardInterrupt`。`TurnHooks` 在每个回调开头检查一个 `threading.Event`，置位就抛 `TurnInterrupted`；`run_turn` 把 `KeyboardInterrupt` 和 `TurnInterrupted` 放进同一个 `except` 分支，于是回滚规则只有一份：删掉当前步新增的消息，已完成的步骤保留。代价是「等第一个 token」时按中断，要等到下一个 chunk 才生效；换来的是连接、终端和消息序列都不会停在半路。

**滚动靠「钉住光标」。** 正文是不可聚焦的 `FormattedTextControl`，它没有可动光标，prompt_toolkit 会因此把滚动位置夹回 0。解法是给它一个 `get_cursor_position` 回调：跟随模式返回最后一行，prompt_toolkit 为了让光标可见会自己算出折行后的真实底部；往上翻之后返回当前滚动位置，视图就停在原地。手写 offset 既算不准折行，也会被库再夹一次。

**滚轮要自己接管。** `Window` 内置的滚轮处理一次只滚一行，更麻烦的是它直接改 `vertical_scroll`，然后「跟随底部」的光标在同一帧又把位置夹回底部——用户看到的就是滚轮毫无反应。所以正文窗口的 `_mouse_handler` 被替换成自己的实现（按格派发时机在渲染时查表，实例属性可以覆盖方法），一次滚三行并顺手退出跟随模式。滚动上限也不能用 `render_info.content_height`：那是逻辑行数，长段落折成三行它只算一行，上限偏小就翻不到底；`View` 在排版时按显示宽度算出真实行数。

**补全菜单不做成浮动层。** 输入框贴在屏幕底部，浮动菜单要么盖住状态栏、要么盖住正文。做成输入框上方的一行，出现时正文让位几行，反而更像终端该有的样子。

**行模式不是遗留代码。** `--plain`、非终端环境、TUI 启动失败都会走 `cli._plain_chat_loop`。两条路径共用会话文件、输入历史、命令表和补全器，随时可以换一种继续聊。

## 8. 行模式的渲染层

`MarkdownRenderer` 是一个按块累积的小型状态机，状态为 `NORMAL / CODE / TABLE / LIST`。遇到空行、块类型切换或 `finish_step()` 时 flush 一块：代码块走 rich `Syntax` 面板，标题按层级着色，其余走 rich `Markdown`。流式输出下这样能避免半截 Markdown 被反复重绘，也让代码块等到闭合再上色。

`RichTurnRenderer` 和 `PlainTurnRenderer` 都实现 `Hooks` 接口，配置 `rich` 决定用哪套。工具调用单独占一行（`▸ tool(args) → summary`），与正文视觉分离；纯文本模式把工具输出标成 `[ok]` / `[err]`。

## 9. 配置与 system prompt

配置写在 `~/.byk/sprout/config.json`，默认值在 `config.DEFAULT_CONFIG`：模型 `deepseek-flash`、DeepSeek 端点、`stream`/`rich` 开启、`max_steps` 为 8。`--set` 逐项交互，`--config` 只读展示（API Key 打码）。

system prompt 按 `rich` 开关在两套模板间选择，再拼上 `TOOL_HINT`。`TOOL_HINT` 告诉模型先 `grep` 定位行号、再 `read_file` 读那一段，长文件按提示的 `offset` 分页，用中文给结论。

恢复会话时 system prompt **重新拼，不回放**——`model` / `rich` / `stream` 可能早就改了，旧 prompt 会让恢复后的行为跟设置面板对不上。

## 10. 客户端复用与重试

`AIService` 按 `(api_key, base_url, timeout)` 缓存 OpenAI 客户端，配置变了才重建，旧的先关掉。一轮对话里每一步都要发请求，每一步新建客户端就等于每一步重做一次 TCP/TLS 握手，旧客户端还带着一个没人关的连接池。CLI 在退出路径上调用 `close()` 显式收尾，不等 GC。

重试上限 2 次（共 3 次尝试），指数退避：超时、连接失败、408/409/429、5xx。400/401/422 这类参数或鉴权错误不重试 —— 同样的请求重发一次不会变好，只会让用户多等两秒。

流式路径多一条约束：**已经吐过字就不再重试**，否则屏幕上会出现重复的半句话。判定点是 `_stream_chunks` 里的 `emitted` 标志，它同时保证了「握手阶段抖动」和「读流读到一半断了」这两种情况走不同的分支。

## 11. 测试策略

测试用脚本化的假 `AIService` 驱动循环，不访问网络。`tests/` 覆盖循环终止与回滚、流式聚合、消息规范化、会话清洗与检索、渲染与工具执行，以及客户端复用与重试的边界。`python -m pytest` 即可运行。
