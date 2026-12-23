"""Run SDK clients only against a fake manager and an ephemeral loopback listener."""
import asyncio
import hashlib
import os
import secrets
import socket
import sys
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
import uvicorn
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
import guardian
import server

server.manager = SimpleNamespace(datacenter_obj=SimpleNamespace(network=[]))


def local(event, args):
    if event == 'socket.connect' and args[0].family != socket.AF_UNIX and args[1][0] != '127.0.0.1':
        raise AssertionError('non-local connection')


sys.addaudithook(local)


async def check(streams, tools):
    async with ClientSession(*streams) as session:
        await session.initialize()
        assert {t.name for t in (await session.list_tools()).tools} == tools
        result = await session.call_tool('listNetworks', {})
        assert not result.is_error and result.content[0].text == '[]'
        assert (await session.call_tool('deleteVM', {'name': 'never-log-this'})).is_error


async def main():
    key, other = secrets.token_hex(32), secrets.token_hex(32)
    tools = {'listNetworks'}
    os.environ['GUARDIAN_CLIENT_SECRET'] = secrets.token_hex(32)
    oauth = dict(issuer='https://as.invalid', resource='https://guardian.invalid/mcp',
                 introspection='https://as.invalid/check', client_id='resource')
    policy = guardian.Policy(dict(roles=dict(reader=list(tools), probe=['authenticate']), oauth=oauth,
        agents=dict(first=dict(role='reader', key_sha256=hashlib.sha256(key.encode()).hexdigest()),
                    second=dict(role='probe', key_sha256=hashlib.sha256(other.encode()).hexdigest()),
                    third=dict(role='reader', client_id='client'))), server.CATALOG)
    params = StdioServerParameters(command=sys.executable, args=['-B', __file__, 'child'],
                                   env={'PYTHONPATH': os.environ.get('PYTHONPATH', '')})
    async with stdio_client(params) as streams:
        await check(streams, tools)
    print('STDIO OK')
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    url = 'http://127.0.0.1:%d' % sock.getsockname()[1]
    config = uvicorn.Config(guardian.Gateway(server.mcp_server, policy), ws='none', access_log=False, log_level='error')
    service = uvicorn.Server(config)
    task = asyncio.create_task(service.serve(sockets=[sock]))
    try:
        while not service.started:
            if task.done():
                await task
                raise RuntimeError('startup failed')
            await asyncio.sleep(.01)
        headers = {'X-API-Key': key}
        async with httpx2.AsyncClient(trust_env=False) as client:
            for path in ['/sse', '/sse/messages', '/mcp']:
                assert (await client.get(url + path)).status_code == 401
            assert (await client.post(url + '/mcp', headers={'X-API-Key': 'invalid'})).status_code == 401
            assert (await client.get(url + '/mcp', headers={**headers, 'Origin': 'https://bad.invalid'})).status_code == 403
            assert 'resource_metadata' in (await client.get(url + '/mcp')).headers['www-authenticate']
            assert (await client.get(url + '/.well-known/oauth-protected-resource/mcp')).json()['resource'] == oauth['resource']
            client.headers.update(headers)
            async with streamable_http_client(url + '/mcp', http_client=client) as streams:
                await check(streams, tools)
            print('Streamable HTTP OK')
            client.headers.pop('X-API-Key')
            client.headers['Authorization'] = 'Bearer test-token'
            claims = dict(active=True, iss=oauth['issuer'], aud=oauth['resource'], exp=4102444800, scope='guardian', client_id='client')
            with patch.object(policy, 'introspect', return_value=claims):
                async with streamable_http_client(url + '/mcp', http_client=client) as streams:
                    await check(streams, tools)
                for k, v in dict(iss='wrong', active=False, aud='wrong', exp=1, scope='other', client_id='unknown').items():
                    with patch.dict(claims, {k:v}):
                        assert (await client.post(url + '/mcp')).status_code == 401
            print('OAuth mock OK')
        sessions = []
        async with sse_client(url + '/sse', headers=headers, on_session_created=sessions.append) as streams:
            await check(streams, tools)
            async with httpx2.AsyncClient(trust_env=False) as client:
                r = await client.post(url + '/sse/messages?session_id=' + sessions[0], headers={'X-API-Key':other}, json={})
                assert r.status_code in (403, 404), r.status_code
        print('SSE and session isolation OK')
    finally:
        service.should_exit = True
        await task


if __name__ == '__main__':
    if sys.argv[1:] == ['child']:
        asyncio.run(guardian.stdio(server.mcp_server, guardian.Agent('child', 'reader', frozenset(['listNetworks']))))
    else:
        asyncio.run(asyncio.wait_for(main(), 35))
