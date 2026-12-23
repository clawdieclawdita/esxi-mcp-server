"""Explicit HTTPS upload of a local ISO to the configured VMware endpoint.

Files are restricted to MCP_UPLOAD_DIR (default /app/uploads); this module does
not configure or mount that directory. No redirect, proxy, or credentials in logs.
"""
import http.client
import http.cookies
import ipaddress
import os
from pathlib import Path
import re
import ssl
import stat
from urllib.parse import quote, urlencode
from inventory_tools import _datastore
from vm_tools import _flags


def _host_name(host):
    if not isinstance(host, str) or not host or host != host.strip():
        raise ValueError('Invalid configured VMware host')
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if not re.fullmatch(r'[A-Za-z0-9.-]+', host):
        raise ValueError('Configured VMware host must be a hostname or IP, without URL or port')
    return host


def _remote_path(path):
    if not isinstance(path, str) or path.startswith('/') or '\\' in path or not path.lower().endswith('.iso'):
        raise ValueError('remote_path must be a relative .iso path')
    if any(part in ('', '.', '..') for part in path.split('/')):
        raise ValueError('remote_path contains invalid components')
    return path


def _open_iso(local_path):
    if not isinstance(local_path, str) or not local_path.lower().endswith('.iso'):
        raise ValueError('local_path must name an ISO file')
    base = Path(os.environ.get('MCP_UPLOAD_DIR', '/app/uploads')).resolve(strict=True)
    source = Path(local_path)
    if not source.is_absolute():
        source = base / source
    if source.is_symlink():
        raise ValueError('Symlink sources are not allowed')
    resolved = source.resolve(strict=True)
    if not resolved.is_relative_to(base) or resolved == base:
        raise ValueError('ISO source must be inside the configured upload directory')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(resolved, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
            raise ValueError('ISO source must be a nonempty regular file')
        if info.st_size > 32 * 1024**3:
            raise ValueError('ISO source exceeds 32 GiB upload limit')
        return os.fdopen(fd, 'rb'), info.st_size
    except BaseException:
        os.close(fd)
        raise


def _session_cookie(manager):
    raw = manager.si._stub.cookie
    if not isinstance(raw, str) or '\r' in raw or '\n' in raw:
        raise ValueError('VMware session cookie unavailable or invalid')
    jar = http.cookies.SimpleCookie()
    jar.load(raw)
    token = jar.get('vmware_soap_session')
    if token is None or not token.value:
        raise ValueError('VMware SOAP session cookie unavailable')
    return 'vmware_soap_session=' + token.coded_value


def upload_iso(manager, datastore_name, local_path, remote_path, confirm=False, acknowledge_overwrite=False, dry_run=True):
    _flags(confirm, dry_run)
    if type(acknowledge_overwrite) is not bool:
        raise ValueError('acknowledge_overwrite must be boolean')
    remote_path = _remote_path(remote_path)
    ds = _datastore(manager, datastore_name)
    if not ds.summary.accessible:
        raise ValueError('Datastore is inaccessible')
    host = _host_name(manager.config.vcenter_host)
    dc_name = manager.datacenter_obj.name
    if not isinstance(dc_name, str) or not dc_name:
        raise ValueError('Datacenter name unavailable')
    handle, size = _open_iso(local_path)
    with handle:
        result = {'datastore': datastore_name, 'remote_path': remote_path, 'size_bytes': size,
                  'dry_run': dry_run,
                  'warning': 'PUT may overwrite an existing destination; upload integrity is not independently verified.'}
        if dry_run:
            return result
        if not acknowledge_overwrite:
            raise ValueError('acknowledge_overwrite=true required: upload may overwrite destination')
        cookie = _session_cookie(manager)
        url_path = '/folder/' + quote(remote_path, safe='/') + '?' + urlencode({'dcPath': dc_name, 'dsName': datastore_name})
        context = ssl._create_unverified_context() if manager.config.insecure else ssl.create_default_context()
        connection = http.client.HTTPSConnection(host, timeout=120, context=context)
        try:
            connection.request('PUT', url_path, body=handle,
                               headers={'Content-Type': 'application/octet-stream', 'Content-Length': str(size), 'Cookie': cookie})
            response = connection.getresponse()
            status = response.status
            response.read(4096)
        finally:
            connection.close()
        if not 200 <= status < 300:
            raise RuntimeError(f'ISO upload failed with HTTP status {status}; destination state may be partial')
        result.update(status='uploaded_unverified', http_status=status)
        return result


FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('uploadISO', 'Upload a local ISO from MCP_UPLOAD_DIR to a datastore via HTTPS; explicit overwrite acknowledgment required.',
     {'datastore_name': {'type': 'string', 'minLength': 1}, 'local_path': {'type': 'string', 'minLength': 1},
      'remote_path': {'type': 'string', 'minLength': 1}, 'acknowledge_overwrite': {'type': 'boolean', 'default': False}, **FLAGS},
     ['datastore_name', 'local_path', 'remote_path'], upload_iso),
]
