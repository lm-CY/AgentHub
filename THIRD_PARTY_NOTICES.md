# AgentHub 第三方组件与许可

[The Unlicense](LICENSE) 仅适用于 AgentHub 有权授权的原创代码、文档和素材。第三方代码、运行时、商标及服务继续适用各自的条款。再分发时，请按各组件的要求保留相应的声明和许可。

The Unlicense covers only original AgentHub material that the project has the right to release. Third-party components remain under their own terms.

## 源码与插件

源码包和独立 DSH 插件包都不含运行时或宿主软件。DSH 插件从宿主加载 `@deepseek-ai/dsh-tools` 和 `@deepseek-ai/dsh-llm`。DSH、Codex、Antigravity 及其他可选宿主由使用者自行提供。项目名仅用于说明兼容性。

## Windows x64 离线包 0.3.0

以下路径从解压根目录算起。下载地址及 SHA-256 记录在 `runtime/sources.json`，可在源码的 `tools/windows_bundle.py` 中核对。

| 组件 | 随包声明和变更 |
|---|---|
| [CPython 3.14.11 嵌入版](https://docs.python.org/3.14/license.html) | 原始许可及版权声明在 `runtime/python/LICENSE.txt`，附加声明在 `runtime/notices/cpython-license.rst`。我们重写了 `python314._pth`，将 `../../app` 加入模块搜索路径，并用下列官方 SQLite DLL 替换了原配的 `sqlite3.dll`。 |
| [SQLite 3.55.0](https://www.sqlite.org/copyright.html) | 使用官方 Windows x64 动态库，未修改该库。SQLite 作者将其交付代码贡献给公有领域。 |
| [Node.js 24.22.3](https://github.com/nodejs/node/blob/v24.22.3/LICENSE) | `runtime/node/LICENSE` 保留 Node.js 及其内含组件的原始许可和声明。 |
| Python 的其他依赖 | `runtime/python/LICENSE.txt` 包含 bzip2、libffi、Zstandard 等声明。`runtime/notices/` 另附 Expat 2.11.0、mpdecimal 4.0.0、zlib-ng 2.2.5 和 OpenSSL 3.5.10 的原始许可。 |
| Microsoft 可分发代码 | Python 包含 Microsoft 运行库。使用和再分发这些代码须遵守 `runtime/python/LICENSE.txt` 中的 [Microsoft Distributable Code 条款](https://github.com/python/cpython/blob/v3.14.11/PC/crtlicense.txt)。再分发者须让下游分发者和外部最终用户接受保护程度不低于该条款的条件。 |

Changes to the CPython embedded distribution are limited to adding `../../app` to the module search path in `python314._pth` and replacing `sqlite3.dll` with the unmodified SQLite 3.55.0 x64 build.
