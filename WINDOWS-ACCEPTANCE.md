# AgentHub v0.1 Windows 隔离验收与交接

2026-12-29 · Windows NT 10.0.26300.0 · 本地候选版 winlab.1

**结论：隔离通信链路通过，暂不切换生产。** 已在 Windows 复现原云端缺失的 Codex 正向投递，用真实 Codex CLI / App Server、真实 DSH 内核与新插件跑通同实例直达、跨实例离线留言及原信回复。两款 Desktop 图形应用的加载、提示和唤醒仍待验证。

**部署前最重要的发现**是同一条 queue 命令可以有两种后续行为。在持有目标的同一 App Server 内，已加载的空闲线程自动开始了回合。换成单独接收进程后，拥有原线程的进程看到了排队项，本次观察窗口内尚未开始处理，测试显式调用了队列启动接口。不要将 `wake:not_requested` 理解为禁止执行，也不要将 `delivered` 理解为已经执行。换成业务模型后，自动开始回合可能消耗额度。

## 1. 交付及隔离边界

- 输入包 `AgentHub-v0.1.0-cloud.zip` 共 94,231 字节，SHA-256 为 `eaac373e09f7801a1fe16740b6409958599d9cd48b621cb98c278b151f68e4fb`。原包哈希和其中 35 项源码清单均与交付一致，原包、[云端记录](ACCEPTANCE.md)保留。
- 本轮使用 Python 3.12.14、SQLite 3.53.1、Node 24.22.3、Windows 配套 Codex CLI 0.180.0-alpha.5.1 和独立安装的官方 `@deepseek-ai/dsh@0.4.0-rc.1`。DSH 测试依赖独立安装并关闭安装脚本。版本不等于用户目前使用的 Desktop 内核版本保证。
- 只向新建的本机测试中枢、两个网关和本机测试宿主传递合成消息。新建独立 HOME、CODEX_HOME、DSH 会话存储和工作目录，使用随机回环端口和临时凭证。最终原生联调的临时根目录限制为当前用户及 SYSTEM，结束后确认目录为空。
- Windows 沙箱内 Codex 创建线程可用，但创建 MCP 子进程报 OS error 5。经本机执行审批在隔离 Profile 复跑。Codex 只接本地确定性 Responses 服务，DSH 只接进程内模型替身。未调用付费模型，未借用现有账号、会话和真实 API 密钥。
- 未修改生产 DSH、Codex 配置、旧权限、旧消息、开机启动项。未给业务对象发送测试信。没有读写 Codex 私有数据库来制造或验证结果。
- 本轮功能程序仍沿用交付包的 Python 中枢、每实例 Python 网关、Node 接入端。早期规划中 Go 单文件程序和完整标准网关没有在本轮实现。

## 2. 证据与判定

| 验收项 | 结果 | 证据与限制 |
|---|---|---|
| Python 回归 | 48/48 | [原始日志](evidence/python-final.txt)。核心 16、网关 16、跨进程 3、迁移预检 13。包含真中枢和三个网关、11 个合成身份的黑盒场景，此组使用模拟宿主回调 |
| Node 适配器 | 8/8 | [原始日志](evidence/node-win.txt)。DSH 7 项和 Codex 1 组，覆盖非法身份、目标错配、归档、超时及模拟 CLI 参数 |
| DSH 官方内核 | 通过 | [原始日志](evidence/dsh-win.txt)。真实 AgentRegistry、AgentLoop、JSONL、ToolsService、WorkspaceRegistry 和插件入口。空闲 followup、运行中 steer / queue、刷盘、冷恢复、归档拦截与解档。独立内核用例中的 Codex 对端为模拟回调 |
| 双端原生联调 | 通过，限 CLI 和内核 | [逐事件记录](evidence/native-win.txt)和[联调源文件](adapters/codex/native-windows.mjs)。五个同目录同名 Codex 线程和五个同显示名 DSH 内核会话同时登记，十个 UID 互异。验证了选定路由及旁观会话，没有遍历所有两两组合 |
| Codex 发件身份 | 通过，限 App Server | 由宿主 `mcpServer/tool/call` 调用本包 stdio MCP，测试端不传 `_meta`。五个登记身份逐一匹配 `thread/start` 的 UUID。错误认证和不存在的精确 UUID 被拒绝 |
| 断开中枢 | 通过 | 有效缓存下，Codex A→B、B 引用回信、DSH D→E 均在中枢停止时完成。两次检查中央消息表计数为空。同一请求重试返回同一消息号，第三者发信及重复回信被拒绝 |
| DSH 离线 | 通过 | DSH 测试进程退出，A 提交跨实例信，重启中枢，再以旧原生 ID 恢复 DSH。原 UID 不变，指定会话收到，原生 `followup`、`persisted:true`、尝试 1 次 |
| Codex 离线 | 通过 | 停止测试接收端和 App Server 后由 DSH 显式回复。恢复后从官方 `thread/queue/list` 复核只有 A 的待投项，重启 App Server 再查内容一致。显式 `thread/resume` 后本地模型端看到原回复，历史匹配，原信状态显示已收到回信 |
| 独立接收器和忙时队列 | 通过，唤醒有限制 | 另开认证的接收 App Server，在原持有进程查队列。测试显式启动第一个排队项并让本地响应暂停，第二封只排在 B；解除暂停后按顺序消费。没有自动插话承诺 |
| 迁移预检 | 正例 0、反例 1 | [虚构匹配样例](evidence/migration-match.json)和[虚构阻断样例](evidence/migration-blocked.json)。反例识别方向、回信、角色、在途项四种差异，未对生产做导入或实迁 |

**独立复核方法**：首次互投后，通过官方 `thread/read` 回读五条真实线程，用户消息数量为 1、1、0、0、0，并比较消息 ID、正文及 `reply_to`。重启后再次比较 A 和 B 历史。离线回复另查尚未消费的冷队列、重启后的冷队列和恢复后的历史。本轮跨实例原信 `msg:e6836ecf-bee0-42e1-a7e8-a32d8bc88129` 对应回信 `msg:d70133bc-c3ac-41d9-9f01-6fe12696f5ae`，中央最终只有这两条 delivered。日志中的标识均为一次性合成身份。

普通接收器仍保守记录 `persisted:null`。这里的独立复核只能证明本次的指定消息在被测版本上跨进程重启保存，无法推广为任意宕机下严格只投一次。模型响应是本地替身，回信动作由测试脚本经真实工具触发，没有验收模型自主决策能力。

## 3. 代码审查与本轮修改

| 观察 | 已做处理 |
|---|---|
| 原包 Python 首轮 46 项中 3 个黑盒测试因硬编码 /tmp 无法启动。改路径后又发现临时数据库占用及断开中枢后直达超时 | 改用系统临时目录、显式关闭只读 SQLite 连接、回环请求禁用系统代理。网关分离连接与响应超时，连接本机端口限 250 ms，连通后恢复原有响应预算 |
| 模拟 CLI 使用 POSIX 可执行脚本，Windows 接入端要求原生 exe | 仅在模拟测试进程用 Node 原生执行器运行夹具，实际接入端仍校验 exe 并禁止 shell。保留云端精确版本，Windows 新增本机实测版本，其他版本继续拒绝 |
| 同实例慢收件人原先会在驱动调用期间占用整个网关锁 | 本地意向提交后按目标标记占用，驱动调用期间释放共享锁。同一目标的跨实例领取等待本地完成并由中枢复核租约，两项新增并发测试通过 |
| 云端原内核测试模拟了归档列表，pnpm 隔离目录下依赖解析不同 | 由 DSH 主包定位自身依赖，加载实际 JSON 存储和 WorkspaceRegistry，复测归档与解档。独立进程重启用例先写入一轮合成历史，避免把没有历史的空白会话当作可恢复会话 |
| 旧 Linux 探针依赖 select 管道、POSIX 环境和 Linux CLI | 保留原探针作云端基线。新增 Windows 端到端测试，读取本机生成的 App Server 接口定义核对方法，使用精确版本与实验接口，升级后需重新验收 |

## 4. 尚未放行的部分

1. **两款 Desktop 图形应用**。DSH 官方 npm 启动器的说明将 desktop Profile 保留给 Electron，不能把普通 npm Profile 当作桌面安装。DSH 测试通过真实插件 apply 与原生工具执行，宿主 `sessionController.resolveAgent` 仍用窄包装调用真实注册表。Codex 测试使用桌面配套 CLI 启动独立 App Server，未将插件装入正在使用的桌面。现有环境未确认可安全使用与生产完全分开的两套 Electron 实例，未尝试接管生产。下一步需独立 Windows 用户、虚拟机或已确认隔离的 Desktop 测试安装。
2. **唤醒与成本**。独立接收进程的队列可见性已验证；未验证 Desktop 在后台、切换会话、重启后的自动唤醒及消费。需要分别观察队列、界面、执行和费用策略。不要通过重发正文弥补唤醒失败。
3. **旧权限语义**。依据先前交接基线，旧 DSH 有 16 条规则、协调者与管理员各一名，另有三组跨框架双向关系。候选版是明确有向边和独立管理 CLI，无法直接复刻旧会话角色。旧 DSH 临时回信按双方最近收发时间判定，候选版按每条已投原信授予一次。连续两条来信时权限可能扩大。待明确批准并做差异审查前，不要导入、自动展开协调者权限或停旧插件。
4. **权限和可靠性**。同一系统用户可读写凭证的进程属于同一信任域。网关客户端凭证可操作该实例的工具和驱动挂接，尚未做进程级强隔离。临时测试目录 ACL 已核对，实际部署目录需单独配置。中枢不可用时本地缓存撤权存在时间窗。中央和本地未授权尝试的完整拒绝审计、同实例未知投递的人工对账、已有生产插件切换与回滚，均不在本次通过项中。

## 5. 隔离复跑

在干净的 Windows 工作区使用原生 Node 24、Python 3.12、pnpm 和报告中的 Codex 版本。使用本用户专用的临时目录，确保可创建子进程、回环服务和 SQLite 文件。不要指向实际 DSH 安装目录，勿将下述测试接入已有 Profile。脚本会创建空白临时 HOME、固定本地模型端点，完成后清理本次临时数据。

```powershell
# 在候选版源码根目录，以下变量限测试进程。使用真实的 python.exe 和 codex.exe 路径。
$env:PYTHON = (Get-Command python.exe).Source
$env:CODEX_TEST_BIN = (Get-Command codex.exe).Source
$env:PYTHONUTF8 = '1'
$env:DSH_TEST_INSTALL = Join-Path (Split-Path (Get-Location).Path -Parent) 'dsh-kernel'
# 仅首次在新建的隔离依赖目录执行。已准备好依赖可跳过。
New-Item -ItemType Directory -Path $env:DSH_TEST_INSTALL -ErrorAction Stop
Set-Content -LiteralPath (Join-Path $env:DSH_TEST_INSTALL 'package.json') -Value '{"private":true,"name":"agenthub-kernel-test"}' -Encoding ascii
pnpm --dir $env:DSH_TEST_INSTALL add --ignore-scripts --save-exact @deepseek-ai/dsh@0.4.0-rc.1

& $env:PYTHON -B -m unittest discover -s tests -p 'test_*.py' -v
node --test adapters/codex/test.mjs adapters/dsh/test/driver.test.mjs
node adapters/dsh/test/native-kernel.mjs
node adapters/codex/native-windows.mjs
& $env:PYTHON -B tools/migration.py examples/migration-match.json
& $env:PYTHON -B tools/migration.py examples/migration-blocked.json
```

若系统的 python.exe 是商店别名，应将环境变量指向实际解释器。最后一个命令预期退出 1。源码包附脱敏合成日志，未附依赖树、可执行文件、运行凭证或会话数据库。
