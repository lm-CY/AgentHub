# AgentHub V0.1 云端验收记录

**结论：本机通信核心可供隔离试点；尚不能宣布 Windows 双桌面原生验收通过。**
真实 DSH 内核的收发、原生入队/插话及持久化路径已验证。真实 Codex app-server 能认证并拒绝错误目标，但是此云环境没能创建两条新的真实 Codex 会话，不能把「正向双向投递真实成功」或「Windows 上可用」标成通过。

日期：2026-12-29（东京）；执行环境：Debian 13 x86-64、Python 3.12.16、Node.js 24.24.0。所有角色和消息是合成数据，使用独立临时目录。没有调用付费模型，没有迁移/写入 CY 生产环境、没有申请用户 API key、没有给回旋镖等真实会话发测试消息。

## 云端复测

| 路径 | 最终结果 | 证据与边界 |
|---|---|---|
| Python 核心与 SQLite | **16/16** | 真实 SQLite WAL/FULL 事务；权限、短码碰撞、退役墓碑、引用一次性回复、同键异内容、过期与旧连接 fencing、领取/开始调用两个崩溃窗口、单目标 FIFO、未知不重发、容量与到期清理。 |
| 实例网关 | **14/14** | 真本地实例状态库；直达不落中央正文、断线有效期、撤权再授权、同键在直达和跨实例之间再用的冲突、不同目标并行。单元测试中的中央/宿主回调受控。 |
| 跨进程 HTTP 场景 | **3/3** | 真实中央 + 3 个真实网关、真实启停及持久化；DSH/Codex 回调为受控假驱动。11 个身份（第一组 DSH、Codex 各 5，另一个 Codex 实例复用原生 ID）；同名同目录、改名、分叉权限隔离、精确回复、四种通信方向、关闭中央时本地直达、两个方向真实断线留言和恢复、重启、阻塞单目标而另一个目标先完成、权限两次变更不复活旧回信。不是 11 个真实桌面进程或 11 次模型调用。|
| 离线迁移预检 | **13/13** | 对虚构、脱敏的权限/映射清单检查；未映射或歧义、提权差异、遗漏待核对项均报告，绝不按名称合并、自动授予或实迁旧数据。 |
| 两种原生适配器的 Node 测试 | **8/8** | DSH 7 项；Codex 1 组（含双向精确 UUID、同名同目录、第三者不收、MCP stdio 注册/身份来源、拒绝替冒）。这组使用可观测的模拟 CLI/宿主。 |
| **真实 DSH 内核**（官方 npm `@deepseek-ai/dsh@0.4.0-rc.1`） | **实测通过** | 真实 AgentRegistry、AgentLoop、SessionStore/JSONL、ToolsService、LlmRuntime、插件 `apply` 和原生 defineTool 工具。空闲 followup、运行中 steer/queue、flush、按原生 UUID 冷恢复，以及「真 DSH 工具 → 真中枢/网关 → 模拟 Codex 驱动 → 回信到原生 DSH 会话」成功。同一套测试在最终网关版本重新安装并复跑通过；每次 6 个确定性的进程内模型替身响应，不经互联网推理。完整 Desktop 的会话控制器、工作区/归档视图用最小替身对接真实内核。 |
| **真实 Codex CLI**（官方 0.172.0-alpha.2） | **部分实测通过** | 官方 stdio app-server 握手、专用回环 WebSocket 认证、错误令牌与缺失 UUID 拒绝；实际接收器查不到精确 UUID 时回 `not_sent / persisted:false / wake:not_requested`；官方显式指定 endpoint 的 `queue --thread ...` 对不存在的 UUID 退出 1。不得据此推导真实已有线程正向入队成功。 |
| Windows Desktop 与生产迁移 | **未运行** | Windows 客户端传给 MCP 的 `_meta.threadId`、真实两条线程入队及回信、目标队列独立持久化证明、Windows 进程/路径/ACL、两个桌面 UI 的行为，仍必须实机验证。无生产授权变更，无自动上线。 |

本次最终完整 Python 回归：`Ran 46 tests ... OK`（16 + 14 + 3 + 13）；Node `tests 8, pass 8, fail 0`。官方内核/CLI 实验另列，不凑进单测数字。

## Codex 为何没有判「全绿」

通过正式接口在新建、空白的测试 Profile 发起不含模型回合的 `thread/start` 时，当前云系统在装载工作目录规则阶段报错，未创建线程。分别观测到 `Broken pipe (os error 32)` 以及私有临时环境中的 `bwrap: loopback: Failed to create NETLINK_ROUTE socket: Operation not permitted`。仅 `initialize` 成功，或负面用例成功，都不证明正向队列可用。没有更改安全策略、伪造 Codex 内部数据库、借用生产会话或启用真实推理来绕开阻塞。

当前接收端按已验证命令行参数及版本保守实现：绑定独立 Profile 与专用认证回环 app-server，先用完整 UUID 查目标，再调用 `queue`，不使用标题或「最近一个」，不默认 `--resume`。即便 CLI 报成功，单凭退出码也不会把 `persisted` 或 `wake` 记成 true。支持范围与独立验证脚本见 [Codex README](adapters/codex/README.md)。

## 可复现命令

从项目根目录执行：

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
node --test adapters/codex/test.mjs adapters/dsh/test/driver.test.mjs
python3 -B adapters/codex/official-check.py --start
```

最后一项为 Linux 官方 CLI 能力探针，要求相同版本的官方 CLI 和 Node 在 PATH，或显式指定 `CODEX_TEST_BIN`、`TEST_NODE`。它在空 Profile 验证**负面用例**，额外输出 `thread/start` 的真实状态，不以负面用例通过冒充正向投递。

真实 DSH 内核测试需要先下载它的官方公开包（不是安装到真实 DSH）。Linux 示例：

```sh
TEST_DSH="$(mktemp -d)"
npm install --prefix "$TEST_DSH" --ignore-scripts --no-audit --no-fund --save-exact @deepseek-ai/dsh@0.4.0-rc.1
DSH_TEST_INSTALL="$TEST_DSH" node adapters/dsh/test/native-kernel.mjs
```

该测试会自行清理临时合成会话；独立 npm 安装目录可按需保留/清理。单元/黑盒主测试不需 npm 安装，无外部模型依赖。

## Windows 放行条件

有明确许可后再做，不要先改用户现有 Profile。建议只用两个新的测试 Profile 與无业务内容的线程：

1. 官方 Windows 版 CLI 能在所选接入端启动，读取正确 Profile；验证真实 MCP 请求中确有可信 `_meta.threadId`。没有就拒绝，不能按标题猜测。
2. 同目录、同名两条 Codex 会话 A/B 各发一条带不同随机标记的消息；独立观察 B 只收 A 的、A 只收 B 的，第三条未授权会话 C 一条也没有。分别记录队列接受、是否落盘与是否实际唤醒，而非仅靠工具自报。
3. 在测试 DSH Desktop 真实加载插件，区分空闲、运行中、冷会话与已归档；核实接入端确实从用户的实际生成版本获得原生身份，并尝试重启应用复核内容。
4. 只关闭 DSH 测试实例，验证其他 Codex 测试实例内仍可直投且可给 DSH 留言；恢复后原信/一次回信精确匹配。然后两边对调。若 Windows 原生投递机制尚不支持，明确保留为未实现/不支持，绝不建议生产切换。
5. 核对旧守卫的有向允许、协调者、管理员和一次回信差异；生产开通每一对、迁移或退役另行授权。未知回执先人工对账，只切一对，一个消息始终只有一个投递入口。

