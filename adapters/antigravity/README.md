# Antigravity 资源接入示例（实验性）

此示例在本机协调共享资源，不需要 Codex。**已验证合成 PreToolUse 事件与真实 stdio MCP 的票据传递，尚未在 Antigravity 客户端实测。** 不会自动安装，不提供会话枚举、原生消息投递或自动唤醒。若版本或配置不满足下文条件，工具会拒绝请求。

## 工作方式

依据 [Google Antigravity Hooks](https://antigravity.google/docs/hooks/) 和 [MCP 配置](https://antigravity.google/docs/mcp/)，原生 PreToolUse 钩子可获得 `conversationId`、`rootConversationId` 和 `toolCall`，并用 `overwrite` 在执行前更新参数。此实现只匹配服务器名为 `agenthub` 的 eager 工具。它不假定 MCP 会透传这些宿主字段。

- 仅当两种会话 ID 都存在、相同且符合 UUID 形式，才为该顶层会话生成一张随机 256 位票据。票据绑定确切工具名与其输入摘要，有效期 30 秒。模型不填写 `agenthub_ticket`。不保存正文、原始参数、用户提示或历史。
- MCP 通过原子重命名领取票据，成功或校验失败后均销毁已领取的票据。未领取的过期票据在下次有效请求时清扫。无票、已过期、复用、参数被改、缺少钩子或脚本超时均不能以回退身份操作。
- 钩子不覆盖权限策略，不返回自动批准，不修改其他服务器或默认的 `call_mcp_tool`。如果用户确认耗时超过 30 秒，需要重新发起调用；同一业务意图重试用原请求号。
- 该机制防止误填和跨会话串用，并非强身份认证。共享票据目录、脚本和网关凭证依赖同一受信系统用户。拥有读写该目录或任意启动钩子进程能力的程序可以冒用身份。不要给不可信工作区启用。

## 可选配置

1. 参考[通用 MCP 的安装说明](../generic/README.md)，为这个宿主单独创建 `--tag agy --builtin antigravity --name Antigravity --prefix AGY`。准备一个空的专用票据目录，例如 `C:\AgentHubPrivate\agy-tickets`。Windows 需保证目录 ACL 仅受信用户可读写，避开公共或同步目录。Unix 目录权限应为 0700。每个 Profile 单独建目录，不能共享。
2. 下例用 `C:\AgentHubBundle` 代表当前安装版本目录，用 `C:\AgentHubPrivate` 代表私有状态目录。把两者替换为真实绝对路径，保持同一客户端和票据目录。命令路径含空格时按宿主的 shell 规则加引号。
3. 在可信测试工作区，按所用客户端的说明把以下服务器条目合并到 `mcp_config.json` 的 `mcpServers` 中。保留原有配置。

```json
{
  "mcpServers": {
    "agenthub": {
      "command": "C:\\AgentHubBundle\\runtime\\node\\node.exe",
      "args": ["C:\\AgentHubBundle\\app\\adapters\\antigravity\\mcp.mjs"],
      "env": {
        "AGENTHUB_GATEWAY_FILE": "C:\\AgentHubPrivate\\agy.client.json",
        "AGENTHUB_TICKET_DIR": "C:\\AgentHubPrivate\\agy-tickets"
      },
      "tools": {
        "agent_whoami": {"eager": true},
        "agent_register": {"eager": true},
        "resource_status": {"eager": true},
        "resource_acquire": {"eager": true},
        "resource_confirm": {"eager": true},
        "resource_renew": {"eager": true},
        "resource_release": {"eager": true},
        "resource_cancel": {"eager": true},
        "resource_inbox": {"eager": true},
        "resource_ack": {"eager": true}
      }
    }
  }
}
```

4. 在受信任的同一作用范围内，把下列条目合并到原生 `hooks.json`。这是 Windows 示例，使用 Antigravity 自身的钩子格式。

```json
{
  "agenthub-resource-identity": {
    "PreToolUse": [{
      "matcher": "^mcp_agenthub_(agent_(register|whoami)|resource_(status|acquire|confirm|renew|release|cancel|inbox|ack))$",
      "hooks": [{
        "type": "command",
        "command": "C:\\AgentHubBundle\\runtime\\node\\node.exe C:\\AgentHubBundle\\app\\adapters\\antigravity\\hook.mjs C:\\AgentHubPrivate\\agy-tickets",
        "timeout": 5
      }]
    }]
  }
}
```

## 试验验收

仅在技术验证用会话中测试。先调用 `agent_whoami`，不得自行注册。停用钩子后应拒绝同一工具。重新启用，再检查两个顶层会话的登记身份互不相同、子会话不允许登记。若 eager 工具名不符、宿主没有传 `rootConversationId`、或 `overwrite` 未抵达 MCP，停止使用这个示例。不要用编造的 ID 修补。

资源使用需管理员另行授权，具体参数见[工具说明](../codex/README.md#共享资源)。只通过 `resource_inbox` 主动取通知，使用默认的 `wake:false`。本地合成校验可在源码根目录执行 `node --test adapters/resources.test.mjs`，不会连接真实宿主。
