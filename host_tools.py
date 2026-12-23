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


def _ready_host(manager, host_name, capability):
    host = _host(manager, host_name)
    if host.runtime.connectionState != 'connected':
        raise ValueError('Host is not connected')
    if getattr(host.capability, capability, None) is not True:
        raise ValueError(f'Host does not advertise {capability}')
    return host


def _timeout(timeout):
    if type(timeout) is not int or not 0 <= timeout <= 2147483647:
        raise ValueError('timeout must be an integer from 0 to 2147483647 seconds')


def _inactive(host):
    vms = host.vm
    if vms is None or any(str(vm.runtime.powerState) != 'poweredOff' for vm in vms):
        raise ValueError('Operation blocked: powered-on, suspended or unknown VMs')


def enter_maintenance_mode(manager, host_name, timeout, evacuate_powered_off_vms, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _timeout(timeout)
    if type(evacuate_powered_off_vms) is not bool:
        raise ValueError('evacuate_powered_off_vms must be boolean')
    host = _ready_host(manager, host_name, 'maintenanceModeSupported')
    about = manager.content.about
    version = re.match(r'^(\d+)\.(\d+)', about.apiVersion or '')
    if not version or tuple(map(int, version.groups())) < (2, 5):
        raise ValueError('evacuate_powered_off_vms requires vSphere API 2.5 or later')
    if evacuate_powered_off_vms and (about.apiType != 'VirtualCenter' or
                                     not isinstance(host.parent, vim.ClusterComputeResource)):
        raise ValueError('Powered-off VM evacuation requires a vCenter cluster')
    result = {'host': host_name, 'dry_run': dry_run, 'changed': not host.runtime.inMaintenanceMode,
              'timeout': timeout, 'evacuate_powered_off_vms': evacuate_powered_off_vms,
              'warning': 'No VM shutdown. Requested evacuation depends on cluster resources and policies.'}
    if not result['changed']:
        return result
    _inactive(host)
    if dry_run:
        return result
    task = host.EnterMaintenanceMode_Task(timeout=timeout, evacuatePoweredOffVms=evacuate_powered_off_vms)
    result.update(status='submitted', task_id=task._moId)
    return result


def exit_maintenance_mode(manager, host_name, timeout, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _timeout(timeout)
    host = _ready_host(manager, host_name, 'maintenanceModeSupported')
    result = {'host': host_name, 'dry_run': dry_run, 'changed': bool(host.runtime.inMaintenanceMode),
              'timeout': timeout}
    if dry_run or not result['changed']:
        return result
    task = host.ExitMaintenanceMode_Task(timeout=timeout)
    result.update(status='submitted', task_id=task._moId,
                  warning='Inspect host task status before retrying.')
    return result


def reboot_host(manager, host_name, force, confirm=False, dry_run=True, confirm_host=None):
    _flags(confirm, dry_run)
    if type(force) is not bool:
        raise ValueError('force must be boolean')
    if (confirm_host is not None or not dry_run) and confirm_host != host_name:
        raise ValueError('Reboot requires confirm_host matching host_name exactly')
    host = _ready_host(manager, host_name, 'rebootSupported')
    if host.runtime.inMaintenanceMode is not True:
        raise ValueError('Host must already be in maintenance mode before reboot')
    _inactive(host)
    result = {'host': host_name, 'dry_run': dry_run, 'force': force, 'required_confirm_host': host_name,
              'warning': 'Reboot disconnects the host. Force may bypass server-side safety checks.'}
    if dry_run:
        return result
    task = host.RebootHost_Task(force=force)
    result.update(status='submitted', task_id=task._moId)
    return result


TIMEOUT = {'timeout': {'type': 'integer', 'minimum': 0, 'maximum': 2147483647,
                       'description': 'Timeout in seconds; 0 means no timeout.'}}
HOST = {'host_name': {'type': 'string', 'minLength': 1}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('setNTPConfig', 'Update NTP server list while preserving other time settings; does not start NTP service.', {**HOST, 'servers': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'uniqueItems': True, 'items': {'type': 'string'}}, **FLAGS}, ['host_name', 'servers'], set_ntp_config),
    ('manageHostService', 'Start, stop, or restart a host service; protected management services cannot be stopped or restarted.',
     {**HOST, 'service_key': {'type': 'string', 'minLength': 1},
      'action': {'type': 'string', 'enum': ['start', 'stop', 'restart']}, **FLAGS},
     ['host_name', 'service_key', 'action'], manage_host_service),
    ('enterMaintenanceMode', 'Require all VMs off; evacuation requires a vCenter cluster.',
     {**HOST, **TIMEOUT, 'evacuate_powered_off_vms': {'type': 'boolean'}, **FLAGS},
     ['host_name', 'timeout', 'evacuate_powered_off_vms'], enter_maintenance_mode),
    ('exitMaintenanceMode', 'Exit host maintenance mode.', {**HOST, **TIMEOUT, **FLAGS},
     ['host_name', 'timeout'], exit_maintenance_mode),
    ('rebootHost', 'Requires maintenance and all VMs off even with force. Repeat host_name as confirm_host to execute.',
     {**HOST, 'force': {'type': 'boolean'}, 'confirm_host': {'type': 'string', 'minLength': 1}, **FLAGS},
     ['host_name', 'force'], reboot_host),
]
