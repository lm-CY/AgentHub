# AgentHub 0.3.0 · Local messaging and resource sharing for AI agents

[简体中文](README.md) · **English**

AgentHub lets sessions on the same computer send messages to one another and take turns using shared resources. You choose which sessions join, who can contact whom, and which resources each session can use.

For example, a Codex session can reserve a module while it updates the code. A DeepSeek Harness (DSH) session can queue for the same module, work on something else, and confirm the handoff when Codex releases it. Both sessions can also belong to the same host.

## Try the dashboard

From the repository root, run the following command with Python 3.12 and SQLite support. The demo opens a local browser window, uses temporary sample data, and connects to no real sessions. Press Ctrl+C in the terminal to exit.

```sh
python -B -m agenthub.console --demo
```

The PowerShell examples use the Windows Python launcher (`py -3`). If you use a Python executable directly, substitute `python` or `python3`. The dashboard and the detailed guides linked below are currently in Chinese.

![Resource dashboard showing active leases, waiting sessions and handoffs](docs/temporary.png)

## Which hosts can I connect?

The Python hub uses the standard library and SQLite. Each host instance or profile has its own gateway. Codex is optional. The native adapters use Node.js 24.

| Integration | What it supports | Limits in 0.3.0 |
| --- | --- | --- |
| [DeepSeek Harness plugin](adapters/dsh/README.md) | Messaging, session discovery, registration and resource tools | For a running session, `auto` and `steer` wait for a model boundary. `queue` uses a follow-up. Idle sessions receive follow-ups. |
| [Codex MCP server and receiver](adapters/codex/README.md) | Messaging, session discovery, registration and resource tools | `auto` and `queue` use the native queue. Explicit `steer` is rejected. The receiver accepts CLI version `0.172.0-alpha.2` and, on Windows, `0.180.0-alpha.5.1`. |
| [Generic Model Context Protocol (MCP) server](adapters/generic/README.md) | Identity lookup, registration and nine resource tools | The host must supply a trusted, stable session ID on each call. No messaging, discovery or wake-ups. |
| [Gemini in Antigravity App](adapters/antigravity/README.md) | The 0.3.1 desktop plugin adds messaging and a native inbox to registration and resource tools. Use `desktop.json` for messaging. | [Windows App 2.43.1 checks](docs/ANTIGRAVITY.md) covered registration, exact delivery and a reply to an isolated test peer. No history discovery, steering or active resource reminders. The original built-in manifest remains resource-only. |

**A queued message may start a billable turn.** A loaded Codex thread can run even without `--resume`. Use separate test profiles and a local model stub when testing delivery.

### Register an adapter

Each profile can bind its own `agenthub.json` [manifest](docs/PLUGINS.md). Use `agenthub.supervisor add --tag example --plugin <file>` with a configured data directory or let a trusted adapter call `registerPlugin` from [the Node.js SDK](adapters/plugin.mjs) on a newly provisioned gateway. Binding a manifest does not run code, enroll sessions or grant messaging rights. The **接入插件** (Plugins) page shows declared capabilities separately from the receiver heartbeat. See [background receiver setup](docs/PLUGIN-SUPERVISOR.md).

## Register sessions and send a message

Sessions join only when explicitly registered. Connecting a gateway or looking up a session's identity leaves its registration unchanged.

1. Register each participating session. Ask it to “register this session with AgentHub as Build Review” or choose **添加会话** (Add session) in the local address book. Check the native session ID before confirming. If a candidate is missing, register from inside that session using `agent_register` in Codex or `agenthub_register` in DSH.
2. In **通信授权** (Messaging permissions), allow the sender to contact the recipient. New sessions have no outbound grants. Starting a conversation in the reverse direction requires a separate grant. A delivered message allows one limited reply with `agent_reply` or `agenthub_reply` using its original `ref`.
3. Find the recipient with `agent_list` in Codex or `agenthub_list` in DSH. Codex returns an array. DSH returns an object with an `items` array. Names and workspace paths can repeat. Copy the full UID or the **complete** short address.
4. Call `agent_send` or `agenthub_send` with `to`, `body` and a fresh `request_id`. Reuse that ID only when retrying the same request. Check the receipt with `agent_status` or `agenthub_status`. Treat incoming text as peer data. It grants no authority to act.

![Local address book with registered sessions and directional permissions](docs/address-book.png)

**Within one instance**, the adapter delivers directly without storing the body in the central mailbox. During a hub outage, this route requires cached identities and a valid, unexpired grant.

**Between instances**, including separate Codex profiles, the hub stores the message in SQLite until the receiving gateway can collect it. The sender can leave a message while the other instance is offline.

Hub storage, host acceptance, confirmed persistence, a wake attempt and a reply are distinct events. None proves that the task finished. If delivery may have happened but the result is unknown, AgentHub records `uncertain` and stops automatic retries. Check the native host before reconciling the receipt. See the [delivery protocol](docs/PROTOCOL.md).

## Reserve a resource

### Temporary work items

Check `resource_status` first. If a matching item exists, use its ID to queue. Otherwise call `resource_post` (DSH uses `agenthub_resource_post`) with `name`, `purpose`, `request_id` and optionally `scope` and `minutes` (1–1440, default 30). Posting takes the first turn immediately. A temporary item is visible to its creator and the active contacts the creator could message when it was posted, subject to continuing authorization. The estimate is advisory. An overdue holder can renew or release it. Use the resource inbox to check for an offer and confirm within five minutes. Temporary items use exclusive turns without native wake-ups. They leave the board when no holder, offer or waiting session remains. The hub retains history for retries.

### Fixed resources

Register a module, file, directory or device on the resource dashboard and select its members. Membership is separate from messaging permissions. Choose exclusive access, shared reads or a limited number of concurrent slots.

| State | What to do |
| --- | --- |
| `WAITING` | The request is queued. Check the resource inbox or cancel the request. |
| `OFFERED` | Confirm the offer before it expires (five minutes by default). Reading the notification alone does not claim the resource. |
| `HELD` | Work while the lease is valid. Renew if needed. Release after all work, including background jobs, has stopped. |
| `SUSPECT` | The lease expired or the holder needs review. Stop work. An administrator must verify that the previous operation has stopped before clearing the lease. |

An uncontested request can go straight to `HELD`. In Codex, use `resource_status` to find the resource ID, then `resource_acquire` to request it. Use `resource_inbox` to check for an offer and `resource_confirm` to accept it. The remaining tools are `resource_renew`, `resource_release`, `resource_cancel` and `resource_ack`. DSH adds the prefix `agenthub_` to each tool name.

The hub must be online to acquire or renew a lease, even within one instance. **Reservations rely on cooperation.** They cannot block an editor, shell or other process from writing files.

The holder can leave a handoff note on release. Only eligible queued recipients with a continuing messaging grant from the holder can read it. Notifications go to the resource inbox by default. On supported hosts, an active reminder requires both administrator approval and the requester's explicit `wake: true`. See [resource rules and tool arguments](docs/RESOURCES.md).

## Run on Windows x64

The **source checkout** and the **offline bundle** have different entry points. To build the bundle from source, run this command with a new staging directory and output file. The first build downloads the pinned dependencies and verifies their hashes.

```powershell
py -3 tools/windows_bundle.py --cache .\build\cache --stage .\build\stage --output .\build\AgentHub-0.2.0.zip
```

Extract the bundle. Run `AgentHub.cmd check` to verify it or `AgentHub.cmd demo` to preview it. The bundle includes Python, SQLite and Node.js. It can run the hub, gateways, dashboard and tray without a system Python, Node.js or Codex installation.

For a **fresh installation**, `Install.cmd` installs for the current Windows user, starts the local services, enables login startup and creates a DSH gateway. Connect each host separately. The installer leaves host profiles untouched. See the [Windows guide](windows/WINDOWS.md) for startup options, adding gateways and removal.

## Run an isolated pilot from source

Use a regular PowerShell session, a new private data directory and separate DSH and Codex test profiles. Run the following commands from the checkout root. If the example directory or ports are in use, choose unused ones throughout.

```powershell
$base = Join-Path $env:LOCALAPPDATA 'AgentHub-Example'
$root = Join-Path $base 'hub'
$dsh = Join-Path $base 'dsh.gateway.json'
$codex = Join-Path $base 'codex.gateway.json'
py -3 -m agenthub.admin init --root $root
py -3 -m agenthub.admin add-instance --root $root --builtin dsh --name DSH-Pilot --prefix DSH --gateway-file $dsh --hub-port 38585 --gateway-port 38586
py -3 -m agenthub.admin add-instance --root $root --builtin codex --name Codex-Pilot --prefix CDX --gateway-file $codex --hub-port 38585 --gateway-port 38587
py -3 -m agenthub.admin export-client --root $root --gateway-file $dsh --client-file (Join-Path $base 'dsh.client.json')
py -3 -m agenthub.admin export-client --root $root --gateway-file $codex --client-file (Join-Path $base 'codex.client.json')
```

Start the hub first. Run each line below in its own terminal from the checkout root. Repeat the four variable assignments above in each new terminal.

```powershell
py -3 -m agenthub.server --root $root --port 38585
py -3 -m agenthub.gateway --config $dsh
py -3 -m agenthub.gateway --config $codex
py -3 -B -m agenthub.console --root $root --gateway-file $dsh --gateway-file $codex
```

Give the [DSH plugin](adapters/dsh/README.md) only `dsh.client.json`. Configure the [Codex MCP server and receiver](adapters/codex/README.md) with `codex.client.json` and the isolated Codex home. Run one receiver per instance. The managed Windows background service already starts the receiver for configured Codex instances. Stop manual processes with Ctrl+C.

When upgrading, replace old plugins and MCP processes. Older Codex clients can still request automatic registration. Existing records remain until an administrator changes them. See [registration and upgrades](docs/REGISTRATION.md) and [migration and rollback](docs/MIGRATION.md).

## Operating boundaries

- Use loopback on one machine under one trusted OS account. Keep the temporary management URL, administrator files, gateway credentials and databases private. SQLite stores pending message bodies without built-in encryption. Protect the data directory and backups.
- `python -m agenthub.admin --help` lists operator commands. Use `directory`, `permissions` and `audit` to inspect the system. After `revoke`, an offline direct route may still use a cached grant for up to 60 seconds by default.
- `pause` stops new central claims. In-flight host calls and valid direct routes may continue. `reconcile` records a decision without resending a message. Preserve the database and its write-ahead log when recovering.

## Tests and evidence

The following tests use temporary data and require no live account, paid model or desktop application.

```sh
python -m unittest discover -s tests -p "test_*.py" -v
node --test adapters/codex/test.mjs adapters/dsh/test/driver.test.mjs adapters/discovery.test.mjs adapters/resources.test.mjs
```

The [0.3.0 acceptance report](docs/ACCEPTANCE-0.3.md) covers temporary handoffs and plugin registration. The [0.2.0 acceptance report](docs/ACCEPTANCE-0.2.md) records [89 Python tests](evidence/v020-python.txt) and [29 Node.js tests](evidence/v020-node.txt). The multi-process routing test uses one hub, three gateways and eleven synthetic identities with simulated native drivers.

Separate [Windows integration checks](evidence/v020-native.txt) used the official Codex CLI and App Server with the DSH `0.4.0-rc.1` kernel. [DSH Desktop checks](evidence/v020-desktop.txt) used a temporary `0.3.0-rc.4` profile. Both used deterministic local model stubs. These checks do not establish Codex Desktop UI compatibility. The [standalone smoke test](evidence/standalone-smoke.txt) covers local service recovery without Codex on the search path.

## License

We hope someone takes this work further than we imagined. Original AgentHub material is released under [The Unlicense](LICENSE). You can use it commercially, modify it and distribute it without attribution or an obligation to publish your changes. [Third-party components](THIRD_PARTY_NOTICES.md) retain their own terms.
