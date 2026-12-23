# ESXi Guardian

A standalone Model Context Protocol (MCP) server for managing VMware ESXi and vCenter through pyVmomi. Connect an MCP client to inspect inventory, monitor resources, manage virtual machines, snapshots, storage and networking.

No APX account, gateway or registry subscription is required.

## Quick start

Choose one installation method:

| Platform | Recommended installation | Where Guardian runs |
| --- | --- | --- |
| Linux / macOS | [Native Python](#2a-linux-and-macos) | Your computer or a server |
| Windows | [Native Python (PowerShell)](#2b-windows) | Your computer |
| Linux server / Docker Desktop | [Docker Compose](#2c-docker-compose) | A container |

For a local MCP client, use STDIO. For a shared or remote client, use Streamable HTTP with an HTTPS reverse proxy. Legacy SSE is also available for compatible clients.

> **Administration access:** Guardian can change infrastructure. Start with a separate, read-only VMware account and the sample read-only policy. Starting Guardian connects to VMware; building the image or running the offline check does not.

## 1. Prerequisites and download

- Git, plus Python 3.11 **or** Docker with the Compose plugin.
- Network access from Guardian to ESXi or vCenter, with a trusted TLS certificate.
- A dedicated VMware account with only the permissions needed.
- An MCP client supporting STDIO, Streamable HTTP or legacy SSE.

Clone the public distribution:

```sh
git clone https://github.com/clawdieclawdita/esxi-mcp-server.git
cd esxi-mcp-server
```

Run all repository commands below from this directory.

## 2. Install

### 2A. Linux and macOS

Install Python 3.11 through your OS package manager or [python.org](https://www.python.org/downloads/). Then:

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python check_clients.py
```

The last command tests the MCP transports with synthetic inventory, without connecting to VMware.

### 2B. Windows

Install Python 3.11 from [python.org](https://www.python.org/downloads/windows/) and open PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe check_clients.py
```

There is no need to activate the virtual environment or change PowerShell's execution policy. Use the full path to the virtual environment's Python executable.

### 2C. Docker Compose

Install [Docker Engine and Compose](https://docs.docker.com/engine/install/) on a Linux server, or [Docker Desktop](https://docs.docker.com/desktop/) on Windows/macOS using Linux containers.

```sh
docker compose version
docker build -t guardian:local .
```

This builds the image, but does not start the application. Complete Step 3 before launching Compose. If using Docker without Python on the host, use a trusted secret manager to create the agent key and compute its SHA-256 digest, or use the container command in Step 3.

## 3. Configure credentials and permissions

VMware credentials and MCP client credentials are **separate**. Store them in private files or a secret manager, never in the repository.

### 3.1 Create private configuration files

Linux/macOS (including Docker on Linux):

```sh
umask 077
mkdir -p "$HOME/.guardian"
cp config.yaml.sample "$HOME/.guardian/config.yaml"
cp policy.example.json "$HOME/.guardian/policy.json"
export GUARDIAN_CONFIG="$HOME/.guardian/config.yaml"
export GUARDIAN_POLICY="$HOME/.guardian/policy.json"
```

Windows (PowerShell):

```powershell
$dir = Join-Path $HOME '.guardian'
New-Item -ItemType Directory -Path $dir -Force | Out-Null
Copy-Item config.yaml.sample (Join-Path $dir 'config.yaml')
Copy-Item policy.example.json (Join-Path $dir 'policy.json')
$env:GUARDIAN_CONFIG = Join-Path $dir 'config.yaml'
$env:GUARDIAN_POLICY = Join-Path $dir 'policy.json'
```

Use a private directory with access limited to your OS account and the Guardian process. On subsequent runs, reuse the existing files instead of copying the samples over them.

### 3.2 Configure VMware access

Edit the private `config.yaml`:

```yaml
vcenter_host: "vcenter.example.org"
vcenter_user: "guardian-reader"
vcenter_password: ""  # Supply privately or inject VCENTER_PASSWORD for native Python.
datacenter: ""
cluster: ""
datastore: ""
network: ""
insecure: false
```

Replace the example hostname and username. Set the VMware password privately and use actual inventory selections if needed. Keep TLS verification enabled. For native Python, the `VCENTER_*` environment variables override file values; see the [deployment reference](README_DOCKER.md#prepare). For the supplied Compose file, use the mounted private configuration. Never put a real password in the README, git or a shared shell command.

### 3.3 Create an MCP agent identity

Generate a high-entropy random key (at least 32 random bytes) in your secret manager. Store the original key there, then supply it to the MCP client using its secure variable mechanism. Put **only its SHA-256 digest** in `policy.json`.

To calculate the digest without writing the key into shell history, enter it interactively:

**Linux/macOS (Bash)**

```bash
read -rs -p 'Guardian key: ' GUARDIAN_KEY; echo
export GUARDIAN_KEY
.venv/bin/python -c 'import hashlib,os; print(hashlib.sha256(os.environ["GUARDIAN_KEY"].encode()).hexdigest())'
```

**Windows (PowerShell)**

```powershell
$secret = Read-Host 'Guardian key' -AsSecureString
$env:GUARDIAN_KEY = [Net.NetworkCredential]::new('', $secret).Password
.\.venv\Scripts\python.exe -c "import hashlib,os; print(hashlib.sha256(os.environ['GUARDIAN_KEY'].encode()).hexdigest())"
```

For Docker-only installations, after setting `GUARDIAN_KEY` privately in a Bash-compatible host session, substitute this command:

```sh
docker run --rm --network none -e GUARDIAN_KEY --entrypoint python guardian:local -c 'import hashlib,os; print(hashlib.sha256(os.environ["GUARDIAN_KEY"].encode()).hexdigest())'
```

Replace the placeholder in the private policy:

```json
{
  "roles": {
    "inventory": ["listNetworks", "listVMs"]
  },
  "agents": {
    "local-reader": {
      "role": "inventory",
      "key_sha256": "REPLACE_WITH_SHA256_HEX"
    }
  }
}
```

The sample role permits only two inventory tools. Assign a different key and explicit tool allowlist to every agent. Tool permissions do not restrict specific VMs or arguments; use separate VMware accounts/instances for distinct infrastructure boundaries.

## 4. Start Guardian and connect your MCP client

Choose **one** transport.

### A. Local STDIO (Python)

Your MCP client launches the server; do not run a separate background service. Configure its command and arguments using absolute paths:

| Platform | Executable |
| --- | --- |
| Linux/macOS | `/absolute/path/esxi-mcp-server/.venv/bin/python` |
| Windows | `C:\path\esxi-mcp-server\.venv\Scripts\python.exe` |

Arguments, in order:

```text
/absolute/path/esxi-mcp-server/server.py
--transport
stdio
--config
/absolute/private/path/config.yaml
--policy
/absolute/private/path/policy.json
```

On Windows, use the corresponding absolute Windows paths. Supply `GUARDIAN_KEY` securely to the process (do not add it to the arguments). See the [client examples](README_DOCKER.md#client-recipes-documentation-not-live-certification) for Claude Code, Claude Desktop and Cursor.

### B. Native Streamable HTTP (Python)

Start the server on loopback, for example port 8765.

**Linux/macOS:**

```sh
.venv/bin/python server.py --transport http --host 127.0.0.1 --port 8765 --config "$GUARDIAN_CONFIG" --policy "$GUARDIAN_POLICY"
```

**Windows:**

```powershell
.\.venv\Scripts\python.exe server.py --transport http --host 127.0.0.1 --port 8765 --config $env:GUARDIAN_CONFIG --policy $env:GUARDIAN_POLICY
```

For remote access, configure a trusted HTTPS reverse proxy to forward to that loopback address. Do not expose the unencrypted backend. See [proxy and transport details](README_DOCKER.md#prepare).

### C. Docker Compose (Streamable HTTP)

Use the private files created in Step 3. Set the desired loopback port:

```sh
export GUARDIAN_PORT=8765
```

On Windows PowerShell, use `$env:GUARDIAN_PORT = '8765'` instead.

```sh
docker compose config -q
docker compose build
docker compose run --rm --no-deps --entrypoint sh guardian -c 'test -r /run/config.yaml && test -r /run/policy.json'
docker compose up -d
docker compose ps
docker compose logs --tail 50 guardian
```

The readability check runs as the non-root container user and does not start Guardian. If it fails, grant that user read access to the two mounted files using appropriate host ACLs (on Docker Desktop, also check file sharing). Do not make secrets world-readable. The service publishes only to loopback.

For remote clients, put an HTTPS reverse proxy in front of the service. For Docker STDIO instead of Compose, see the [Docker reference](README_DOCKER.md#docker).

To stop the Compose service:

```sh
docker compose down
```

Stopping Guardian does not cancel VMware jobs.

## 5. Register your client and verify

| Client | Recommended connection |
| --- | --- |
| Codex, OpenClaw, APX | Streamable HTTP |
| Claude Code, Claude Desktop, Cursor | STDIO |
| Other MCP clients | STDIO, Streamable HTTP or legacy SSE |

For remote Streamable HTTP, use `https://guardian.example.org/mcp` (replace with your HTTPS endpoint). Send your agent key as the `X-API-Key` header on every request. Key-only HTTP also accepts a Bearer token; OAuth-enabled endpoints have different authentication rules. Legacy SSE uses `/sse` and its advertised message endpoint, both authenticated.

Open the [client configuration examples](README_DOCKER.md#client-recipes-documentation-not-live-certification), select your MCP client, and register with its own key.

1. Refresh the list of MCP tools. With the sample policy, only `listNetworks` and `listVMs` should appear.
2. Call `listNetworks` with `{}` against your read-only VMware account.
3. Confirm the returned inventory matches your environment. Check the audit log for the agent, role, tool and outcome.
4. Add further tools only after validating the account's VMware privileges and the actual tool schemas.

**Troubleshooting:**

| Symptom | Check |
| --- | --- |
| Server does not start | Python dependencies, config/policy paths, policy digest, required VMware host/user/password, DNS and certificate trust. |
| HTTP 401 | The original agent key is supplied on every request and its digest matches the policy; use the right transport endpoint. |
| Missing tools | The policy's exact case-sensitive allowlist; restart after editing and refresh discovery. |
| Container permission error | The two private mounted files are readable by the container user. |
| Remote connection fails | HTTPS proxy routing, certificate, backend loopback port and SSE buffering. |

## What Guardian can do

| Area | Examples |
| --- | --- |
| Inventory and monitoring | Inspect hosts, VMs, CPU, memory and datastore capacity. |
| VM lifecycle | Create VMs, manage power, hardware and snapshots. |
| Installation media | Upload an ISO, attach it and choose boot order. |
| Networking and storage | Inspect and manage supported adapters, switches, port groups and datastores. |
| Host administration | Inspect configuration and manage supported host services and settings. |

The MCP tool list on your running instance is authoritative. Review [advanced administration and upgrade notes](README_DOCKER.md#advanced-administration-and-upgrade-notes) before executing write operations. A preview is not a guarantee of success, and a submitted VMware task must be verified before retrying.

## Further reading

- [Deployment reference, OAuth, and client-specific examples](README_DOCKER.md)
- [Migrating from global authentication](README_DOCKER.md#migrating-from-global-authentication)
- [Verification and compatibility limits](README_DOCKER.md#verification-matrix)

The Python SDK transports were verified with synthetic inventory; third-party clients, OS-specific installation recipes and live VMware/OAuth deployments require validation in the target environment.

## License and credits

Based on [bright8192/esxi-mcp-server](https://github.com/bright8192/esxi-mcp-server). Distributed under the [MIT License](LICENSE).
