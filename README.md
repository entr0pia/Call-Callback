# Call-Callback

轻量级`stdio` MCP回调桥接服务，让**外部智能体**（OpenCode、Claude Code、Codex或另一个Antigravity）在完成任务或遇到疑问时，主动查询Antigravity近期会话并将结果异步回传唤醒原会话。

## 整体工作原理

![Call-Callback 工作原理](docs/architecture.png)

---

## 前置准备

- 已安装[`uv`](https://docs.astral.sh/uv/)（提供`uvx`命令，Python 3.11+）
- 已安装并打开**Antigravity桌面端**

---

## 快速配置（复制下面两段提示词即可）

### 1. 发给Antigravity的提示词（安装Sidecar）

在Antigravity桌面端发送以下提示词（若不在当前仓库内，把`<公开仓库地址>`换成你的GitHub/Git仓库URL）：

```text
请参照 <公开仓库地址> 中的 docs/sidecar.md，帮我在本地安装并启用名为 `external-relay` 的 Antigravity 全局 Sidecar。完成后确认 `http://127.0.0.1:18765/health` 正常，并确认侧边栏 Automations 中的 External Agent Relay 开关已开启。
```

### 2. 发给从智能体的提示词（配置MCP服务）

发给你要接入的外部智能体（如OpenCode、Claude Code、Codex），或另一个Antigravity实例：

```text
请帮我安装并配置名为 `call-callback` 的本地 stdio MCP 服务，使用 `uvx Call-Callback` 启动（无需手工配置鉴权 Token）。配置完成后调用 `list_conversations` 验证是否已能获取本地 Antigravity 会话列表。
```

> 若配置对象是另一个Antigravity实例，写入配置后重启一次Antigravity App即可生效。

---

## MCP工具说明

- **`list_conversations(limit=20, run_state="")`**：获取近期Antigravity会话列表（按更新时间降序），支持按`RUN_STATE_RUNNING`或`RUN_STATE_IDLE`筛选。
- **`chat(message, conversation_id="", sender="", session_id="", kind="reply")`**：向指定Antigravity会话投递回调消息并通过`--as-user`唤醒原会话；`conversation_id`留空时自动绑定唯一运行中会话；传入`sender`与`session_id`便于Antigravity醒来后继续对原外部会话追加对话。

## 配合工作流派发示例

当Antigravity通过命令行向外部智能体派发任务时，可在Prompt末尾附带一句约定：

```text
完成任务或遇到疑问时，请调用 `call-callback` 的 `chat` 工具向 Antigravity 会话 `<conversation_id>` 发消息（可先用 `list_conversations` 核对），并带上你的 `session_id` 方便我后续追加对话。
```

## 配置与日志

### 1. 查看解析路径

```powershell
uvx Call-Callback paths
```

- **配置文件（`config.yaml`）**：首次运行自动按模板生成，位于系统标准用户配置目录：
  - Windows：`%LOCALAPPDATA%\Call-Callback\config.yaml`
  - macOS：`~/Library/Application Support/Call-Callback/config.yaml`
  - Linux：`~/.config/call-callback/config.yaml`
- **审计日志**：按日期写入系统临时目录`call-callback/logs/call-callback-YYYY-MM-DD.log`（JSONL格式），随操作系统临时目录机制自动清理。

### 2. `config.yaml`配置说明

默认模板内容如下（一般场景无需手动修改）：

```yaml
relay:
  url: "http://127.0.0.1:18765"
  # 留空时自动从 /health 的 tokenFile 或默认 Sidecar 路径读取并在 401 时刷新
  token: ""
  token_file: ""
  timeout_seconds: 10.0
  max_retries: 3
  retry_base_seconds: 0.5

callback:
  default_conversation_id: "auto"
  max_message_chars: 4000
```

| 配置项 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `relay.url` | `string` | `"http://127.0.0.1:18765"` | `external-relay` Sidecar的HTTP地址（回环地址默认绕过系统代理） |
| `relay.token` | `string` | `""` | 静态Bearer Token；留空则启用自动发现与`401`自动刷新 |
| `relay.token_file` | `string` | `""` | 手动指定Token文件路径；留空时通过`/health`探测或回退到`~/.gemini/antigravity/sidecar_data/external-relay/data/relay-token.txt` |
| `relay.timeout_seconds` | `float` | `10.0` | 单次HTTP请求超时秒数（`> 0`） |
| `relay.max_retries` | `int` | `3` | 网络错误、`429`或`5xx`响应时的最大重试次数（`>= 0`） |
| `relay.retry_base_seconds` | `float` | `0.5` | 指数退避重试的基础间隔秒数（`> 0`） |
| `callback.default_conversation_id` | `string` | `"auto"` | 调用`chat`未传`conversation_id`时的默认值；`"auto"`会绑定唯一`RUN_STATE_RUNNING`会话 |
| `callback.max_message_chars` | `int` | `4000` | 回调消息正文最大字符数（`>= 100`），超出自动截断 |

### 3. 环境变量覆写（优先级高于`config.yaml`）

- `CALL_CALLBACK_RELAY_URL`：覆写`relay.url`
- `CALL_CALLBACK_RELAY_TOKEN`：覆写`relay.token`
- `CALL_CALLBACK_RELAY_TOKEN_FILE`：覆写`relay.token_file`
- `CALL_CALLBACK_CONVERSATION_ID`：覆写`callback.default_conversation_id`
- `CALL_CALLBACK_CONFIG_DIR` / `CALL_CALLBACK_LOG_DIR`：覆写配置目录或临时日志目录（优先级：CLI参数 > 环境变量 > 默认目录）
