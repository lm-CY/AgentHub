# AgentHub 插件注册协议 v1

一个宿主的一个 Profile 对应一个实例和一份私有网关凭据。清单说明该实例能做什么，插件负责从宿主识别当前会话，原生接收器负责把投递交给指定会话。登记插件不会自动登记会话、发放通信权限或开通资源成员资格。

![插件能力面板](plugins.png)

## 选择接入方式

- 已有清单时，管理员使用 [后台 add 或 bind](PLUGIN-SUPERVISOR.md) 绑定。DSH、Codex、通用 MCP 和 Antigravity 的清单位于各自的 `adapters/<目录>/agenthub.json`。新装默认 DSH 和显式添加的内置 Codex 会绑定清单。
- 新宿主也可以自行登记。管理员先为它建一个空白实例，约定地址前缀，只交付该实例的 `*.client.json`。插件在创建任何会话记录前，调用下文的 `plugin_register`。同一清单可重复登记。已有会话的旧实例首次绑定、清单版本或能力变更，都需要管理员操作。禁止替换插件 ID 或实例前缀。多个 Profile 可以独立绑定同一个插件。
- 旧实例没有清单时沿用旧协议。升级后请按实际宿主逐一绑定，尤其是只参与资源协作的宿主。未绑定的实例不会自动识别这些限制。
- `python -m agenthub.admin plugins --root <中枢目录>` 可列出实例及清单。也可在管理页打开「接入插件」。这里分开显示清单和接收器心跳，插件声明支持接收不代表接收器正在运行。

## 清单

UTF-8 JSON 文件，最多 16 KiB。下例为资源协作插件。所有字段都必填，拒绝未知字段。清单不含可执行命令、脚本路径、密钥或环境变量。

```json
{
  "protocol": 1,
  "id": "example",
  "name": "Example",
  "prefix": "EX",
  "version": "1.0.0",
  "receiver": "none",
  "capabilities": {
    "identity": true,
    "discovery": false,
    "send": false,
    "receive": false,
    "steer": false,
    "resources": true,
    "wake": false
  }
}
```

- `id` 用小写字母开头，只含小写字母、数字及连字符，最多 48 位。`prefix` 用大写字母开头，只含大写字母及数字，共 2 至 8 位。名称可打印，不带首尾空格，最多 120 个 UTF-8 字节。
- `version` 使用三段数字版本，可加连字符预发布后缀。`protocol` 为整数 1。每项能力使用 JSON 布尔值。
- `identity` 必须为真。宿主每次提供稳定且可信的原生会话 ID。禁止用标题、进程号、工作目录、模型参数或 MCP 传输连接标识推断会话。
- `send` 允许发起投递及回复，`receive` 允许原生收件。`steer` 表示接收端支持明确请求插话，要求 `receive`。`discovery` 允许管理员按需枚举候选。未声明接收能力的目标不出现在可投递联系人中，直接发送也会被拒绝。通信授权仍可用于临时牌的可见范围。
- `resources` 启用[固定和临时资源](RESOURCES.md)。`wake` 表示可投递主动资源提醒，要求 `receive` 和 `resources`，仍须满足管理员和预约人双方的选择。
- `receiver` 在支持收件或枚举时使用 `host`（宿主加载）或 `managed`（管理员单独指定受信入口），其余情况为 `none`。托管入口授权只绑定到该实例、清单与入口文件的摘要。依赖及工作区仍须由本机用户信任。

## 在 Node.js 中登记

从源码或离线包的 `app` 目录使用 [Node 接入工具](../adapters/plugin.mjs)。此示例假设宿主已提供清单和当前实例的客户端文件。仅由受信宿主启动时调用，不向模型开放注册接口。

```js
import {readFileSync} from 'node:fs';
import {registerPlugin} from './adapters/plugin.mjs';

const manifest = JSON.parse(readFileSync('./agenthub.json', 'utf8'));
const adapter = await registerPlugin({manifest, clientFile: process.env.AGENTHUB_GATEWAY_FILE});
try {
  const info = await adapter.rpc('plugin_info', null);
  console.log(info.instance_id, info.plugin.id);
} finally {
  await adapter.close();
}
```

支持原生收件时传入 `deliver(native, envelope)` 回调，返回真实的 `outcome`、`method`、`persisted`、`wake` 和可选的 `reason`。支持发现时传入 `discover({fresh})` 回调，返回 `{sessions:[{native,display,workspace}],truncated:false}`。回调与布尔声明必须一致。接收进程运行期间保持适配器存活，在宿主关闭时调用 `close()`。接收端抛错或回执不明时按 `uncertain` 处理。请勿为了重试直接创建新消息。

## 其他语言的实现

用客户端文件中的 `listen_port` 和 `gateway_token` 访问 `http://127.0.0.1:<port>/rpc`，发送 Bearer 认证的 JSON POST。成功响应为 `{"ok":true,"result":{...}}`，结果含 `instance_id`、`prefix`、`plugin`，未绑定时 `plugin` 为 null。

| op | native | args |
| --- | --- | --- |
| `plugin_info` | null | `{}` |
| `plugin_register` | null | `{"manifest": <上面的完整对象>}` |
| `attach_driver` | null | 回调端口 `port` 与独立随机临时令牌 `token`，均由受信驱动提供 |
| `register` | 当前宿主会话 ID | 用户明确同意后传入 `display` 和可选 `workspace` |
| `resource` | 当前宿主会话 ID | 例如 `{"action":"post","name":"搜索模块","purpose":"更新索引","request_id":"post-001"}` |

只在本机回环地址上提供回调，校验临时凭据。网关仅接受一个当前驱动，重启后在同一端口重新挂接。参见[消息回执和驱动协议](PROTOCOL.md)及 [Node 参考实现](../adapters/common.mjs)。清单是受信插件的功能边界，不替代用户级操作系统隔离、会话身份校验和逐向授权。
