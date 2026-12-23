# Guardian deployment reference and client guide

For a step-by-step installation on Linux, macOS, Windows or Docker, start with the [main README](README.md).

Guardian is a standalone MCP server. No APX runtime, supergateway, external registry account or OpenClaw installation is needed. Replace every example hostname, path, identifier and port with operator input. **Starting the actual server connects to VMware.** Use `python check_clients.py` instead for an isolated transport check.

## Prepare

1. Use Python 3.11 in a clean virtual environment. From the checkout run `python -m venv .venv`, then `.venv/bin/python -m pip install -r requirements.txt`. Docker is optional.
2. Outside the checkout, protect a private copy of `config.yaml.sample` with owner-only permissions. Fill host, user, password and inventory selections. Prefer a dedicated read-only VMware identity and a trusted CA. `VCENTER_HOST`, `VCENTER_USER`, `VCENTER_PASSWORD`, `VCENTER_DATACENTER`, `VCENTER_CLUSTER`, `VCENTER_DATASTORE`, `VCENTER_NETWORK` override file values. Do not disable certificate checks. Remove legacy `api_key`; `MCP_API_KEY` no longer authenticates clients.
3. Generate a unique random key of at least 32 bytes per agent in a secret manager. Supply it privately as `GUARDIAN_KEY` for STDIO. Compute **only the digest** with `python -c 'import hashlib,os; print(hashlib.sha256(os.environ["GUARDIAN_KEY"].encode()).hexdigest())'`. Put that hex digest in a private copy of `policy.example.json`. Add separate named agents and roles as required. No wildcard; tool names are case sensitive. Never grant mutating tools on the assumption they are preview-only. A role authorizes all arguments, not specific VMs. Use separate instances and VMware accounts for different infrastructure boundaries. Restart to reload policy, rotate keys or revoke live sessions.
4. For STDIO, have the client launch the following **absolute command** with the key inherited securely. Use this only for trusted local processes: an OS user able to read VMware credentials or rewrite policy can bypass RBAC. For untrusted clients use a separately administered HTTPS endpoint.

```sh
/opt/guardian/.venv/bin/python /opt/guardian/server.py --transport stdio --config /private/config.yaml --policy /private/policy.json
```

For native HTTP (no Docker), bind to loopback behind a TLS proxy:

```sh
.venv/bin/python server.py --transport http --host 127.0.0.1 --port "$GUARDIAN_PORT" --config "$GUARDIAN_CONFIG" --policy "$GUARDIAN_POLICY"
```

Use `POST /mcp` (stateless Streamable HTTP) or legacy `GET /sse` and the advertised `POST /sse/messages` on one process. Send `X-API-Key` on **every** request. Bearer keys also work except on `/mcp` when OAuth is enabled. Never send credentials in URLs, arguments or `authenticate` (now only a no-argument compatibility probe). Browser Origin requests are denied. Restrict proxy hostnames, methods, request rates and sizes; disable response buffering for streams. Do not log headers, bodies or session URLs. Keep backend networking private. Guardian emits JSON audit records to stderr with timestamp, event, configured agent, role and known tool only; collect and protect these externally. `completed` means handler returned, not VMware task success. Failed credentials have no attributed identity.

## Docker

Set `GUARDIAN_CONFIG` and `GUARDIAN_POLICY` to absolute private file paths and `GUARDIAN_PORT` to a free unprivileged port. Grant the image's non-root `guardian` user read access via ACLs; never make secrets world-readable. Run `docker compose config -q`, `docker compose up --build -d`, then connect through an HTTPS proxy to the loopback publication. `docker compose down` stops the service, not VMware jobs. Remove previous supergateway routing and update clients before switching. For STDIO use `docker build -t guardian:local .` then launch without TTY:

```sh
docker run --rm -i --read-only --cap-drop ALL -e GUARDIAN_KEY \
  -v "$GUARDIAN_CONFIG:/run/config.yaml:ro" -v "$GUARDIAN_POLICY:/run/policy.json:ro" \
  guardian:local --transport stdio --config /run/config.yaml --policy /run/policy.json
```

## OAuth 2.1 resource server (optional, /mcp only)

Use an external authorization server supporting authorization code + PKCE S256, HTTPS metadata and RFC 7662 introspection via client_secret_basic. Configure exact redirect URIs, issue short-lived resource-bound access tokens and register a distinct client per agent. Never share client IDs between trust domains: all subjects of one client receive its role. The provider, not Guardian, handles login, consent, registration, token issuance and refresh. Configure the introspection secret via `GUARDIAN_CLIENT_SECRET` and supply a policy like:

```json
{
  "roles": {"inventory": ["listNetworks"]},
  "agents": {"reader": {"role": "inventory", "client_id": "reader-client"}},
  "oauth": {
    "issuer": "https://id.example.org",
    "resource": "https://guardian.example.org/mcp",
    "introspection": "https://id.example.org/introspect",
    "client_id": "guardian-resource"
  }
}
```

Forward `/.well-known/oauth-protected-resource/mcp` and `/mcp` unchanged. On 401 follow `WWW-Authenticate` discovery, request scope `guardian` and the exact resource URL. Introspection must return `active: true`, matching `iss`, single string `aud` equal to resource, future integer `exp`, valid `nbf` if present, space-separated `scope` including `guardian`, mapped `client_id`. Failures deny access. No JWT decoding, forwarding to VMware or OAuth on legacy SSE. For mixed policies use only `X-API-Key` for static keys; Bearer goes to the provider.

## Client recipes (documentation, not live certification)

Use one identity per agent. After registration refresh tools, compare the list with the assigned role, then call only `listNetworks` with `{}` using a read-only test account. Never paste real keys into shared config, prompts or shell history.

- **Codex**: for a key-only endpoint inject `GUARDIAN_KEY` into Codex, then add this TOML to its MCP configuration:

```toml
[mcp_servers.guardian]
url = "https://guardian.example.org/mcp"
bearer_token_env_var = "GUARDIAN_KEY"
```

- **Claude Code**: `claude mcp add --transport stdio guardian -- /opt/guardian/.venv/bin/python /opt/guardian/server.py --transport stdio --config /private/config.yaml --policy /private/policy.json` with inherited key. For Claude Desktop use the command and args below via its local MCP configuration with a secret-injecting launcher.
- **Cursor**: use the following local MCP entry; start Cursor with secure environment inheritance or replace the command with a trusted wrapper that obtains the secret before exec.

```json
{"mcpServers":{"guardian":{"command":"/opt/guardian/.venv/bin/python","args":["/opt/guardian/server.py","--transport","stdio","--config","/private/config.yaml","--policy","/private/policy.json"]}}}
```

- **OpenClaw**: use the installed version's outbound MCP client or MCP bridge, not its inbound gateway. Register `guardian` as Streamable HTTP, URL `https://guardian.example.org/mcp`, `X-API-Key` resolved from that agent's secret store. If the bridge supports only local commands, use the STDIO command above with a private launcher. Scope the bridge to the intended agent and refresh its tools; configuration keys depend on bridge version.
- **APX**: create the private variable `GUARDIAN_KEY` in Resources → Variables. Run `apx mcps add guardian --header 'X-API-Key=secret://GUARDIAN_KEY' -- https://guardian.example.org/mcp` and `apx mcps check guardian`. Use separate registrations and scopes where agents require distinct credentials. No project secrets in git.
- **Other clients**: use the same STDIO command, native `/mcp` or legacy `/sse` with headers on both legs. Clients lacking secure credential injection should use a trusted launcher or OAuth-capable bridge.

## Verification matrix

| Surface | Evidence / limit |
| --- | --- |
| Python MCP SDK 2.3.0 STDIO, Streamable HTTP, SSE | `python check_clients.py`: subprocess and ephemeral loopback, initialize/list/allowed call/denied call; fake inventory |
| Access controls | Missing/invalid key, forbidden origin, cross-agent SSE POST, role filtering, OAuth metadata and mock introspection including claim failures |
| VMware regression (development checkout) | `python run_offline_tests.py`, `python verify_offline_matrix.py`: sockets blocked; not a VMware integration test |
| Docker | Compose configuration and image build passed. CLI help and SDK checks ran in disposable containers with `--network none` and synthetic inventory; no live Compose deployment or VMware connection. |
| Codex, Claude, OpenClaw, Cursor, APX, external IdP | Documented only; no real app configuration, login, token exchange or deployment tested |


## Migrating from global authentication

1. Replace `MCP_API_KEY` and the old `api_key` setting with a separate identity per agent. Store only the SHA-256 digest of each random key in the policy. `authenticate` is now a compatibility check, not a login.
2. Pass the key through `GUARDIAN_KEY` for trusted local STDIO clients or `X-API-Key` on every HTTPS request. Remove the old gateway routing. For OAuth 2.1, use `/mcp` with an external authorization server; Guardian validates tokens via introspection.
3. Restart Guardian, refresh tool discovery and verify the role with a read-only account. Roles restrict tools, not individual VMs or arguments. Review JSON audit events on stderr for the agent, role, tool and outcome. A completed handler does not guarantee a successful VMware job.

## Verification and limits

The offline suite passed 91 tests and checked 81 scenarios across 80 modular handlers. Docker Compose configuration, image build and isolated MCP client checks passed with no external network at runtime. Checks covered permitted and denied calls, SSE session isolation and simulated OAuth responses. Real VMware operations, third-party client applications and a live OAuth provider still require separate validation before rollout.

## Advanced administration and upgrade notes

For memory monitoring, `guest_memory_mb` is VMware's estimate of active guest memory. It is not the guest OS's own usage counter. `host_memory_mb` measures physical host memory consumed by the VM. Compare active memory with configured memory, not host consumption, when estimating utilization.

## Provision a VM from an ISO

Use `createVM` for a VM without installation media or `provisionVM` to attach an existing datastore ISO and set boot order. Provide the VM name, target host, CPU count, memory in MiB, disk size in GiB, guest ID, datastore, network, disk provisioning mode, controller, NIC, firmware and power-on choice. For ISO provisioning, also supply `iso_path` and `boot_first` (`cdrom` or `disk`).

1. Check inventory, free space and ISO availability. Ask the operator for any missing configuration.
2. Preview with `dry_run: true`. Review the target, hardware and power state. A preview does not guarantee that VMware will accept the operation.
3. Only after approval, submit the reviewed arguments with `dry_run: false` and `confirm: true`.
4. Verify the VM, attached media and power state before retrying a failed operation. Booting an installer does not perform an unattended OS installation.

Do not assume every other tool supports preview or requires confirmation. Review each schema before calling a write operation.

## Standard switch creation

`createVSwitch`, `createIsolatedNetwork`, `deployLab` and `cloneLab` require an explicit positive integer `num_ports`, including in previews. Use a count supported by your host. This parameter applies to new switches only; existing switches are never resized. Start with `dry_run: true`.

## Breaking change: explicit management options

Refresh the MCP catalog and update callers before upgrading. Ask the operator for each required choice, even for previews. The operations below default to `dry_run=true`, `confirm=false`; inspect the plan, then resubmit with `dry_run=false`, `confirm=true` to execute. Use JSON booleans, not strings or integers. A submitted task is not a successful operation. Inspect the task ID and inventory before retrying.

| Tool | Required choices and constraints |
|---|---|
| `createVSwitch`, `createPortGroup` | Switch: `mtu` (1280–9000) and `num_ports`. Group: `vlan_id` (0–4094; no trunk). |
| `createIsolatedNetwork` | `num_ports`, `mtu`, `vlan_id`. Rejects uplinks, bridges, other groups on the switch, VMkernel/console attachments and incompatible settings. |
| `deployLab`, `cloneLab` | Same three network settings plus `original_nic_policy`: `remove` leaves no Ethernet NIC; `replace_vmxnet3` removes all inherited NICs and adds one generated-address lab NIC, connected at boot without guest control. vCenter only, powered-off clones; PCI passthrough refused. Verify actual NICs and isolation on the target host before boot or migration. Checks are point-in-time, not a guarantee against routing or concurrent changes. |
| `addNetworkAdapter` | `adapter_type` (`e1000`, `vmxnet3`, `e1000e`; minimum hardware versions 4, 7, 8 respectively), `start_connected`, `allow_guest_control`. Live connection follows start-connected only on a running VM. |
| `cloneVM` | vCenter only. Supply unique names `template_name`, `new_name`, `host_name`, `datastore`, `resource_pool`, `folder` and boolean `power_on`. Ordinary clones inherit source networking; use lab tools for isolation. |
| `createSnapshot`, `createBulkSnapshots`, `snapshotLab` | `memory`, `quiesce`: never both true. Either requires a running VM with advertised support; quiescing also requires running VMware Tools. |
| `deleteSnapshot`, `revertSnapshot` | Delete: `remove_children`, `consolidate` (API 5.0+); inspect the affected IDs before deleting. Revert: `suppress_power_on` (API 4.0+); reverting discards subsequent changes. |
| `addVirtualDisk` | `datastore`, `unit_number` (free SCSI slot 0–15 excluding 7 and controller), `disk_mode` (`persistent`, `independent_persistent`, `independent_nonpersistent`), `thin`. VM off without snapshots. Destination uses VM-relative directory on selected datastore; verify directory and unrelated files. Nonpersistent changes are lost on reset/power-off. |
| `mountISO` | `start_connected`, `connected`, `allow_guest_control`. Live connection requires a running VM. ESXi checks the ISO itself at execution. |
| `enterMaintenanceMode`, `exitMaintenanceMode` | `timeout` in seconds (0 = unlimited); entry also needs `evacuate_powered_off_vms` (true only for a vCenter cluster). No automatic shutdown. |
| `rebootHost` | Explicit `force`; execute only with `confirm_host` equal to `host_name`, in maintenance with all VMs off. Force does not bypass these checks. |

Previews do not reserve resources or certify endpoint licensing, guest support, hardware compatibility or task success. Bulk operations and labs are not atomic.
