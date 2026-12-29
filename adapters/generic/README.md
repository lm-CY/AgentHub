# 可信宿主的资源 MCP

这个可选入口用于能在每次 MCP 工具调用的 `params._meta` 中提供可信、稳定、逐会话标识的宿主。只需 AgentHub 的本机后台、该宿主的独立网关和内置 Node。无需 Codex、DSH 或另一个模型账号。

## 使用条件

1. 操作员为该 Profile 建立独立实例及其客户端文件。不要复用其他宿主或 Profile 的凭证。Windows 已安装版可在服务暂停并退出后用内置 Python 执行下列命令，路径替换成自己的安装位置。完成后再启动后台。

   ```powershell
   $homePath = Join-Path $env:LOCALAPPDATA 'AgentHub'
   $bundle = Join-Path $homePath 'releases\0.3.0'
   & "$bundle\runtime\python\python.exe" -B -m agenthub.supervisor add --data $homePath --tag other --builtin generic --name 'Other local' --prefix OTH
   ```

2. 仅把 `other.client.json` 传给 MCP，不能传 `other.gateway.json` 或 `admin.json`。启动命令可用安装目录的 `runtime/node/node.exe`，唯一参数为 `app/adapters/generic/mcp.mjs` 的绝对路径。使用全新实例的客户端文件绝对路径配置 `AGENTHUB_GATEWAY_FILE`。

3. 默认读 `_meta["io.agenthub/nativeSessionId"]`。也可显式指定 `AGENTHUB_NATIVE_META_FIELD` 为 `threadId`、`conversationId` 或 `sessionId`。只能选其中一个。宿主必须保证这个字段来自当前顶层原生会话、跨重启稳定，没有让模型自填或覆盖的入口。传输层连接 ID、请求 ID、工作目录、命令行传入的常量都不合适。缺少此能力时不要启用此入口。

4. 先测试两条无业务内容的新会话，分别调用 `agent_whoami`，经用户明确同意再调用 `agent_register`。同名不同会话必须得到不同的 UID。重启后查到的 UID 应稳定。管理员从资源看板把目标加入成员，才能开始协调使用。

仅提供登记、查询自身身份和九项 `resource_*` 操作。资源工具参数详见[工具说明](../codex/README.md#共享资源)。通过 `resource_inbox` 主动查收，不要启用 `wake`。未实现消息收发、后台会话发现或原生唤醒。私有客户端配置仅可供受信用户使用，同一个系统用户下拥有任意代码执行权的进程不能靠此工具强隔离。

若宿主只能向钩子提供身份，可参考 [Antigravity 试验接入](../antigravity/README.md)。不要假定钩子字段会自动传入 MCP。
