# 在本机后台登记插件和接收器

每个宿主 Profile 使用独立的网关和客户端文件。同一个插件可以服务多个实例。插件清单描述能力，用户另行决定接入哪些会话、允许哪些通信方向，以及是否让后台运行接收器。

## 新建网关

以下 PowerShell 示例使用 Windows 离线版和**全新的测试目录**。请在解压根目录运行。若已在使用该目录，请改用其他路径。使用已有安装时跳过初始化，先让目标后台正常退出。暂停后后台仍持有运行锁。

```powershell
$py = (Resolve-Path '.\runtime\python\python.exe').Path
$data = Join-Path $env:LOCALAPPDATA 'AgentHub-Plugin-Example'
& $py -B -m agenthub.supervisor init --data $data --without-dsh
& $py -B -m agenthub.supervisor add --data $data --tag example --plugin 'C:\Trusted\Example\agenthub.json'
& $py -B -m agenthub.admin plugins --root (Join-Path $data 'hub')
```

- `--tag` 是此实例的本地标识。用小写字母开头，可包含小写字母、数字和连字符，最多 31 个字符。保留名为 `hub` 和 `receiver`。
- 默认采用清单里的名称和地址前缀。可用 `--name` 指定实例显示名。若提供 `--prefix`，须与清单一致。
- 使用内置清单时，把 `--plugin <路径>` 换成 `--builtin dsh`、`--builtin codex`、`--builtin generic` 或 `--builtin antigravity`。常规全新安装会自动建立 DSH 网关。Codex 专用接收器延用 `--tag codex --codex auto` 或受信的 Codex 可执行文件绝对路径。
- 只将该实例的 `example.client.json` 提供给宿主适配器。勿分享 `example.gateway.json`、`hub/admin.json`、数据库或整个数据目录。
- 旧版 `add --tag ... --name ... --prefix ...` 仍可建立未绑定清单的网关。旧实例不会根据名称猜测插件。

## 绑定已有网关或更新版本

对已停止的后台使用 `bind`。该操作保留原实例、会话地址和通信授权。首次绑定需沿用实例前缀，后续版本还须保持插件 ID。清单由中枢保存，修改原文件后须重新绑定。如降低能力会影响已有预约或在途投递，先处理这些工作再更新。

```powershell
& $py -B -m agenthub.supervisor bind --data $data --tag example --plugin 'C:\Trusted\Example\agenthub.json'
```

## 选择接收器

| 清单的 receiver | 登记后的行为 |
| --- | --- |
| `none` | 无接收驱动。可按清单能力使用登记、身份查询和资源协作等工具。 |
| `host` | 宿主加载自己的插件并连接网关，例如 DSH。 |
| `managed` | 默认只登记能力。若由本机后台管理外部接收器，操作者须额外指定受信的 `--receiver` 入口。 |

若示例插件声明为 `managed`，并且已核对它的代码和依赖，可在 `add` 或 `bind` 时授权。只支持本地绝对路径的 `.mjs` 文件。清单本身不能指定命令、脚本路径、环境变量或自动批准执行。

```powershell
& $py -B -m agenthub.supervisor bind --data $data --tag example --plugin 'C:\Trusted\Example\agenthub.json' --receiver 'C:\Trusted\Example\receive.mjs'
& $py -B -m agenthub.supervisor start --data $data --no-tray
& $py -B -m agenthub.supervisor status --data $data
& $py -B -m agenthub.supervisor stop --data $data
```

后台等待相应网关就绪，再使用包内 Node.js 直接启动接收器。入口须自行保持运行，通过 `AGENTHUB_GATEWAY_FILE` 读取该实例的客户端配置，按[接收驱动协议](PROTOCOL.md)连接。请从模块的 `import.meta.url` 解析依赖路径。后台不提供交互式标准输入，不注入模型凭证，仅保留少量系统与临时目录变量。状态中的 `receiver:example` 表示子进程，投递能力还需要接收驱动成功挂接并维持心跳。

授权与实例 ID、清单和入口文件内容绑定。文件遗失或内容变化会阻止接收器再次启动。核对新版代码后重新 `bind` 并明确提供 `--receiver`。重新执行后台的 `bind` 时省略 `--receiver` 会撤销该实例的外部托管授权。内置 Codex 重新绑定时，如需继续托管须同时提供 `--codex`。

**本机受信边界**。入口校验只覆盖入口文件，依赖和动态加载的代码仍由操作者审查。接收器以当前用户权限运行，可以访问该用户能读取的文件。将插件和数据目录放在当前用户控制的位置，切勿直接运行来自其他会话或未知工作区的脚本。
