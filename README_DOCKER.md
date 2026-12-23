# Guardian deployment and client guide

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
