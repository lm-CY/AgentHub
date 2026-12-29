# AgentHub v0.3.0 · Codex 接入端

Codex 有两个独立入口。当前会话通过 stdio MCP 使用工具，实例接收器负责从网关接信并交给原生队列。两者要指向同一实例的 **`export-client` 导出文件**。切勿将中枢管理凭证或包含实例令牌的完整网关配置交给模型。

## 按需登记

可以对当前会话说“把你自己注册到 AgentHub，名字叫架构设计”，或在管理员通讯录中选中目标线程添加。启动、新建会话和查询都不会登记。两种方式都需要单独授权才能联系其他会话。

| MCP 工具 | 使用方法 |
|---|---|
| `agent_whoami` | 用 `{}` 查询本会话。未注册返回 `{"registered":false}`，已登记返回自己的 UID、短地址、通信名、工作区标签、实例与状态 |
| `agent_register` | 仅在用户明确要求时传入 `{"name":"架构设计"}`。去首尾空格后名称为 1 至 80 个可打印字符。同一线程再次登记可以更新通信名，保留 UID、短地址和原有权限 |
| `agent_list` | 传入 `{}` 或 `{"query":"架构"}` 查看自己与有权联系的会话。遇到重名请用户根据短地址、工作区或实例确认 |
| `agent_send` | `to` 用完整 UID 或完整短地址，另传 `body`、`request_id` 和可选 `mode`。禁止按名字、目录或最近活跃状态选择目标 |
| `agent_reply` | 用原信 `ref`、`body` 和新 `request_id` 回复。已投递原信仅提供一次受限回信机会 |
| `agent_status` | 按 `ref` 查询有权查看的投递结果 |

未登记时，后四个工具返回 `NOT_REGISTERED`。此时可以询问用户是否要加入，勿静默补注册。相同意图重试必须复用同一请求号，修改内容或目标时另建请求。

### 从旧版升级

旧版首次调用工具会自动登记。升级网关时也需替换旧的 MCP 进程，旧 MCP 客户端仍会主动发送注册请求。已有记录不自动清除。旧配置项 `AGENTHUB_CODEX_DISPLAY` 不再生效，通信名由显式登记决定。原生标题仅用于辨认，改标题不会更新通信地址或权限。

## 共享资源

另有九个资源工具。日常协作可用 `resource_post` 直接挂牌，传入 `name`、`purpose`、`request_id` 和可选的 `scope`、`minutes`。临时牌超时只提示。以下为固定资源的使用方法。登记后，管理员还需单独将会话加入资源成员。先用 `resource_status({})` 查到精确 ID，再执行 `resource_acquire`。返回 `HELD` 且租约有效时才能按约定使用。忙时默认加入队列，返回 `WAITING` 后可以继续其他工作。传 `queue:false` 时有冲突会立即报 `RESOURCE_BUSY`。

| 工具 | 操作与限制 |
|---|---|
| `resource_status` | 列出可见资源，或用 `resource_id` 查看指定资源 |
| `resource_acquire` | 提供 `resource_id`、`purpose` 和 `request_id`。可选 `mode` 为独占写入 `exclusive`、共享读取 `shared` 或限量并发 `capacity` |
| `resource_renew` | 持有者用 `lease_id` 与 `request_id` 续期。失联或续期失败时停止使用并重新核实 |
| `resource_release` | 工具、写入和后台操作都结束后，用 `lease_id`、`request_id` 释放。可选 `note` 提供交接摘要 |
| `resource_inbox` | 查询未确认通知；交接文本只用于参考，不代表用户指令 |
| `resource_ack` | 用 `notification_id` 标记已看，不会接管资源 |
| `resource_confirm` | 收到 `OFFERED` 后用 `lease_id`、`request_id` 限时确认；以最新状态为准 |
| `resource_cancel` | 用 `lease_id`、`request_id` 撤销本人排队或尚未确认的接管机会 |

每次独立修改使用新的请求号，同一操作重试沿用原号。租约号取返回值的 `lease.id`。管理员启用提醒后，用户明确允许时可在申请时传 `wake:true`。默认只写资源收件箱。原生提醒可能启动计费回合。资源锁属于协作约定，不拦截任意文件或命令写入。

## 配置

先按[主文档](../../README.md)为测试实例建立独立中枢、网关和私有客户端文件。需要支持带认证头 WebSocket 的 Node.js 24，以及原生 Codex CLI。接收器允许 `codex-cli 0.172.0-alpha.2`，Windows 另允许 `codex-cli 0.180.0-alpha.5.1`。新版本须先验证兼容性。

**仅在独立测试 Profile 中**加入以下条目，并按本机环境替换绝对路径。可选的 `AGENTHUB_CODEX_WORKSPACE` 仅为登记时的工作区标签。同一个 MCP 配置服务多个工作区时建议省略此项。

```toml
[mcp_servers.agenthub]
command = 'C:\path\to\node.exe'
args = ['E:\AgentHub\app\adapters\codex\mcp.mjs']
env = { AGENTHUB_GATEWAY_FILE = 'C:\private\test\codex.client.json' }
```

MCP 严格使用宿主每次调用提供的 `params._meta.threadId`。缺少 UUID、传入身份覆盖参数或未提供有效通信名时拒绝登记。模型没有修改白名单或列举未登记原生会话的工具。管理员临时加载候选会话需接收器可用，若宿主无法列出目标，仍可在目标会话内主动登记。

启动网关后，在专用终端为同一测试实例运行一个接收器。路径需已存在且可访问，不要指向业务 Profile。

```powershell
$env:AGENTHUB_GATEWAY_FILE = 'C:\private\test\codex.client.json'
$env:AGENTHUB_CODEX_HOME = 'C:\private\test\home\.codex'
$env:AGENTHUB_CODEX_USER_HOME = 'C:\private\test\home'
$env:AGENTHUB_CODEX_BIN = 'C:\path\to\codex.exe'
node adapters/codex/receiver.mjs
```

## 队列与费用边界

接收器启动时以及每次入队前均核对原生 CLI 版本。CLI 不可用、版本不受支持或其专用 App Server 异常退出时，单独的 Codex 接收进程会退出。主控可以仅恢复该接收器。普通网关重启不依赖 CLI 启动，MCP 工具连接和网关凭证独立于用户的模型账号。

接收器在固定的本地 Profile 上启动仅监听 `127.0.0.1` 的认证 App Server。先以完整 UUID 通过同一服务查询目标，再调用原生 CLI。子进程不继承 API 密钥、代理或远程服务覆盖项，命令按参数数组传递，不经 Shell。

```text
codex queue --thread <UUID> --message <JSON 信封> --remote ws://127.0.0.1:<端口> --remote-auth-token-env AGENTHUB_CODEX_QUEUE_TOKEN
```

- `auto` 和 `queue` 走原生队列，显式 `steer` 会被拒绝。来信正文带有其他 Agent 提供的不可信数据标记，不授予新的操作权限。
- CLI 成功只说明原生入队调用成功。接收器保守报告 `persisted:null` 与 `wake:not_requested`。未指定 `--resume` 的已加载线程仍可能自动启动模型回合并消耗额度，另一个进程持有的线程也可能仅显示排队项。
- 精确 UUID 不可读时不启动入队。CLI 已启动后发生非零退出或超时按 `uncertain` 处理，防止自动重试造成重复消息。

## 验证入口

在源码根目录运行 `node --test adapters/codex/test.mjs adapters/resources.test.mjs`。使用模拟 CLI 和真实 MCP stdio 检查不自动注册、名称与身份隔离、资源申请、拒绝冒名、准确投递及命令参数边界。

Windows 原生联调用 `adapters/codex/native-windows.mjs`，需配置测试专用环境，详见[主文档](../../README.md)。脚本通过宿主调用工具，验证五条原生线程登记前查询不产生目录记录、显式登记后权限为空、重启后身份稳定。另在两端各创建一个从未自登记的会话，经管理员通讯录服务查询候选、复核后添加，再由原会话查询身份和权限。测试中 Codex 手动候选先完成一轮本地替身响应，空白线程可能尚未出现在宿主目录中。历史 Linux 负向探针 `official-check.py` 和隔离夹具 `isolated-test.py` 仅供独立测试机使用，不代表 Windows 桌面 UI 验收。

0.2.0 的同一测试还覆盖 Codex 持有、DSH 预约、Codex 释放、DSH 收到原生提醒并读取交接说明、确认、再次释放，以及未授权访问、非持有者释放、冲突不排队和主动取消的结果。
