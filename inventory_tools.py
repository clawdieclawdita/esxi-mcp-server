"""Read-only VMware inventory tools, scoped to an explicit object name."""
from pyVmomi import vim
from network_tools import _host, _vm, _nonempty


def _datastore(manager, datastore_name):
    _nonempty(datastore_name, 'datastore_name')
    matches = [ds for ds in (manager.datacenter_obj.datastore or []) if ds.name == datastore_name]
    if len(matches) != 1:
        raise ValueError('Datastore not found or name ambiguous')
    return matches[0]


def get_vm_info(manager, vm_name):
    vm = _vm(manager, vm_name)
    cfg, runtime = vm.config, vm.runtime
    if cfg is None:
        raise ValueError('VM configuration unavailable')
    return {'name': vm.name, 'id': vm._moId, 'power_state': str(runtime.powerState),
            'host': runtime.host.name if runtime.host else None,
            'cpu_count': cfg.hardware.numCPU, 'memory_mb': cfg.hardware.memoryMB,
            'guest_id': cfg.guestId, 'annotation': cfg.annotation}


def list_vm_disks(manager, vm_name):
    vm = _vm(manager, vm_name)
    return [{'key': d.key, 'label': d.deviceInfo.label if d.deviceInfo else None,
             'capacity_bytes': getattr(d, 'capacityInBytes', None) or d.capacityInKB * 1024,
             'backing_file': getattr(d.backing, 'fileName', None),
             'thin_provisioned': getattr(d.backing, 'thinProvisioned', None)}
            for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk)]


def get_vm_storage_usage(manager, vm_name):
    vm = _vm(manager, vm_name)
    storage = vm.summary.storage
    if storage is None:
        return {'committed_bytes': None, 'uncommitted_bytes': None, 'unshared_bytes': None}
    return {'committed_bytes': storage.committed, 'uncommitted_bytes': storage.uncommitted,
            'unshared_bytes': storage.unshared}


def list_datastores(manager):
    return [{'name': ds.name, 'id': ds._moId, 'accessible': ds.summary.accessible,
             'capacity_bytes': ds.summary.capacity, 'free_bytes': ds.summary.freeSpace}
            for ds in (manager.datacenter_obj.datastore or [])]


def get_datastore_usage(manager, datastore_name):
    ds = _datastore(manager, datastore_name)
    s = ds.summary
    return {'name': ds.name, 'id': ds._moId, 'accessible': s.accessible,
            'capacity_bytes': s.capacity, 'free_bytes': s.freeSpace,
            'uncommitted_bytes': s.uncommitted}


def get_vm_tools_status(manager, vm_name):
    vm = _vm(manager, vm_name)
    guest = vm.guest
    if guest is None:
        return {'status': None, 'running_status': None, 'version_status': None}
    return {'status': str(guest.toolsStatus) if guest.toolsStatus is not None else None,
            'running_status': str(guest.toolsRunningStatus) if guest.toolsRunningStatus is not None else None,
            'version_status': str(guest.toolsVersionStatus2) if guest.toolsVersionStatus2 is not None else None}


def list_vm_ips(manager, vm_name):
    vm = _vm(manager, vm_name)
    guest = vm.guest
    if guest is None:
        return []
    return [{'network': n.network, 'mac': n.macAddress, 'ip_addresses': list(n.ipAddress or [])}
            for n in (guest.net or [])]


def get_vm_performance(manager, vm_name):
    vm = _vm(manager, vm_name)
    q = vm.summary.quickStats
    return {'cpu_mhz': q.overallCpuUsage, 'guest_memory_mb': q.guestMemoryUsage,
            'host_memory_mb': q.hostMemoryUsage,
            'note': 'QuickStats instant values; network and disk throughput are not included.'}


def get_host_info(manager, host_name):
    host = _host(manager, host_name, allow_ip=True)
    s = host.summary
    return {'name': host.name, 'id': host._moId,
            'product': s.config.product.fullName,
            'cpu_model': s.hardware.cpuModel, 'cpu_cores': s.hardware.numCpuCores,
            'memory_bytes': s.hardware.memorySize,
            'connection_state': str(s.runtime.connectionState),
            'maintenance_mode': s.runtime.inMaintenanceMode}


def get_host_stats(manager, host_name):
    host = _host(manager, host_name, allow_ip=True)
    q = host.summary.quickStats
    return {'cpu_mhz': q.overallCpuUsage, 'memory_mb': q.overallMemoryUsage,
            'uptime_seconds': q.uptime, 'note': 'Host QuickStats instant values.'}


def get_host_time(manager, host_name):
    host = _host(manager, host_name, allow_ip=True)
    return {'host': host.name, 'time': host.configManager.dateTimeSystem.QueryDateTime().isoformat()}


def get_ntp_config(manager, host_name):
    host = _host(manager, host_name, allow_ip=True)
    cfg = host.configManager.dateTimeSystem.dateTimeInfo
    ntp = cfg.ntpConfig
    return {'host': host.name, 'servers': list(ntp.server or []) if ntp else [],
            'timezone': cfg.timeZone.name if cfg.timeZone else None}


def list_host_services(manager, host_name):
    host = _host(manager, host_name, allow_ip=True)
    system = host.configManager.serviceSystem
    return [{'key': s.key, 'label': s.label, 'running': s.running, 'policy': s.policy}
            for s in (system.serviceInfo.service or [])]


HOST = {'host_name': {'type': 'string', 'minLength': 1}}
VM = {'vm_name': {'type': 'string', 'minLength': 1}}
DS = {'datastore_name': {'type': 'string', 'minLength': 1}}
TOOLS = [
    ('getVMInfo', 'Retrieve VM configuration and runtime summary.', VM, ['vm_name'], get_vm_info),
    ('listVMDisks', 'List VM virtual disks and backing paths.', VM, ['vm_name'], list_vm_disks),
    ('getVMStorageUsage', 'Get VM summary storage usage in bytes.', VM, ['vm_name'], get_vm_storage_usage),
    ('listDatastores', 'List datastores in the configured datacenter.', {}, [], list_datastores),
    ('getDatastoreUsage', 'Get capacity and uncommitted bytes for a named datastore.', DS, ['datastore_name'], get_datastore_usage),
    ('getVMToolsStatus', 'Get VMware Tools status reported by the guest.', VM, ['vm_name'], get_vm_tools_status),
    ('listVMIPs', 'List guest-reported network addresses.', VM, ['vm_name'], list_vm_ips),
    ('getVMPerformance', 'Get current CPU and memory QuickStats; not network throughput.', VM, ['vm_name'], get_vm_performance),
    ('getHostInfo', 'Get host hardware, product, and runtime summary.', HOST, ['host_name'], get_host_info),
    ('getHostStats', 'Get host current QuickStats.', HOST, ['host_name'], get_host_stats),
    ('getHostTime', 'Query the host system clock.', HOST, ['host_name'], get_host_time),
    ('getNTPConfig', 'Get the host NTP servers and timezone.', HOST, ['host_name'], get_ntp_config),
    ('listHostServices', 'List host services and running state.', HOST, ['host_name'], list_host_services),
]
