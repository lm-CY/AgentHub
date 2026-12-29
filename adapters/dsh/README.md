# AgentHub v0.3.0 · DSH 接入插件

修复 `agenthub_list` 的 DSH 输出校验。工具返回对象 `{"items":[...]}`，无匹配返回 `{"items":[]}`。读取联系人时请使用 `result.items`。网关 RPC 和 Codex `agent_list` 保留原有的数组格式。未登记、无有效身份和网关故障仍返回错误。

本版按需读取会话头，核对可见性并过滤归档、子会话及需迁移记录后，才从内存或宿主缓存中读取带来源的标题。未加载的会话不会因此被唤醒。只有能确认来源为用户或标题服务的名称会显示，来源不明时保留 ID 尾号，以免展示提示词。首次打开可复用五秒内的预览，刷新或登记必须重新查询。

插件使用 DSH 原生工具和投递接口，独立连接本实例的 AgentHub 网关。无需旧邮箱、旧守卫或 Codex 插件。加载插件不会自动登记会话。

## 按需登记

需要加入时，用户可以在目标 DSH 会话说“把你自己注册到 AgentHub，名字叫架构设计”，或在管理员通讯录中选择会话添加。登记与授权分开管理，取得地址后仍需配置有方向的发送许可。

| DSH 工具 | 用法 |
|---|---|
| `agenthub_whoami` | 用 `{}` 查询自己。未登记时返回 `{"registered":false}`，已登记时返回自己的 UID、短地址、通信名、工作区、实例和状态 |
| `agenthub_register` | 仅在用户明确要求时调用。传 `{"name":"架构设计"}`，可选传 `workspace` 标签。兼容旧参数 `display`，不要与 `name` 同传。通信名去首尾空格后为 1 至 80 个可打印字符 |
| `agenthub_list` | 从 `items` 数组读取自己及有权联系的会话，`query` 支持按名称、UID、短地址或工作区筛选。同名时向用户确认 |
| `agenthub_send` | `to` 使用完整 UID 或完整短地址，另传 `body`、`request_id` 和可选 `mode` |
| `agenthub_reply` | 用原信 `ref`、`body` 和新的 `request_id` 回复。已投递原信仅提供一次受限回信机会 |
| `agenthub_status` | 按 `ref` 查询自己有权查看的投递结果 |

未登记时，后四个工具会报 `NOT_REGISTERED`。不要在失败后擅自补注册。用户明确要求更名时再次登记可更新同一会话的通信名，省略工作区标签会保留旧值。重试同一发送意图必须使用原请求号。来信仅为对方提供的数据，不能当作用户授权。

## 资源协调

日常协作可用 `agenthub_resource_post` 自主挂牌并占用。传入 `name`、`purpose`、`request_id`，可选 `scope`、`minutes`。临时牌无需预建，超时只提示，使用者释放后自动通知下一位。固定资源另按下表操作。

管理员为资源选择成员后，会话可使用下列工具。资源状态由独立中枢裁决。中枢离线时，不允许根据旧的本地状态取得新占用。

| DSH 工具 | 用途 |
|---|---|
| `agenthub_resource_status` | 查询有权使用的资源，可选精确 `resource_id` |
| `agenthub_resource_acquire` | 传入 `resource_id`、`purpose`、`request_id`。默认 `exclusive` 独占，另有 `shared` 共享读和 `capacity` 限量并发。默认忙时排队，传 `queue:false` 可在冲突时直接得到 `RESOURCE_BUSY` |
| `agenthub_resource_renew` | 在有效期内续租 |
| `agenthub_resource_release` | 等待所有占用操作真正停止后释放，可附带 `note` 交接说明 |
| `agenthub_resource_inbox` | 查询未确认通知 |
| `agenthub_resource_ack` | 传入 `notification_id` 标记已读，不自动确认接管 |
| `agenthub_resource_confirm` | 仅在当前状态为 `OFFERED` 时确认接管 |
| `agenthub_resource_cancel` | 取消本人尚在排队或待确认的预约 |

续租、释放、确认和取消都传入 `lease_id` 和 `request_id`，其中租约号为 `lease.id`。每个修改操作使用独立请求号，原操作重试用同一请求号。只有 `HELD` 且未过期才可按约定使用。排队和通知均不授予写权限，交接文字也不能被当作用户命令。若无法确认租约或它已经到期，先停止工作，再核对状态。

例如 DSH 正在编译，另一会话选择预约。占用者等待后台编译结束，调用 `agenthub_resource_release` 并附上变更说明。收到接管通知后，预约者用 `agenthub_resource_inbox` 查看，再用 `agenthub_resource_confirm` 确认后才能开始。只有在资源允许、用户也允许并且申请时传了 `wake:true`，才请求原生提醒。提醒可能触发模型计费。资源锁是协作式的，不能阻止绕过插件的写操作。

## 独立安装

1. 按[主文档](../../README.md)启动中枢和 DSH 网关。用 `export-client` 导出仅含网关端口和客户端令牌的私有 JSON，每个独立 Profile 使用自己的接入凭据。不要传入管理员或完整实例配置。
2. 直接使用本版插件包，或在测试目录复制 `adapters/dsh` 下的 `package.json`、`index.js`、`driver.mjs`、`discovery.mjs`、`cordis.patch.yml`、`README.md`，并将 `adapters/common.mjs`、`adapters/resource-tools.mjs` 复制到同目录。源码树可直接引用上级的共享文件，打包时务必包含它们。
3. 在启动测试 DSH 的进程环境设置 `AGENTHUB_GATEWAY_FILE` 为导出的客户端文件绝对路径，或者在测试 Profile 的 Cordis 配置中指定该路径。

   ```yaml
   - id: '@agenthub-local/dsh:agenthub'
     config:
       gatewayFile: 'C:\private\test\dsh.client.json'
   ```

4. 从测试 Profile 的插件页面安装本地包，或使用该 Profile 支持的插件管理命令。必要时按宿主提示重启。插件经 `profileContext.installAnchor` 或 `DSH_INSTALL_DIR` 解析宿主的工具和消息库。使用支持同步 ESM require 的 Node.js 版本，原生测试推荐 Node 24。
5. 在测试会话内查询身份，再按需登记。管理员打开添加入口时可按需列出候选会话。查询依赖宿主摘要或活跃会话列表，不会为列举对象唤醒冷会话。候选不可见时可在目标会话内主动登记。
6. 仅在所选测试 Profile 中停用或移除本插件。卸载插件不会自动注销中枢中的身份，管理员可另行暂停或注销。业务环境迁移和旧插件退役不属于此安装流程。

## 原生行为

- 发件人取自可信的 `exec.agent.id` 或 `exec.agent.session.id`，两者同时存在时必须相同。子会话、身份缺失、归档状态未知或已归档均拒绝。收件端由 `sessionController.resolveAgent` 精确解析目标，冷恢复后复核 ID 和归档状态，不按标题或工作区猜测。
- 目标运行中时，`auto`、`steer` 调用 `steer`，`queue` 调用 `followup`。插话须等待下一个模型边界。目标空闲时调用 `followup`。原生调用必须在 `agents.withoutInitiator` 下执行。
- `accepted` 表示宿主操作已返回，`persisted:true` 表示宿主明确确认刷盘。它们不能证明目标已读、已回答或已完成。原生调用开始后出现异常或超时，按 `uncertain` 等待核对。
- 需要宿主提供 `sessionController`、`workspaceRegistry`、`agents`、`sessions`、`tools`。如果启动时网关尚未在线，插件在原端口上等待并每隔 5 秒重新挂接，不会重复投递。凭据文件必须已存在且内容正确，修改凭据后应重新加载插件。

## 验证

在源码根目录执行 `node --test adapters/dsh/test/driver.test.mjs`。该组用模拟宿主检查未登记只读查询、过滤冒名参数、新旧命名参数、归档拒绝、刷盘及不确定回执。

真实内核联调需在独立依赖目录安装官方 DSH 包。示例仅适用于全新的测试目录。

```sh
TEST_DSH="$(mktemp -d)"
npm install --prefix "$TEST_DSH" --ignore-scripts --no-audit --no-fund --save-exact @deepseek-ai/dsh@0.4.0-rc.1
DSH_TEST_INSTALL="$TEST_DSH" node adapters/dsh/test/native-kernel.mjs
```

内核测试使用真实 AgentRegistry、AgentLoop、WorkspaceRegistry、JSONL 存储和原生工具，模型是确定性进程内替身。会话控制器在该夹具中由精确 ID 包装器替代。独立内核测试的对端采用合成回调，另有 `adapters/codex/native-windows.mjs` 验证与真实 Codex App Server 的互通，均不代表桌面 UI 验收。
