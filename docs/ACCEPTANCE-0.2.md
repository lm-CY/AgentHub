# AgentHub 0.2.0 验收记录

2026-12-29 · Windows x64 · 本机隔离测试与试用后台升级

## 独立性

- Windows 分发版来自 [CPython 3.14.11 官方嵌入包](https://www.python.org/downloads/release/python-31411/)、[Node 24.22.3 官方发行目录](https://nodejs.org/dist/v24.22.3/) 与 [SQLite 3.55.0 x64](https://www.sqlite.org/download.html)。构建时校验每份上游文件的 SHA-256，SQLite 另按官方 SHA3-256 核对。Python 和 Node 可执行文件的 Windows 发布者签名均验证有效。为避免旧版 [WAL reset 问题](https://www.sqlite.org/wal.html#the_wal_reset_bug)，打包时替换了 CPython 附带的旧版 sqlite3.dll。
- [独立运行测试](../evidence/standalone-smoke.txt)以包内解释器和空白用户数据启动，搜索路径只含系统目录，不含系统 Python、Node 或 Codex。启动 DSH 和另一合成网关。主动中断网关、中枢和主控，验证单组件恢复、其他网关独立运行、接管邀请与授权说明跨重启保留。另启用指向不存在的 Codex 路径的可选接收器，原有身份与资源服务继续工作。没有卸载用户电脑上的软件。
- 全新用户目录离线安装使用 `--no-login --no-open`，只创建 DSH 网关；进程状态与安装清单复核通过，随后退出。实际试用版已启用当前用户登录启动并验证注册项，未注销 Windows 或重启电脑。
- 试用后台在确认无在途消息后停机，备份中枢及两份网关库，安装独立版本目录并保留旧版本与配置快照。切换前后逐行比较登记身份、授权、授权代次和消息 ID 及投递状态。未修改旧邮箱、守卫或 Antigravity 客户端。新后台四个受管组件及托盘已运行，DSH 和 Codex 接收器有近期心跳。未为真实会话创建设备占用、发信或授权。
- [Windows 安装与停用方法](../windows/WINDOWS.md)。独立部署与源码包不同，前者带二进制依赖和解压安装入口，后者含回归测试和构建脚本。

## 功能验证

| 用例 | 证据 |
|---|---|
| Python 回归 | [89 项](../evidence/v020-python.txt)，包含 22 项资源用例以及原有路由、权限和迁移检查 |
| Node 回归 | [29 项](../evidence/v020-node.txt)，包含主机身份、工具、票据、重试与队列进程异常 |
| DSH Desktop 0.3.0-rc.4 | [临时 desktop Profile](../evidence/v020-desktop.txt)，真实 ToolsService 输出校验，资源获取、排队、续租、释放、通知、确认与取消 |
| Codex 和 DSH | [双端临时宿主](../evidence/v020-native.txt)，官方 Codex CLI / App Server 与 DSH 0.4.0-rc.1 内核，跨框架排队交接、定向唤醒、离线留言、去重和重启恢复 |
| DSH 与 Antigravity 资源接入 | [无 Codex 演练](../evidence/v020-antigravity.txt)，真实 DSH 内核及 MCP，Antigravity 的 PreToolUse 输入由合成事件驱动。没有实测 Antigravity 桌面客户端，不承诺原生消息或唤醒 |
| 管理界面 | [无头 Edge 演示库](../evidence/v020-ui.txt)，资源成员、状态、占用、暂停恢复、核实释放、接管、路径检索和窄屏检查 |

隔离宿主使用本地确定性模型替身。资源授权与消息权限独立。资源看板显示的是登记后由各参与者主动申报的操作，未设系统级文件锁。详见[协作保障](RESOURCES.md)。

## 复跑

先按[源码主文档](../README.md)运行基础回归。构建 Windows 发行目录后，使用其中的 Python、Node 和临时工作目录运行其余用例。原生宿主测试需对应的可执行文件，DSH 内核联调需安装独立的测试依赖，不使用正式 Profile。Playwright 与浏览器只用于界面测试，不是日常运行依赖。

```powershell
$env:PYTHON = 'C:\test\bundle\runtime\python\python.exe'
$node = 'C:\test\bundle\runtime\node\node.exe'
$env:DSH_TEST_INSTALL = 'C:\test\dsh-kernel'
$env:DSH_DESKTOP_EXE = 'C:\path\to\DeepSeek Harness.exe'
$env:CODEX_TEST_BIN = 'C:\path\to\codex.exe'
& $env:PYTHON -B -X utf8 tests/standalone_smoke.py
& $node adapters/dsh/test/desktop-registration.cjs
& $node adapters/antigravity/isolated-test.mjs
& $node adapters/codex/native-windows.mjs
& $node tests/console-ui.cjs
```
