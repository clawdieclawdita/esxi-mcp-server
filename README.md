# ESXi Guardian

Manage VMware ESXi and vCenter from a Model Context Protocol (MCP) client. The Python server uses pyVmomi to talk to VMware. Native STDIO, Streamable HTTP and legacy SSE work without APX or a gateway. [Installation, Docker, OAuth, client examples and verification matrix](README_DOCKER.md).

**This is an administration server, not a read-only dashboard.** For monitoring, connect with a dedicated VMware account that cannot change infrastructure.

## Install and connect

Choose Python 3.11 or Docker. Neither requires an APX account. From the repository root, run **one** of these setup paths:

```sh
# Python
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

```sh
# Docker
docker build -t guardian:local .
```

Building does not start Guardian. **Starting the server connects to VMware.** Prepare private copies of `config.yaml.sample` and `policy.example.json` outside the checkout. Configure VMware access, grant each agent only the tools it needs and follow the [deployment and client guide](README_DOCKER.md) before starting.

| Client | Connection | Verification |
| --- | --- | --- |
| Python MCP SDK | STDIO, Streamable HTTP `/mcp`, legacy SSE `/sse` | Tested with synthetic inventory |
| Codex, OpenClaw, APX | Streamable HTTP | Setup documented; applications not tested |
| Claude Code, Claude Desktop, Cursor | STDIO | Setup documented; applications not tested |

## Migrating from global authentication

1. Replace `MCP_API_KEY` and the old `api_key` setting with a separate identity per agent. Store only the SHA-256 digest of each random key in the policy. `authenticate` is now a compatibility check, not a login.
2. Pass the key through `GUARDIAN_KEY` for trusted local STDIO clients or `X-API-Key` on every HTTPS request. Remove the old gateway routing. For OAuth 2.1, use `/mcp` with an external authorization server; Guardian validates tokens via introspection.
3. Restart Guardian, refresh tool discovery and verify the role with a read-only account. Roles restrict tools, not individual VMs or arguments. Review JSON audit events on stderr for the agent, role, tool and outcome. A completed handler does not guarantee a successful VMware job.

## Verification and limits

The offline suite passed 91 tests and checked 81 scenarios across 80 modular handlers. Docker Compose configuration, image build and isolated MCP client checks passed with no external network at runtime. Checks covered permitted and denied calls, SSE session isolation and simulated OAuth responses. Real VMware operations, third-party client applications and a live OAuth provider still require separate validation before rollout.

## What you can do

The catalog contains 91 tools; each agent sees only its explicit allowlist. Use `tools/list` on your running server for the authoritative names, required arguments and supported values.

| Area | Examples |
| --- | --- |
| Inventory and monitoring | Inspect hosts, VM configuration, power state, CPU, memory and datastore capacity. |
| VM lifecycle | Create VMs, manage power, change hardware and work with snapshots. |
| Installation media | Upload an ISO, attach it to a VM and select the boot device. |
| Networking and storage | Inspect adapters, switches, port groups and datastores. |
| Host administration | Review host configuration and manage supported services and security settings. |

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

## License and credits

Based on [bright8192/esxi-mcp-server](https://github.com/bright8192/esxi-mcp-server). Distributed under the [MIT License](LICENSE).
