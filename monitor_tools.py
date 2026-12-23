"""Bounded read-only operational and topology views."""
from pyVmomi import vim
from network_tools import _host, _network, _groups, _switches


def _limit(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError('limit must be an integer from 1 to 100')


def _time(value):
    return value.isoformat() if value else None


def get_host_health(manager, host_name):
    host = _host(manager, host_name)
    runtime = host.runtime.healthSystemRuntime
    if runtime is None or runtime.systemHealthInfo is None:
        return {'host': host_name, 'available': False, 'sensors': None}
    sensors = []
    for item in (runtime.systemHealthInfo.numericSensorInfo or []):
        sensors.append({'name': item.name, 'type': item.sensorType, 'reading': item.currentReading,
                        'unit_modifier': item.unitModifier, 'base_units': item.baseUnits,
                        'rate_units': item.rateUnits, 'status': item.healthState.key if item.healthState else None,
                        'timestamp': _time(item.timeStamp)})
    return {'host': host_name, 'available': True, 'sensors': sensors,
            'warning': 'Sensors depend on hardware and ESXi provider support; absence is not proof of health.'}


def list_events(manager, host_name, limit=25):
    _limit(limit)
    host = _host(manager, host_name)
    em = manager.content.eventManager
    if em is None:
        raise ValueError('Event manager unavailable')
    scope = vim.event.EventFilterSpec.ByEntity(entity=host, recursion='self')
    filt = vim.event.EventFilterSpec(entity=scope, maxCount=limit, disableFullMessage=True)
    events = em.QueryEvents(filter=filt)
    return [{'key': event.key, 'type': type(event).__name__, 'created': _time(event.createdTime),
             'user': event.userName} for event in (events or [])][:limit]


def list_tasks(manager, limit=25):
    _limit(limit)
    tm = manager.content.taskManager
    if tm is None:
        raise ValueError('Task manager unavailable')
    tasks = []
    for task in (tm.recentTask or [])[-limit:]:
        info = task.info
        tasks.append({'task_id': task._moId, 'name': info.descriptionId, 'entity': info.entityName,
                      'state': str(info.state), 'progress': info.progress,
                      'queued': _time(info.queueTime), 'started': _time(info.startTime),
                      'completed': _time(info.completeTime)})
    return {'tasks': tasks, 'warning': 'recentTask is a bounded server-provided list, not a complete history.'}


def list_alarms(manager, host_name):
    host = _host(manager, host_name)
    states = host.triggeredAlarmState
    if states is None:
        return {'host': host_name, 'available': False, 'alarms': None,
                'warning': 'Alarm state unavailable; standalone ESXi may not support vCenter alarms.'}
    return {'host': host_name, 'available': True,
            'alarms': [{'alarm_id': a.alarm._moId if a.alarm else None,
                        'entity_id': a.entity._moId if a.entity else None,
                        'status': str(a.overallStatus), 'time': _time(a.time),
                        'acknowledged': a.acknowledged} for a in states]}


def find_idle_vms(manager, host_name, max_cpu_mhz, max_guest_memory_mb):
    for value in (max_cpu_mhz, max_guest_memory_mb):
        if type(value) is not int or value < 0:
            raise ValueError('thresholds must be non-negative integers')
    host = _host(manager, host_name)
    results, unknown = [], []
    for vm in (host.vm or []):
        if str(vm.runtime.powerState) != 'poweredOn':
            continue
        stats = vm.summary.quickStats if vm.summary else None
        if stats is None or stats.overallCpuUsage is None or stats.guestMemoryUsage is None:
            unknown.append(vm.name)
            continue
        if stats.overallCpuUsage <= max_cpu_mhz and stats.guestMemoryUsage <= max_guest_memory_mb:
            results.append({'name': vm.name, 'id': vm._moId, 'cpu_mhz': stats.overallCpuUsage,
                            'guest_memory_mb': stats.guestMemoryUsage})
    return {'host': host_name, 'candidates': results, 'unknown': unknown,
            'warning': 'Instantaneous CPU and guest memory only; no historical, network, or disk activity. These are candidates, not proof of idleness.'}


def get_infrastructure_report(manager, host_name):
    host = _host(manager, host_name)
    summary = host.summary
    vms = [{'name': vm.name, 'id': vm._moId, 'power_state': str(vm.runtime.powerState)} for vm in (host.vm or [])]
    datastores = [{'name': ds.name, 'id': ds._moId, 'capacity_bytes': ds.summary.capacity,
                   'free_bytes': ds.summary.freeSpace, 'accessible': ds.summary.accessible}
                  for ds in (host.datastore or [])]
    return {'host': host_name, 'host_id': host._moId, 'product': summary.config.product.fullName,
            'connection_state': str(summary.runtime.connectionState), 'vms': vms, 'datastores': datastores,
            'warning': 'Inventory is scoped to one host and is a point-in-time view.'}


def get_network_topology(manager, host_name):
    host = _host(manager, host_name)
    net = _network(host)
    switches = [{'name': s.name, 'uplinks': list(s.pnic or [])} for s in _switches(net)]
    groups = [{'name': p.spec.name, 'switch': p.spec.vswitchName, 'vlan_id': p.spec.vlanId} for p in _groups(net)]
    vms, unknown = [], []
    for vm in (host.vm or []):
        if vm.config is None:
            unknown.append(vm.name)
            continue
        adapters = [{'key': d.key, 'network': getattr(d.backing, 'deviceName', None)}
                    for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]
        vms.append({'name': vm.name, 'id': vm._moId, 'adapters': adapters})
    return {'host': host_name, 'switches': switches, 'portgroups': groups, 'vms': vms,
            'unknown_vms': unknown,
            'warning': 'Only standard switch/port-group topology is mapped; distributed and opaque backing may not resolve.'}


HOST = {'host_name': {'type': 'string', 'minLength': 1}}
LIMIT = {'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 25}}
TOOLS = [
    ('getHostHealth', 'List available hardware health sensors without inferring health from absent sensors.', HOST, ['host_name'], get_host_health),
    ('listEvents', 'Query bounded recent events on a named host; full messages are omitted.', {**HOST, **LIMIT}, ['host_name'], list_events),
    ('listTasks', 'List bounded recent tasks visible to the account.', LIMIT, [], list_tasks),
    ('listAlarms', 'List triggered host alarms when supported.', HOST, ['host_name'], list_alarms),
    ('findIdleVMs', 'Find candidates using instant CPU and guest-memory thresholds, not historical idleness.', {**HOST, 'max_cpu_mhz': {'type': 'integer', 'minimum': 0}, 'max_guest_memory_mb': {'type': 'integer', 'minimum': 0}}, ['host_name', 'max_cpu_mhz', 'max_guest_memory_mb'], find_idle_vms),
    ('getInfrastructureReport', 'Summarize a single host, its VMs and datastores.', HOST, ['host_name'], get_infrastructure_report),
    ('getNetworkTopology', 'Map standard vSwitches, port groups and VM NICs on a host.', HOST, ['host_name'], get_network_topology),
]
