# DSH 插件 0.1.3 · 通讯录工具输出修复

2026-12-29 · [主文档](../README.md)

本次仅更新 DSH 插件和回归测试。中枢、通讯录、网关以及 Codex 接入端沿用上版，无数据库迁移，无新增授权。

## 结果格式

`agenthub_list` 返回 `{"items":[...]}`，无匹配时为 `{"items":[]}`。数组元素沿用网关已过滤的联系人记录，默认列出本人和当前可以主动联系的对象。查询失败、未注册、异常响应等仍会报错。Codex 的 `agent_list` 及网关 `list` 保持数组形式。

## 根因

旧代码把所有 DSH 工具输出声明为对象，却直接返回网关的数组。DSH 在模型工具执行路径中会校验结果后才调用渲染器，因而报 `"value" must be an object`。此前只执行工具定义自己的 `execute`，遗漏了这个阶段。现在仅在 DSH 列表工具边界封装数组，明确声明必填的 `items` 字段及对象元素类型。

## 回归

- [旧实现复现](../evidence/list-before.txt)和[修复后 DSH Desktop 宿主结果](../evidence/list-desktop.txt)。使用本机 0.3.0-rc.4 临时 Profile，使用 `ctx.tools.execute` 断言成功状态、输出值与最终渲染文本一致。覆盖空结果、仅本人、同名已授权联系人、反向未授权及隐藏原生 ID。
- [DSH 内核 0.4.0-rc.1](../evidence/list-kernel.txt)通过跨实例联系人查询及原生结果校验。
- [Node 用例](../evidence/list-node.txt)和[Windows 双端隔离联调](../evidence/list-native.txt)验证新旧接口边界、登记授权与通信回归。联调使用本地模型替身，不代表业务会话已读。

复跑入口见[注册与验收说明](REGISTRATION.md)。已装旧插件时只保留一个 DSH 入口，切勿让两个版本同时争用同一实例的投递驱动。
