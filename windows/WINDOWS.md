# AgentHub 0.3.0 · Windows x64 本机版

## 使用方式

AgentHub 自有部分采用 [The Unlicense](../LICENSE)。离线包另含第三方运行时。使用或转发前请阅读[第三方声明](../THIRD_PARTY_NOTICES.md)，并遵守其中的 Microsoft 可分发代码等适用条款。

完整解压到本机普通目录。内置 Python 3.14.11、SQLite 和 Node.js 24.22.3。无需安装 Codex、系统 Python、Node、npm 或云端服务。安装包仅包含 AgentHub、适配器和运行环境。没有预置账号、授权、历史记录或模型。

1. **预览**。双击解压目录的 `Preview.cmd` 或运行 `AgentHub.cmd demo`，只用临时演示数据。按 Ctrl+C 即可退出。
2. **新用户安装**。双击 Install.cmd，以当前用户身份安装到 %LOCALAPPDATA%\AgentHub\releases\0.3.0，创建空数据库和一个 DSH 网关，启动后台、托盘及管理界面，并登记当前用户登录启动项。无需管理员权限。安装不会自动修改任何客户端。已安装用户请使用已有的启动入口，勿对现有数据目录重复执行全新安装。
3. **管理入口**。双击绿色托盘图标打开通讯录及资源看板，右击可暂停、恢复、重试或退出。双击安装目录的 AgentHub.cmd 也能再次打开。浏览器关闭后后台仍在运行。管理页面有临时登录链接，请勿共享。
4. **连接宿主**。只接自己需要的框架。在需要的会话内显式登记；也可以在通讯录中选择可用的原生会话。先单独设置通信授权。在「资源看板」创建资源、添加资源成员。成员资格和通信授权互不替代。
5. **申请和交接**。使用前请让会话查询资源、申请使用权，收到 HELD 后再工作。忙时可排队。原持有人用完后释放并附说明，下一位收到通知后在期限内确认。详见[资源规则](../docs/RESOURCES.md)。默认通知保存在资源收件箱。主动唤醒需要管理员与预约者双方选择，可能产生模型费用。资源锁用于协作，不会拦截任意第三方程序写入。

可直接在已登记的会话中临时挂牌。看板按「临时」和「固定」分类。接入新框架请先读[插件标准](../docs/PLUGINS.md)和[网关配置](../docs/PLUGIN-SUPERVISOR.md)，旧实例不会根据名字自动绑定清单。

## 各种组合

- **只用 DSH**。直接使用自带的 DSH 网关。根据 [DSH 接入说明](../adapters/dsh/README.md)，把本版本目录的 app\adapters\dsh 插件接入原生宿主。该目录已包含 common.mjs 和 resource-tools.mjs。gatewayFile 指向私有数据目录的 dsh.client.json。网关暂时不在线时插件会重试。
- **DSH 与 Antigravity**。无需 Codex。参考 [Gemini 桌面插件](../adapters/antigravity/README.md)，用 `desktop.json` 创建 agy 实例并构建桌面插件。内置 `--builtin antigravity` 只提供资源协作。两种方式选一种。
- **Codex 可选**。需要时新增 codex 网关，按 [Codex 说明](../adapters/codex/README.md) 将 MCP 指向本包的 runtime\node\node.exe 和 app\adapters\codex\mcp.mjs，使用 codex.client.json。受管后台已负责启动接收器，不要重复启动。仅此接收器需要已安装并支持 queue 的 Codex CLI。缺失时可以给已注册会话留言，在线并兼容后再投。
- **其他宿主**。参阅[通用 MCP](../adapters/generic/README.md)。只在可信宿主提供逐会话身份时开放资源工具。

## 管理命令

以下命令适用于新安装，使用 PowerShell。早期本机试用环境的数据目录可能名为 AgentHub-Pilot，需要相应调整。用户私有目录内的 admin.json、*.gateway.json、*.client.json、票据和数据库不能分享。配置中传给宿主的只有各自的 client.json。

```powershell
$data = Join-Path $env:LOCALAPPDATA 'AgentHub'
$bin = Join-Path $data 'releases\0.3.0\runtime\python\python.exe'
& $bin -B -X utf8 -m agenthub.supervisor status --data $data
& $bin -B -X utf8 -m agenthub.supervisor stop --data $data
# 仅首次添加该实例时执行需要的那一行
# 下面这条用于仅资源模式。需要 Gemini 收发消息时请改用桌面插件说明。
& $bin -B -X utf8 -m agenthub.supervisor add --data $data --tag agy --builtin antigravity --prefix AGY --name Antigravity
& $bin -B -X utf8 -m agenthub.supervisor add --data $data --tag codex --prefix CDX --name 'Codex Desktop' --codex auto
& $bin -B -X utf8 -m agenthub.supervisor open --data $data
& $bin -B -X utf8 -m agenthub.supervisor autostart --data $data --login off
```

- 自动查找只使用当前用户下匹配发布者的正式 Store 包。独立安装的原生 codex.exe 可以把 auto 替换为可信绝对路径。未知版本拒绝投递，不回退标题查找。更换路径时停止后台后只修改 components.json 的 codex 字段。只有明确启用的用户才会检查 Codex。
- 登录项是 HKCU\Software\Microsoft\Windows\CurrentVersion\Run 下的 AgentHub。使用上述命令将 off 替换为 on 或 status 进行启用或查询。新装如不希望登录启动，可在解压目录执行 `runtime\python\python.exe -B -X utf8 -m agenthub.installer --no-login`。无需更改系统 PATH，不写系统服务。
- 卸载时先停用登录项并退出后台，移除各框架中自己添加的入口，保留数据目录和备份。确认没有在途消息或占用后再决定是否删除版本目录。已投递的消息不可撤回，不要重放整个数据库。
- 故障隔离。一个网关或 Codex 接收器退出时只重启对应进程，指数退避至 60 秒。网关和中枢连续三次健康检查失败会重启。主控有单实例锁和外层看护，短时间内连续崩溃六次后停止，避免无限重启。恢复时查看 logs\host.log 与「运行状态」。状态分发使用 loopback，不对局域网开放。

## 分发和校验

在干净解压目录运行 `AgentHub.cmd check` 验证清单。SHA256SUMS.txt 是文件完整性清单，请从可信渠道获得安装包并核对包哈希。runtime\sources.json 列出上游下载和固定 SHA-256。上游许可保留在 runtime\python\LICENSE.txt 和 runtime\node\LICENSE。AgentHub 的启动脚本和源码没有额外代码签名。
