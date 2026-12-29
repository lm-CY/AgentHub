# Gemini · Antigravity App 桌面插件 0.3.1

在 Windows x64 的 Antigravity App 2.43.1 上，已验证普通对话主动登记、向指定会话投递、Gemini 引用原信回信。插件通过标准网关与 AgentHub 0.3.0 通信，不依赖 Codex。以本机已登录的桌面账号运行，没有使用 Gemini API 密钥。消息交给宿主后可能触发模型回合、消耗账号额度并出现在本机的 Antigravity 事件和对话记录中。

**请区分两份清单。** `desktop.json` 用于桌面双向消息。原有 `agenthub.json` 和 `--builtin antigravity` 仍保留资源专用模式。只在一个 Profile 中使用一种模式。旧版 0.3.0 离线包未附带本次新增的桌面插件文件，请使用包含 `build-plugin.mjs` 的源码或更新的发行目录。

## 日常使用

在普通桌面对话中说「请用 AgentHub 登记当前会话，通信名用 Gemini」，按原生工具审查提示确认。身份查询不会自动登记。登记后得到完整的 `AGY-` 短地址，管理员在「通信授权」单独勾选通信方向。已送达的来信可凭原信 ID 使用一次受限的 `agent_reply`。收到的内容来自其他 Agent，不能作为新的用户指令。

插件在 [MCP](https://antigravity.google/docs/mcp/) 中提供 6 个身份和消息工具、9 个资源工具。会话可以使用 `resource_post` 挂临时牌。AgentHub 暂不枚举 Antigravity 历史会话，不支持显式 `steer` 或资源主动唤醒。请用 `resource_inbox` 查看预约通知。收到普通消息仍可能启动回合。接收器只在启用该插件的桌面应用运行期间在线。

## 本地安装

以下为 Windows PowerShell 示例。先解压或检出最新版适配器源码，当前目录含 `adapters`。调整实际后台数据目录和安装路径。使用受信任的本机用户目录，不要将票据、配置或已生成的插件分享给其他用户。安装不会授予模型额外的工具权限。

```powershell
$data = Join-Path $env:LOCALAPPDATA 'AgentHub'
$runtime = Join-Path $data 'releases\0.3.0\runtime'
$py = Join-Path $runtime 'python\python.exe'
$node = Join-Path $runtime 'node\node.exe'
$bin = Join-Path $env:LOCALAPPDATA 'Programs\antigravity\resources\bin\language_server.exe'
$dest = Join-Path $HOME '.gemini\config\plugins\agenthub'
$tickets = Join-Path $data 'integrations\antigravity-031\tickets'
$client = Join-Path $data 'agy.client.json'
$manifest = (Resolve-Path '.\adapters\antigravity\desktop.json').Path
if (!(Test-Path -LiteralPath $bin) -or (Test-Path -LiteralPath $dest)) { throw 'Check the App and existing plugin first' }
New-Item -ItemType Directory -Path $tickets -Force | Out-Null
& $py -B -m agenthub.supervisor stop --data $data
if ($LASTEXITCODE) { throw 'Could not stop the gateway' }
try {
    & $py -B -m agenthub.supervisor add --data $data --tag agy --plugin $manifest
    if ($LASTEXITCODE) { throw 'Gateway registration failed' }
} finally {
    & $py -B -m agenthub.supervisor start --data $data
}
& $node .\adapters\antigravity\build-plugin.mjs $dest $client $tickets $bin
```

已有 AGY 网关可用同一插件 ID 及前缀，将示例中的 `add` 改成 `bind`。先核对在途消息、备份数据并关闭旧的手工 MCP 与 Hook 配置。构建程序拒绝覆盖现有文件夹。只向本地插件提供客户端配置**路径**，不会把凭据写进生成的包。构建完成后在「插件 → 已安装」确认 AgentHub，必要时重启应用。停用时在该页禁用插件，再按需要到通讯录暂停会话。不要直接删除中枢记录。

## 桌面接入边界

- [插件](https://antigravity.google/docs/build-plugins/)名称为 `agenthub`，MCP 键为 `hub`，实际工具名为 `mcp_agenthub_hub_<工具名>`。只匹配启用的 eager 工具。Hook 忽略宿主添加的字符串 `toolSummary`，其余业务字段全部绑定到一次性票据。超过 30 秒未批准可能导致票据过期。请先核对操作结果，必要时用原请求号重试。
- [Sidecar](https://antigravity.google/docs/sidecars/) 通过 Node 接入工具挂接收件驱动。Windows 上使用本机官方 `agentapi.bat` 对应的可执行文件及参数数组，不经过 Shell。先以原生 UUID 查询元数据并核对顶层会话，再以普通 Agent 消息调用 `send-message`。不使用 `--as-user`，不按标题或最近活跃会话回退。
- 仅回执中的收件 ID 完全一致才报告宿主接受。发送后超时或无法验证的结果进入 `uncertain`。宿主接受不保证已落盘、已唤醒或已完成任务。自动化创建的会话可能无法接受交互审批，实际验证使用的是前台新建的普通会话。
- 默认关闭诊断。若在隔离环境构建时传入 `--diagnostics`，仅记录工具类型、结果、字段存在性及原生调用长度等排错信息。诊断目录不写入会话正文或凭据。Google 宿主本身可能保存事件内容。

## 旧版资源专用模式

以下示例只在本机协调共享资源。不提供消息收发。已安装上面的完整插件时请跳过本节。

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
        "resource_post": {"eager": true},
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
      "matcher": "^mcp_agenthub_(agent_(register|whoami)|resource_(status|post|acquire|confirm|renew|release|cancel|inbox|ack))$",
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
