# Call and Callback

[![PyPI version](https://img.shields.io/pypi/v/Call-Callback.svg)](https://pypi.org/project/Call-Callback/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://pypi.org/project/Call-Callback/)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-green.svg)](https://github.com/entr0pia/Call-Callback/blob/main/LICENSE)

[English](https://github.com/entr0pia/Call-Callback/blob/main/README.md) | **简体中文**

轻量级`stdio` MCP回调桥接服务，让从智能体在完成任务或遇到疑问时，主动查询近期Antigravity会话并将结果异步回传，唤醒主智能体（Antigravity）。

## 工作原理

![Call-Callback 工作原理](https://raw.githubusercontent.com/entr0pia/Call-Callback/main/docs/architecture.png)

1. **Antigravity Sidecar（`external-relay`）**：作为Antigravity桌面端托管的全局Sidecar运行在本地（默认监听`http://127.0.0.1:18765`），直接继承Antigravity实时内部环境变量（`ANTIGRAVITY_LS_ADDRESS`与`ANTIGRAVITY_CSRF_TOKEN`），对外提供受Bearer Token保护的`/health`、`/conversations`与`/send`本地HTTP接口。外部从智能体仅通过`Call-Callback` `stdio` MCP通信，由`Call-Callback`绕过系统代理并自动从`/health`读取与刷新Token，避免向外部智能体暴露Antigravity内部凭证。
2. **会话查询与`agentapi`异步唤醒**：当从智能体调用`list_conversations`时，`external-relay`通过`ANTIGRAVITY_LS_ADDRESS`请求Antigravity内部的`ConversationService/ListConversations`接口；当从智能体调用`chat`时，`external-relay`调用Antigravity内置的`agentapi send-message --as-user -- <conversation_id> <prompt>`（Windows下自动解析`agentapi.BAT`直连`language_server.exe agentapi`以防止多行消息被`cmd.exe`截断），将`[Servant Callback]`消息注入目标主会话并异步唤醒主智能体。

## 前置准备

- 已安装[`uv`](https://docs.astral.sh/uv/)，要求Python 3.11+
- 已安装并打开Antigravity桌面端

## 快速开始

### 1. 安装配套Skills

先为主智能体和从智能体分别装上配套Skill：

```bash
npx skills add https://github.com/entr0pia/Call-Callback
```

也可以手动将`skills/ccb-master`和`skills/ccb-servant`复制到对应智能体的全局Skills目录，例如`~/.agents/skills/`：

| Skill                                                                                            | 适用对象                      | 作用                                                                                 |
| ------------------------------------------------------------------------------------------------ | ----------------------------- | ------------------------------------------------------------------------------------ |
| [`ccb-master`](https://github.com/entr0pia/Call-Callback/blob/main/skills/ccb-master/SKILL.md)   | 主智能体（Antigravity）       | 安装并检查`external-relay` Sidecar，派发任务时附带回调上下文，收到回调后继续追加对话 |
| [`ccb-servant`](https://github.com/entr0pia/Call-Callback/blob/main/skills/ccb-servant/SKILL.md) | 从智能体（OpenCode、Codex等） | 安装并配置`call-callback` MCP，规范何时及如何向主智能体发起回调                      |

### 2. 发给主智能体（Antigravity）的提示词

```text
请帮我在本地安装并启用 external-relay Sidecar，完成后确认本地回调服务正常运行。
```

> 如需手动配置Sidecar，请参阅[docs/sidecar.md](https://github.com/entr0pia/Call-Callback/blob/main/docs/sidecar.md)。

### 3. 发给从智能体的提示词

发给要接入的从智能体，例如OpenCode、Claude Code、Codex，或者另一个Antigravity实例：

```text
请帮我安装并配置 call-callback 本地 stdio MCP 服务，使用 `uvx Call-Callback` 启动，完成后调用 `list_conversations` 验证连通性。
```

> 若配置在另一个Antigravity实例上，写入配置后重启一次Antigravity App即可生效。

## MCP工具

- `list_conversations(limit=20, run_state="")`：获取近期Antigravity会话列表，按更新时间降序排列，支持按`RUN_STATE_RUNNING`或`RUN_STATE_IDLE`筛选（已向Sidecar透传`pageSize`，避免超过20条时漏查）。
- `chat(message, conversation_id="", sender="", session_id="", kind="reply")`：向目标主智能体会话投递消息并唤醒原会话。`conversation_id`留空时自动绑定唯一运行中的会话；`kind`支持`result`、`question`、`progress`、`reply`；传入`sender`与`session_id`便于主智能体醒来后对同一从智能体会话继续追加对话；返回值包含`truncated`标记以提示正文是否被截断。

## 配置与日志

### 1. 查看路径与诊断

```powershell
uvx Call-Callback paths
uvx Call-Callback doctor
```

- **配置文件**：首次运行自动按模板生成，位于系统标准用户配置目录（可使用`paths --no-init`只读查看）：
  - Windows：`%LOCALAPPDATA%\Call-Callback\config.yaml`
  - macOS：`~/Library/Application Support/Call-Callback/config.yaml`
  - Linux：`~/.config/Call-Callback/config.yaml`
- **审计日志**：按日期写入系统临时目录`call-callback/logs/call-callback-YYYY-MM-DD.log`，采用JSONL格式并自动脱敏Bearer Token，随系统临时目录机制自动清理。

### 2. `config.yaml`配置说明

```yaml
relay:
  url: "http://127.0.0.1:18765"
  # 留空时自动从 /health 的 tokenFile 或默认 Sidecar 路径读取并在 401 时刷新
  token: ""
  token_file: ""
  timeout_seconds: 35.0
  max_retries: 3
  retry_base_seconds: 0.5

callback:
  default_conversation_id: "auto"
  max_message_chars: 4000
```

| 配置项                             | 类型     | 默认值                     | 说明                                                                                                                                                   |
| ---------------------------------- | -------- | -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `relay.url`                        | `string` | `"http://127.0.0.1:18765"` | `external-relay` Sidecar的HTTP地址，回环地址默认绕过系统代理                                                                                           |
| `relay.token`                      | `string` | `""`                       | 静态Bearer Token；留空则自动发现并在遇到`401`时刷新                                                                                                    |
| `relay.token_file`                 | `string` | `""`                       | 手动指定Token文件路径；留空时通过`/health`探测（仅限本地回环可信目录）或回退到`~/.gemini/antigravity/sidecar_data/external-relay/data/relay-token.txt` |
| `relay.timeout_seconds`            | `float`  | `35.0`                     | 单次HTTP请求超时秒数，需大于0（默认高于Sidecar 30s执行超时，避免提前超时重试）                                                                         |
| `relay.max_retries`                | `int`    | `3`                        | 网络错误、`429`或`5xx`响应时的最大重试次数（带Jitter退避与`idempotencyKey`去重）                                                                       |
| `relay.retry_base_seconds`         | `float`  | `0.5`                      | 指数退避重试的基础间隔秒数，需大于0                                                                                                                    |
| `callback.default_conversation_id` | `string` | `"auto"`                   | 调用`chat`未传`conversation_id`时的默认值；`"auto"`会绑定唯一`RUN_STATE_RUNNING`会话                                                                   |
| `callback.max_message_chars`       | `int`    | `4000`                     | 回调消息正文最大字符数，最低100，超出自动截断并在工具返回中标记`truncated: true`                                                                       |

### 3. 环境变量覆写

环境变量优先级高于`config.yaml`，CLI参数优先级最高：

- `CALL_CALLBACK_RELAY_URL`：覆写`relay.url`
- `CALL_CALLBACK_RELAY_TOKEN`：覆写`relay.token`
- `CALL_CALLBACK_RELAY_TOKEN_FILE`：覆写`relay.token_file`
- `CALL_CALLBACK_TIMEOUT_SECONDS`：覆写`relay.timeout_seconds`
- `CALL_CALLBACK_MAX_RETRIES`：覆写`relay.max_retries`
- `CALL_CALLBACK_RETRY_BASE_SECONDS`：覆写`relay.retry_base_seconds`
- `CALL_CALLBACK_CONVERSATION_ID`：覆写`callback.default_conversation_id`
- `CALL_CALLBACK_MAX_MESSAGE_CHARS`：覆写`callback.max_message_chars`
- `CALL_CALLBACK_CONFIG_DIR`：覆写配置目录
- `CALL_CALLBACK_LOG_DIR`：覆写临时日志目录
