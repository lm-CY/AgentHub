# Gemini 桌面插件 0.3.1 联调记录

环境为 Windows x64、Antigravity App 2.43.1 和 AgentHub 0.3.0。以下为 2026-12-29 的本机实测，插件与中枢可独立更新。安装见[桌面插件说明](../adapters/antigravity/README.md)。

| 项目 | 观察结果 |
| --- | --- |
| 插件加载 | 应用的已安装列表出现 AgentHub，MCP 与 Sidecar 均由宿主启动。插件生成器配置 15 个 eager 工具。 |
| 真实身份 | 原生 Hook 收到匹配的顶层会话 ID 和额外的工具摘要字段。修正该字段的兼容性后，前台新建的无项目会话经单次审批成功登记。 |
| 精确投递 | 隔离库只允许合成测试端向该会话发起消息。Sidecar 核验目标元数据和返回的收件 ID。目标对话中出现一次系统消息，另一条测试对话中没有该消息。重复使用同一请求号返回原回执。 |
| 回信 | Gemini 通过原生 MCP 工具引用原信回复约定口令。未授予反向主动发信权。合成收件端离线时回信进入队列，挂接测试驱动后仅收到一次，原信查询显示 `reply_received=true`。 |
| 边界 | 后台自动化创建的对话未能完成需要用户审批的工具调用。使用普通前台会话完成验收，未设置永久免审。会话发现、运行中插话和资源主动提醒均未声明。 |
| 试点 | 另建普通会话登记到原试点。既有 Codex、DSH 进程的业务会话未参与测试。测试回信只投给隔离的合成驱动。 |

本次 Node 回归 35 项通过。覆盖真实客户端参数形态、篡改和重放拒绝、投递结果不明不重发，以及插件清单和工具范围。另以真实 DSH 内核、合成 Antigravity Hook 和 stdio MCP 复跑原资源模式。未宣称在真实 Gemini 会话里逐项验收全部资源工具，或直接验证了 Gemini 与生产 DSH、Codex 的通信。

复跑离线回归，在源码根目录执行 `node --test adapters/codex/test.mjs adapters/dsh/test/driver.test.mjs adapters/discovery.test.mjs adapters/resources.test.mjs`。原生收发涉及宿主账号额度，仅在明确授权并隔离的会话中验证。
