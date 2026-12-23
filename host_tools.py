"""Guarded ESXi host service and maintenance operations."""
import copy
import ipaddress
import re
from pyVmomi import vim
from network_tools import _host, _nonempty
from vm_tools import _flags


# Never stop/restart these management services through this interface.
_PROTECTED = {'hostd', 'vpxa'}


def _valid_server(value):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 253:
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        pass
    labels = value.rstrip('.').split('.')
    return all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label) for label in labels)


def set_ntp_config(manager, host_name, servers, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if not isinstance(servers, list) or not 1 <= len(servers) <= 8 or not all(_valid_server(s) for s in servers):
        raise ValueError('Provide between 1 and 8 valid NTP hostnames or IP addresses')
    if len({s.lower().rstrip('.') for s in servers}) != len(servers):
        raise ValueError('Duplicate NTP servers are not allowed')
    host = _host(manager, host_name)
    system = host.configManager.dateTimeSystem
    current = system.dateTimeInfo
    if current is None:
        raise ValueError('Current date/time configuration unavailable')
    previous = list(current.ntpConfig.server or []) if current.ntpConfig else []
    result = {'host': host_name, 'previous_servers': previous, 'servers': list(servers),
              'changed': previous != servers, 'dry_run': dry_run,
              'warning': 'NTP service state and policy are not changed; check synchronization separately.'}
    if dry_run or previous == servers:
        return result
    spec = copy.deepcopy(current)
    if spec.ntpConfig is None:
        spec.ntpConfig = vim.host.NtpConfig()
    spec.ntpConfig.server = servers
    system.UpdateDateTimeConfig(config=spec)
    result['status'] = 'request_completed'
    return result


def manage_host_service(manager, host_name, service_key, action, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(service_key, 'service_key')
    if action not in ('start', 'stop', 'restart'):
        raise ValueError('action must be start, stop or restart')
    if service_key.lower() in _PROTECTED and action in ('stop', 'restart'):
        raise ValueError('Cannot stop or restart a protected management service')
    host = _host(manager, host_name)
    system = host.configManager.serviceSystem
    matches = [s for s in (system.serviceInfo.service or []) if s.key == service_key]
    if len(matches) != 1:
        raise ValueError('Service not found or ambiguous')
    running = matches[0].running
    changed = not ((action == 'start' and running) or (action == 'stop' and not running))
    result = {'host': host_name, 'service': service_key, 'action': action,
              'previous_running': running, 'changed': changed, 'dry_run': dry_run}
    if dry_run or not changed:
        return result
    if action == 'start':
        system.StartService(id=service_key)
    elif action == 'stop':
        system.StopService(id=service_key)
    else:
        system.RestartService(id=service_key)
    result['status'] = 'request_completed'
    result['warning'] = 'Recheck service state; its policy was not modified.'
    return result


def enter_maintenance_mode(manager, host_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    host = _host(manager, host_name)
    if host.runtime.inMaintenanceMode:
        return {'host': host_name, 'dry_run': dry_run, 'changed': False}
    active = [vm.name for vm in (host.vm or []) if str(vm.runtime.powerState) != 'poweredOff']
    if active:
        raise ValueError('Maintenance blocked: host has powered-on or suspended VMs')
    result = {'host': host_name, 'dry_run': dry_run, 'changed': True,
              'warning': 'No VMs will be automatically powered off or evacuated.'}
    if dry_run:
        return result
    task = host.EnterMaintenanceMode_Task(timeout=0, evacuatePoweredOffVms=False)
    result.update(status='submitted', task_id=task._moId)
    return result


def exit_maintenance_mode(manager, host_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    host = _host(manager, host_name)
    changed = bool(host.runtime.inMaintenanceMode)
    result = {'host': host_name, 'dry_run': dry_run, 'changed': changed}
    if dry_run or not changed:
        return result
    task = host.ExitMaintenanceMode_Task(timeout=0)
    result.update(status='submitted', task_id=task._moId,
                  warning='Inspect host task status before retrying.')
    return result


def reboot_host(manager, host_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    host = _host(manager, host_name)
    if not host.runtime.inMaintenanceMode:
        raise ValueError('Host must already be in maintenance mode before reboot')
    active = [vm.name for vm in (host.vm or []) if str(vm.runtime.powerState) != 'poweredOff']
    if active:
        raise ValueError('Reboot blocked: host has powered-on or suspended VMs')
    result = {'host': host_name, 'dry_run': dry_run,
              'warning': 'Reboot disconnects the host; force is always false.'}
    if dry_run:
        return result
    task = host.RebootHost_Task(force=False)
    result.update(status='submitted', task_id=task._moId)
    return result


HOST = {'host_name': {'type': 'string', 'minLength': 1}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('setNTPConfig', 'Update NTP server list while preserving other time settings; does not start NTP service.', {**HOST, 'servers': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'uniqueItems': True, 'items': {'type': 'string'}}, **FLAGS}, ['host_name', 'servers'], set_ntp_config),
    ('manageHostService', 'Start, stop, or restart a host service; protected management services cannot be stopped or restarted.',
     {**HOST, 'service_key': {'type': 'string', 'minLength': 1},
      'action': {'type': 'string', 'enum': ['start', 'stop', 'restart']}, **FLAGS},
     ['host_name', 'service_key', 'action'], manage_host_service),
    ('enterMaintenanceMode', 'Enter maintenance only if all host VMs are powered off; never evacuates VMs.',
     {**HOST, **FLAGS}, ['host_name'], enter_maintenance_mode),
    ('exitMaintenanceMode', 'Exit host maintenance mode.', {**HOST, **FLAGS}, ['host_name'], exit_maintenance_mode),
    ('rebootHost', 'Reboot only a host already in maintenance mode, never forcing.', {**HOST, **FLAGS}, ['host_name'], reboot_host),
]
