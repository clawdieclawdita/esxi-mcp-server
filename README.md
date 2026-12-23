# ESXi MCP Server

Manage VMware ESXi and vCenter from a Model Context Protocol (MCP) client. The Python server uses pyVmomi to talk to VMware. Docker Compose adds a Streamable HTTP gateway for clients such as APX.

**This is an administration server, not a read-only dashboard.** For monitoring, connect with a dedicated VMware account that cannot change infrastructure.

## What you can do

The current build exposes 91 tools. Use `tools/list` on your running server for the authoritative names, required arguments and supported values.

| Area | Examples |
| --- | --- |
| Inventory and monitoring | Inspect hosts, VM configuration, power state, CPU, memory and datastore capacity. |
| VM lifecycle | Create VMs, manage power, change hardware and work with snapshots. |
| Installation media | Upload an ISO, attach it to a VM and select the boot device. |
| Networking and storage | Inspect adapters, switches, port groups and datastores. |
| Host administration | Review host configuration and manage supported services and security settings. |

For memory monitoring, `guest_memory_mb` is VMware's estimate of active guest memory. It is not the guest OS's own usage counter. `host_memory_mb` measures physical host memory consumed by the VM. Compare active memory with configured memory, not host consumption, when estimating utilization.

## Run with Docker Compose

You need Docker with Compose v2, a VMware account with the permissions required for your intended operations, and HTTPS connectivity from the container to ESXi or vCenter. Some operations require write access to the VMware API.

1. Clone this repository and enter its directory. Create the configuration file **before** starting Compose:

   ```sh
   test -e config.yaml || (umask 022; printf '{}\n' > config.yaml)
   umask 077
   ```

   Make sure the mounted YAML file is readable by the container's `mcpuser`. An empty YAML mapping is enough when using environment variables. `config.yaml.sample` documents the available fields.

2. Create a private `.env` file next to `docker-compose.yml`. Replace the placeholders with your own values. Compose environment variables override YAML, even when empty. Set optional inventory values explicitly when needed.

   ```dotenv
   VCENTER_HOST=<VMware hostname matching the certificate>
   VCENTER_USER=<service account>
   VCENTER_PASSWORD='<service account password>'
   VCENTER_INSECURE=false
   VCENTER_DATACENTER=
   VCENTER_CLUSTER=
   VCENTER_DATASTORE=
   VCENTER_NETWORK=<port group>
   MCP_LOG_LEVEL=INFO
   ```

   Trust the issuing CA in the container. Keep credentials, logs and local configuration out of version control. Restrict access to the Docker host and both published ports **before** starting the stack. The supplied port mappings listen on all host interfaces.

3. Build and start the services:

   ```sh
   docker compose config --quiet
   docker compose up -d --build
   docker compose ps
   ```

4. Connect your MCP client using one of the following transports. These addresses assume a client on the Docker host.

   | Transport | URL | Notes |
   | --- | --- | --- |
   | Streamable HTTP | `http://127.0.0.1:8009/mcp` | Stateful Supergateway bridge to SSE. |
   | SSE | `http://127.0.0.1:8008/sse` | Native server. Use the message URL returned by the handshake for each session. |

   Initialize the connection, request `tools/list`, then try a read-only call such as `getHostInfo`. Concurrent SSE clients use separate session IDs. A healthy container alone does not verify VMware permissions.

## Provision a VM from an ISO

Use `createVM` for a VM without installation media or `provisionVM` to attach an existing datastore ISO and set boot order. Provide the VM name, target host, CPU count, memory in MiB, disk size in GiB, guest ID, datastore, network, disk provisioning mode, controller, NIC, firmware and power-on choice. For ISO provisioning, also supply `iso_path` and `boot_first` (`cdrom` or `disk`).

1. Check inventory, free space and ISO availability. Ask the operator for any missing configuration.
2. Preview with `dry_run: true`. Review the target, hardware and power state. A preview does not guarantee that VMware will accept the operation.
3. Only after approval, submit the reviewed arguments with `dry_run: false` and `confirm: true`.
4. Verify the VM, attached media and power state before retrying a failed operation. Booting an installer does not perform an unattended OS installation.

Do not assume every other tool supports preview or requires confirmation. Review each schema before calling a write operation.

## Security and troubleshooting

- Use an authenticated TLS proxy or a private, access-controlled network. Do not expose the server or gateway directly to the Internet.
- If `MCP_API_KEY` is set, the native SSE handshake requires an Authorization header. The supplied gateway does not inject that header. Configure upstream authentication before using the gateway with an API key. Do not rely on the application key for per-user isolation.
- If startup fails, check the YAML mount, environment overrides, certificate chain and VMware API permissions. For gateway errors, check native SSE first. Review `docker compose logs --tail=100` locally and redact identifying information before sharing.
- Stop the stack with `docker compose down`. This does not undo VMware operations.

## License and credits

Based on [bright8192/esxi-mcp-server](https://github.com/bright8192/esxi-mcp-server). Distributed under the [MIT License](LICENSE).
