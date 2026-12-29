# V0.1 迁移、预检与回退（离线）

**本工具不会读取旧插件配置或 AgentHub 数据库，不会授予权限，不会生成可执行授权命令，不会把旧消息导入或重新投递。** 仅比较操作员手工整理的、已脱敏的 JSON。示例均为虚构，不代表任何现有 DSH/Codex 会话。

## 输入与预检

从仓库根目录运行（Python 3.9+，标准库）：

```sh
python tools/migration.py examples/migration-match.json
python tools/migration.py examples/migration-blocked.json
```

退出码：0 = 清单中的身份、方向授权、回复机制匹配且声明无待处理消息；1 = 存在差异或待人工核对事项；2 = 无效/不可读清单。**0 不证明实际配置或投递状态正确，不是自动上线许可。** 老系统资料不齐全时不要填写猜测值，不要用空数组掩盖未知状态。

### Schema 1

顶层必须精确包含：

| 字段 | 类型/说明 |
|---|---|
| `schema_version` | 整数 1 |
| `old` / `proposed` | 下述 inventory 对象；分别是真实旧系统授权快照、拟议新系统授权快照 |
| `mapping` | 显式身份映射数组，每项仅有 `old_ref`、`uid` |
| `outstanding` | 待处理/投递状态不确定的旧消息清单，每项仅有 `message_ref`、`source`、`target`、`state` |

每个 inventory 必须包含：
- `sessions`：数组。每项仅有 `ref`（旧系统用操作员生成的唯一引用，新系统用规范小写 `ah:<uuid>`）、`kind`（`dsh`/ `codex`）、`instance`（稳定的宿主或安装实例 ID）、`native_id`（实际稳定会话 ID）、`roles`（旧系统中显式的会话级角色集合：`manager`、`coordinator`；无角色时填空数组）。V0.1 **没有通用 manager/coordinator 会话角色**，新系统此字段必须为空；管理员权限独立控制，不映射到会话角色、不写入清单。
- `grants`：数组。每项仅有 `source`、`target`（该 inventory 自己的 ref）、`operations`（非空数组，可填 `send`；只有旧清单采用 `legacy_explicit_or_other` 回复机制时可填 `reply` 表示独立的旧回复授权）。每个有序对只能出现一次，不允许自授权。若 A→B 可发起，不代表 B→A 也可以发起。
- `reply_policy`：`none`、`single_use_delivered` 或 `legacy_explicit_or_other`。新系统必须为 `single_use_delivered`，代表同一条原始已投递消息、原始方向与精确 UID 绑定的一次性回复机会；原始方向被撤销或身份归档等情形不能继续回复。旧系统若策略无法按清单准确表达，不要凭感觉填写 `single_use_delivered`；按 `legacy_explicit_or_other` 记录能核实的独立权限，并人工审查未能表示的差异。

`mapping` 中的 `old_ref` 必须存在于 old，`uid` 必须存在于 proposed；二者的 `kind`、`instance`、`native_id` 必须完全一致，且一对一映射。同名标题、昵称、模糊别名、进程 PID、最近活跃会话均不能作为 native_id。**旧别名一对多或不明确时先从实际安装实例和真实会话 ID 重新辨认，不可猜测。** 两个会话使用相同标题也不能合并。

`outstanding.state` 仅接受 `pending`（未确认投递）、`in_flight`（投递正在执行或仍有在途可能）、`uncertain`（是否到达未知）。源、目标是旧 ref；未知引用可用明确的脱敏引用保留为 blocker，不得填入猜测的 UID。孤儿消息、未知投递结果均必须核对，不能丢弃。

所有 ID/引用均为不含空格的 ASCII 标识符（字母数字开头，允许 `._:@/+-`，最长 256 字符），应在同一份清单中一致脱敏；脱敏必须保留唯一性和相等关系，不能把几个 native ID 换成同一占位符。严禁放入密钥、数据库路径、消息内容、标题、访问令牌、凭据或其他不必要个人信息。仅从受信操作员的已知证据构建清单；不自动解析任何旧版格式或推断实际 ACL。

### 如何阅读结果

- `retained_authorized_operations`：映射后两边均明确列出的有序授权。
- `removed_authorized_operations` / `added_authorized_operations_REVIEW_ONLY`：拟删/拟增的有序操作。后者只供审核，不是允许未来执行的清单。
- `reply_differences`：回复机制及显式回复授权差异。旧独立 reply 授权不等于新反向 send，旧 reply 令牌也不能移植为新的回复令牌。即使两种回复机制相同，旧的已投递消息及其尚未使用的回复机会仍须人工盘点。
- `role_changes_REVIEW_ONLY`：显式角色变化。旧 DSH coordinator 的路由或代投递权不能批量转换为到所有 Codex 会话的 send，亦不可授予管理员权限。
- `unmapped_*`：未完整映射身份或授权。不可为此默认放宽 ACL。
- `outstanding_RECONCILE_ONLY`：每项都要人工核对；不会输出重试命令。即便已映射到新 UID，也不能据此重放消息。

## 上线步骤（逐有序对，操作员执行）

1. **备份基线**：在授权的维护窗口内记录旧路由配置、明确的旧授权对、插件版本、已知会话稳定 ID、待处理与投递中消息和最终状态。备份到受保护的本地位置，不导入 AgentHub，不把真实备份当示例。单独保存批准记录与回退步骤。
2. **冻结新旧入口**：暂停旧发送入口和 worker 并确认没有新的入队入口；不要仅关闭 UI。新 AgentHub 用 `python -m agenthub.admin pause --root DIR` 暂停。确认已有投递调用已结束（暂停不是外部已发请求的撤回）；停止接收新生产请求。管理员使用自己的授权环境。不要启动两套路由消费同一队列。
3. **对账**：检查旧 pending、in-flight、uncertain 与未用的旧回复机会；检查新端 `python -m agenthub.admin audit --help` 所示用法和状态记录。核实每条消息的原始方向、消息 ID、发送端队列和接收端落地记录。已投递的绝不重发；已确认未投递的需要操作员单独批准后重新发送；不明的继续标为不确定并暂停其相关有序对。不得从“超时”或“找不到回执”推断未投递。新端不明结果通过 `python -m agenthub.admin reconcile --help` 核对其实际维护接口，并按证据手动处理；不要自动重试。不确定状态无法排除重复投递，不能直接切换该对。
4. **构建清单和审查**：先为新系统独立、明确注册真实 UID（不靠标题）；保持无默认授权。依据实际快照填写旧/拟议 inventory，再运行离线工具。逐一审定所有差异。属于 V0.1 功能差异的项目须人工接受、记录和重新设计，不可篡改旧快照骗过退出码。所有关联不明消息、身份、权限均须解决后才切换该对。
5. **单对切换**：选择一对已审查 A→B，禁用该旧方向及其回调/回复入口（确保旧 worker 不会偷跑）；旧配置仍保留用于回退。只有上一步确认的新方向使用显式 `allow`，其他方向保持拒绝；先用 `python -m agenthub.admin allow --help` 确认实际参数。用独立测试消息 ID 验证正常投递、未授权方向拒绝、回复绑定与重复回复拒绝；不使用生产待发消息作联通测试。若恢复新网关（`python -m agenthub.admin resume --root DIR`），确保没有未经审查的其他方向可以开始发送。逐个审定后再开放生产流量。记录每个对的唯一现行路由，避免将 reply 当作反向独立 start 权限。
6. **验证与观察**：核对双方身份、实际 ACL、投递和审计记录，无异常才推进下一有序对。持续记录新旧消息 ID 的来源和归属。不要批量开启 coordinator 全域投递。

## 回退

出现身份不符、越权、错误投递或不确定结果时：先冻结新流量，用 `pause --root DIR` 暂停 AgentHub，新生产请求也须在入口暂停。等待/核对在途调用；保留审计和落地证据，不能通过删除状态、重置数据库、覆盖备份制造“未发送”。停止该新方向，用 `python -m agenthub.admin revoke --help` 确认撤销参数，并复核已归档/禁用的会话及权限（`python -m agenthub.admin session-state --help`）。

确认旧消费者不会读新状态且新方向不再处理该有序对后，**只恢复该已核对的旧方向原有权限和路由**，不要批量恢复旧配置覆盖其它已切换的对。两端已投递的消息记为完成，不明的保留暂停，只有有证据未投递且操作员单独批准的消息可以重新发起；不要重放旧回复令牌或重复投递整批待处理消息。若无可靠证据，宁可将该对留在暂停状态。检查双方状态、拒绝测试、唯一消费者并登记回退结果后再开放流量。

以上均为 V0.1 操作员流程，不包含实际旧环境迁移、新版功能或自动回退；未测试真实 DSH/Codex 配置与投递。
