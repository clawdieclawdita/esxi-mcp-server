"""Guardian transport boundary. No credentials or requests in audit events."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import quote_plus, urlencode, urlsplit
from http.client import HTTPSConnection

from mcp.server.sse import SseServerTransport
from mcp.server.stdio import stdio_server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.requests import Request
from starlette.responses import Response, JSONResponse


@dataclass(frozen=True)
class Agent:
    name: str
    role: str
    tools: frozenset[str]


current = ContextVar('guardian_agent', default=None)


def audit(event, tool=None):
    agent = current.get()
    print(json.dumps(dict(ts=time.time(), event=event, tool=tool,
                          agent=agent.name if agent else None,
                          role=agent.role if agent else None)), file=sys.stderr, flush=True)


def https(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or not url.isascii()
            or any(c.isspace() or c in '\\"' for c in url)):
        raise ValueError('Expected HTTPS URL without credentials, query or fragment')
    return parsed


class Policy:
    def __init__(self, data, catalog):
        self.keys = {}
        self.clients = {}
        roles = data['roles']
        for name, spec in data['agents'].items():
            role = spec['role']
            tools = roles[role]
            if not all(re.fullmatch('[a-zA-Z0-9_.-]{1,64}', x) for x in (name, role)):
                raise ValueError('Invalid agent or role')
            if not isinstance(tools, list) or not tools or set(tools) - catalog:
                raise ValueError('Invalid role allowlist')
            agent = Agent(name, role, frozenset(tools))
            if 'key_sha256' in spec:
                digest = spec['key_sha256']
                if not re.fullmatch('[a-f0-9]{64}', digest) or digest in self.keys:
                    raise ValueError('Invalid or duplicate digest')
                self.keys[digest] = agent
            elif 'client_id' in spec:
                client = spec['client_id']
                if not isinstance(client, str) or not client or client in self.clients:
                    raise ValueError('Invalid or duplicate OAuth client')
                self.clients[client] = agent
            else:
                raise ValueError('Missing agent credential')
        if not self.keys and not self.clients:
            raise ValueError('No agents')
        self.oauth = data.get('oauth')
        if self.clients or self.oauth is not None:
            for field in ('issuer', 'resource', 'introspection'):
                https(self.oauth[field])
            if https(self.oauth['resource']).path != '/mcp' or not self.oauth['client_id'] or not os.getenv('GUARDIAN_CLIENT_SECRET'):
                raise ValueError('OAuth requires /mcp resource and introspection credentials')

    def key(self, value):
        digest = hashlib.sha256(value.encode()).hexdigest()
        return next((a for d, a in self.keys.items() if value and hmac.compare_digest(d, digest)), None)

    def introspect(self, token):
        endpoint = https(self.oauth['introspection'])
        basic = quote_plus(self.oauth['client_id']) + ':' + quote_plus(os.environ['GUARDIAN_CLIENT_SECRET'])
        auth = base64.b64encode(basic.encode()).decode()
        conn = HTTPSConnection(endpoint.hostname, endpoint.port, timeout=5)
        try:
            conn.request('POST', endpoint.path or '/', urlencode({'token': token}),
                         {'Authorization': 'Basic ' + auth, 'Content-Type': 'application/x-www-form-urlencoded'})
            response = conn.getresponse()
            if response.status != 200:
                return None
            return json.loads(response.read(65536))
        finally:
            conn.close()

    def bearer(self, token):
        claims = self.introspect(token)
        now = time.time()
        if (not isinstance(claims, dict) or claims.get('active') is not True
                or claims.get('iss') != self.oauth['issuer']
                or claims.get('aud') != self.oauth['resource']
                or type(claims.get('exp')) is not int or not claims['exp'] > now
                or not claims.get('nbf', 0) <= now
                or 'guardian' not in claims.get('scope', '').split()):
            return None
        return self.clients.get(claims.get('client_id'))


async def stdio(server, agent):
    if not agent:
        raise PermissionError('Invalid local agent')
    marker = current.set(agent)
    try:
        async with stdio_server() as streams:
            await server.run(*streams, server.create_initialization_options())
    finally:
        current.reset(marker)


class Gateway:
    def __init__(self, server, policy):
        self.server = server
        self.policy = policy
        self.sse = {a: SseServerTransport('/sse/messages') for a in policy.keys.values()}
        self.http = StreamableHTTPSessionManager(server, stateless=True)

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            await receive()
            async with self.http.run():
                await send({'type': 'lifespan.startup.complete'})
                await receive()
            await send({'type': 'lifespan.shutdown.complete'})
            return
        req = Request(scope, receive)
        path = scope['path']
        oauth = self.policy.oauth
        if 'origin' in req.headers:
            return await Response(status_code=403)(scope, receive, send)
        if oauth and path in ('/.well-known/oauth-protected-resource/mcp', '/.well-known/oauth-protected-resource'):
            return await JSONResponse(dict(resource=oauth['resource'], authorization_servers=[oauth['issuer']],
                                           scopes_supported=['guardian']))(scope, receive, send)
        keys = req.headers.getlist('x-api-key')
        auth = req.headers.getlist('authorization')
        agent = None
        if len(keys) + len(auth) == 1:
            if keys:
                agent = self.policy.key(keys[0])
            elif auth[0].lower().startswith('bearer '):
                token = auth[0][7:]
                # On mixed deployments Bearer is exclusively OAuth on /mcp.
                if not oauth or path != '/mcp':
                    agent = self.policy.key(token)
                elif token:
                    try:
                        agent = await asyncio.to_thread(self.policy.bearer, token)
                    except Exception:
                        audit('introspection_error')
        if not agent:
            audit('unauthorized')
            challenge = 'Bearer'
            if oauth and path == '/mcp':
                challenge += ' resource_metadata="' + oauth['resource'][:-4] + '/.well-known/oauth-protected-resource/mcp", scope="guardian"'
            return await Response(status_code=401, headers={'WWW-Authenticate': challenge})(scope, receive, send)
        marker = current.set(agent)
        try:
            if path == '/mcp':
                return await self.http.handle_request(scope, receive, send)
            if path == '/sse' and req.method == 'GET':
                async with self.sse[agent].connect_sse(scope, receive, send) as streams:
                    return await self.server.run(*streams, self.server.create_initialization_options())
            if path == '/sse/messages' and req.method == 'POST':
                return await self.sse[agent].handle_post_message(scope, receive, send)
            await Response(status_code=404)(scope, receive, send)
        finally:
            current.reset(marker)
