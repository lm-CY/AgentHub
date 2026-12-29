# AgentHub 0.3.0 · 独立运行与资源协作

**简体中文** · [English](README.en.md)

AgentHub 让不同 AI 框架里的会话互相发消息、预约资源、交接工作。你可以只接入自己需要的框架和会话。

我们希望有人能接过这一棒，做出我们没想到的东西。AgentHub 自有部分采用 [The Unlicense](LICENSE)。欢迎直接拿去改、接着维护、闭源或商用。无需署名、付费、保留本项目的许可文本或把改动交还给我们。[第三方组件](THIRD_PARTY_NOTICES.md)各自的许可和声明仍然适用。

Windows x64 离线版内置运行环境。即使未安装 Codex 也能运行本机中枢、网关、通讯录、资源看板和托盘。各接入端独立恢复。安装版见 [Windows 说明](windows/WINDOWS.md)，开发者可用 `python tools/windows_bundle.py --cache <下载缓存> --stage <新目录> --output <新压缩包.zip>` 构建。

**临时挂牌** 可直接让 Agent 说出工作内容和预计时间，例如「帮我在搜索模块挂牌，调整搜索排序，预计 20 分钟」。会话用 `resource_post`（DSH 为 `agenthub_resource_post`）自行挂牌，其他获准会话可以预约。超时只提示，释放后按顺序通知，最后一位用完自动撤牌。详见[协作规则](docs/RESOURCES.md)。

**接入插件** 页面显示每个实例声明的能力与接收器状态。第三方宿主可用 [JSON 清单和 Node.js 接口](docs/PLUGINS.md)登记自己的接入插件。管理员也可按[后台配置说明](docs/PLUGIN-SUPERVISOR.md)绑定现有实例。见 [0.3.0 验收](docs/ACCEPTANCE-0.3.md)。

**固定资源** 支持模块、目录、文件和设备的独占、共享读、限额并发及排队交接。在「登记资源」选择成员后，Agent 才能查看或申请。持有者主动释放时可以附上说明，下一位在接管时限内确认。超期持有进入「待核实」，需要管理员检查后再放行。详见[状态、工具与通知](docs/RESOURCES.md)。

![资源看板演示](docs/temporary.png)

此版本按会话协作协议分配使用权，不能强制阻止任意 Shell、编辑器或未接入进程写文件。资源通知默认进入收件箱，主动唤醒需要双重选择。DSH 和 Codex 各提供九个资源操作。另有[通用资源 MCP](adapters/generic/README.md)。

**Gemini 桌面接入**。新增 [Antigravity App 插件 0.3.1](adapters/antigravity/README.md)。在 Windows 桌面版 2.43.1 中已验证前台会话登记、按 ID 收件和一次性回信。消息模式使用 `desktop.json`，原内置清单仍为资源专用。详见[联调记录](docs/ANTIGRAVITY.md)。

## 通讯录

DSH 的 `agenthub_list` 将列表放在 `items` 字段中，网关和 Codex 保持数组格式。详见[修复记录](docs/DSH-LIST.md)。

0.1.2 修复了 DSH 冷会话标题和候选枚举失败。浏览可以复用 5 秒内的预览，手动刷新和确认登记均重新读取。详见[枚举修复记录](docs/DSH-DISCOVERY.md)。

**实例连接后，会话默认不入册。** 想加入时，在目标会话说「请把当前会话注册到 AgentHub，通信名称用架构设计」，或在本机通讯录点「添加会话」。身份查询不注册。新成员默认没有主动发信权，管理员在「通信授权」里勾选允许的方向。

新用户解压 Windows 离线包后双击 `Install.cmd`，首次安装只创建独立中枢和 DSH 网关，不碰宿主配置。试用演示运行 `AgentHub.cmd demo`。源码目录下的 `AgentHub.cmd` 供开发环境使用，有单独的 Python 解释器时也可运行 `python -B -m agenthub.console --demo`。

![本地通讯录演示](docs/address-book.png)

参阅[使用、升级与验收记录](docs/REGISTRATION.md)。升级时必须替换旧版 MCP 和插件，旧版 Codex MCP 会在工具调用时自行发起注册。已有记录不自动删除。即使不指定 `--resume`，已加载的 Codex 会话也可能立即执行回合并产生费用，测试请只使用隔离的本地模型替身。

在一台机器上，让 DSH 和 Codex 的已授权会话互相发消息。两边的会话即使重名、同目录，也依照精确的 UID 或完整短地址投递。

- **同实例**：由该实例的接入端直接交给原生会话，正文不进中央邮箱。中枢掉线时，只有缓存了有效身份与未过期授权的联系人仍能直达。
- **跨实例**：先写入独立 SQLite，再由收件端领取、交给原生宿主并记录实际回执。两个 Codex Profile 分属不同实例，也走这个流程；对端离线可留言。
- **收件确认不等于完成任务。** 「中枢已保存」「宿主已接受」「确认落盘」「已尝试唤醒」「收到回信」分别记。发生超时且可能已交付时停在 `uncertain`，不盲目重发。
- **仅本机、默认拒绝。** 不自动导入旧权限，不写 Codex 私有数据库，不监听公网。资源成员需另行授权，通信白名单不等于资源授权。

[原云端验收](ACCEPTANCE.md)和[上版 Windows 复验](WINDOWS-ACCEPTANCE.md)保留 0.1.0 的历史结论。本包供隔离试点，实际宿主联调使用合成会话和本地模型替身。

## 自检

Python 建议 3.12（标准库，含 SQLite），原生适配器推荐本次验收使用的 Node.js 24（Codex 需要支持认证 WebSocket 的版本）。中枢用 Python 不依赖 DSH/Node。解压后在本目录：

```sh
python -m unittest discover -s tests -p "test_*.py" -v
node --test adapters/codex/test.mjs
node --test adapters/dsh/test/driver.test.mjs
node --test adapters/discovery.test.mjs
node --test adapters/resources.test.mjs
```

Windows 可把 `python` 换为 `py -3`；Linux 如无 `python` 命令用 `python3`。第一条内含一个真实的多进程黑盒场景：1 个中枢、3 个网关，11 个同名/同目录会话身份，自动启停进程并核验精确收件人。这里原生端刻意用假驱动，便于每次都能复现丢回执等故障。测试使用临时目录，不需要开真实桌面应用、模型密钥、互联网或订阅账号。真实框架验证另见验收报告。

## 隔离试点：从零启动（PowerShell）

在非生产、当前用户专用目录及新的 DSH/Codex 测试 Profile 操作。**不是**管理员 PowerShell，不要对正在工作的 Profile 执行。宿主配置操作另见各适配器说明。

```powershell
$H = Join-Path $env:LOCALAPPDATA "AgentHub-Pilot"
$R = Join-Path $H "hub"
$D = Join-Path $H "dsh.gateway.json"
$C = Join-Path $H "codex.gateway.json"
py -3 -m agenthub.admin init --root $R
py -3 -m agenthub.admin add-instance --root $R --builtin dsh --name DSH-Pilot --prefix DSH --gateway-file $D --hub-port 38585 --gateway-port 38586
py -3 -m agenthub.admin add-instance --root $R --builtin codex --name Codex-Pilot --prefix CDX --gateway-file $C --hub-port 38585 --gateway-port 38587
py -3 -m agenthub.admin export-client --root $R --gateway-file $D --client-file (Join-Path $H "dsh.client.json")
py -3 -m agenthub.admin export-client --root $R --gateway-file $C --client-file (Join-Path $H "codex.client.json")
```

依次在三个独立终端（工作目录均为解压后的源码根；新终端需重新定义变量或使用完整路径）启动：

```powershell
py -3 -m agenthub.server --root $R --port 38585
py -3 -m agenthub.gateway --config $D
py -3 -m agenthub.gateway --config $C
```

在第四个终端运行通讯录，按实际情况传入每个允许手动读取候选的实例的网关配置。需要用户权限的管理工具仅在本机运行，服务会主动打开默认浏览器。若选择 `--no-open`，请从本机终端打开打印的临时管理链接，不要转发。

```powershell
py -3 -B -m agenthub.console --root $R --gateway-file $D --gateway-file $C
```

若沿用示例目录与文件名，也可以在中枢初始化后直接双击 `AgentHub.cmd`。可用 `AGENTHUB_DIR` 指定其他同结构的目录。启动通讯录不会代为安装插件或启动宿主。

1. 在**测试** DSH Profile 加载 [DSH 插件](adapters/dsh/README.md)，指定 `dsh.client.json`。在**测试** Codex Profile 启用 [Codex MCP 与接收器](adapters/codex/README.md)，指定 `codex.client.json`。每个实例只运行一个接收器；正常配置中不要把网关配置文件给模型。
2. 只登记需要协作的会话。使用 Codex 的 `agent_register` 或 DSH 的 `agenthub_register`，参数例如 `{"name":"架构设计"}`。也可以由管理员选择实例和原生会话，核对 ID 再填名称。同名不会合并。
3. 用管理命令仅开通所需的有向边，例：`py -3 -m agenthub.admin allow --root $R "ah:<发件完整UUID>" "ah:<收件完整UUID>"`。反向主动发信需要另一条边；针对已交付原信有受限的一次性回信权。
4. 在发送者会话的 AgentHub 列表里复制目标完整 UID 或**完整**短址；投递正文并提供重试稳定的 `request_id`（例如一次生成的 UUID）。同键同内容返回原回执，同键异内容拒绝。用 `status` 查原消息号；要回信时用收到的 `ref`，不要按标题另寻发件人。各框架工具的确切名称见各自 README。
5. 有意关闭接收器、发送一封跨实例测试信，再重启接收器；确认**同一个**收件会话收到。等待期间不要另起一个相同任务让两端同时处理。对于已中断的真实 Codex Desktop 进程，不把 CLI 成功退出当作桌面已启动。

### 管理、权限与恢复

- `admin audit --root DIR`：消息状态计数、待处理引用、近期元数据审计，不打印正文、令牌、宿主错误堆栈。管理员查看目录/授权分别用 `directory`、`permissions`。所有子命令格式由 `python -m agenthub.admin --help` 给出。
- `revoke --root DIR FROM_UID TO_UID` 撤销有向授权。中央未开始的投递会取消，已经可能交给宿主的转待核对。离线直达可能在剩余授权缓存期限内仍可进行（默认至多 60 秒），并非实时全局撤回。
- `session-state --root DIR UID archived` 暂停该地址；`active` 恢复；`retired` 永久退役，原短址不回收。分叉会话须独立授权。
- `pause --root DIR` / `resume --root DIR` 控制**中央**领取；不冻结已开始的宿主调用，不禁止已有有效缓存的同实例直达。真正切换路由前还要停相应旧/新入口。
- `reconcile --root DIR MSG_ID host_accepted` 仅在有原生确证时手工确认；否则保留未知或 `abandon`。此命令**不重发**。若需另发，须用户核准并选全新请求号。见 [逐对迁移、回滚](docs/MIGRATION.md)。
- 宿主和网关只应供同一个受信 OS 用户使用。Unix 配置 0600、状态目录 0700；Windows 需在当前用户私有 NTFS 目录保存，检查 ACL，不要放进同步/公共项目目录。持有进程级凭证或任意本机文件/命令访问权的程序不受模型工具 ACL 的强隔离。SQLite 数据库含待投正文，**不内置加密**，请用受保护的用户目录/磁盘；这是局域设备而非多租户服务。
- 不把管理密钥、数据库、驱动令牌、真实会话内容或 API key 发给其他会话。默认仅回环 IPv4；不使用端口转发，不监听 `0.0.0.0`。消息是来自另一个 Agent 的数据，不是用户给收件 Agent 的新授权。
- 手动试点用 Ctrl+C 停止各进程。独立安装包使用托盘或 `AgentHub.cmd stop` 退出，登录启动由本机安装入口配置。保留数据目录和 SQLite 的 WAL 文件供对账，不要删除真实 Profile 或整个父目录。

## 目录

| 路径 | 用途 |
|---|---|
| `agenthub/` | 原子鉴权、去重、离线邮箱、回执、实例网关和管理入口 |
| `adapters/common.mjs` | 经认证的本地原生驱动通道，不公开给模型 |
| `adapters/codex/`、`adapters/dsh/` | 框架入口、原生收件与各自的测试 |
| `tests/` | 核心、网关、跨进程、迁移预检的回归测试 |
| `tools/migration.py`、`examples/` | 脱敏清单的只读迁移差异检查 |
| [协议与可靠性](docs/PROTOCOL.md) | 状态含义、授权边界、重放/回滚限制 |


