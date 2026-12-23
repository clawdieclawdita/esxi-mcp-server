"""Standard vSwitch operations. No connections are opened by this module.

All changes are opt-in (dry_run=False). Calls are scoped to an explicitly named
host; a duplicate inventory name is an error, never a first-match selection.
"""
from pyVmomi import vim


def _nonempty(value, field):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f'{field} must be a nonempty, trimmed string')
    return value


class HostLookupError(ValueError):
    """Safe to return as an MCP tool error."""


def _has_ip(host, address):
    config = host.config
    if not config or not config.network:
        raise HostLookupError('Cannot verify host IPs. Use the exact inventory name.')
    return any(nic.spec.ip and nic.spec.ip.ipAddress == address
               for nic in config.network.vnic or [])


def _host(manager, name, *, allow_ip=False):
    _nonempty(name, 'host_name')
    view = manager.content.viewManager.CreateContainerView(manager.content.rootFolder, [vim.HostSystem], True)
    try:
        hosts = view.view
        matches = [host for host in hosts if host.name == name]
        if allow_ip and not matches:
            from ipaddress import IPv4Address
            try:
                address = IPv4Address(name)
            except ValueError:
                pass
            else:
                matches = [host for host in hosts if _has_ip(host, str(address))]
    finally:
        view.Destroy()
    if not matches:
        hint = ' or VMkernel IPv4 address' if allow_ip else ''
        raise HostLookupError('Host not found. Check the exact inventory name' + hint + '.')
    if len(matches) > 1:
        raise HostLookupError('Host lookup ambiguous. Use a unique inventory name.')
    return matches[0]


def _vm(manager, name):
    _nonempty(name, 'vm_name')
    view = manager.content.viewManager.CreateContainerView(manager.content.rootFolder, [vim.VirtualMachine], True)
    try:
        matches = [vm for vm in view.view if vm.name == name]
    finally:
        view.Destroy()
    if len(matches) != 1:
        raise ValueError('VM not found or name ambiguous')
    return matches[0]


def _network(host):
    if host.configManager.networkSystem is None:
        raise ValueError('Host network system unavailable')
    return host.configManager.networkSystem


def _switches(net):
    return list(net.networkInfo.vswitch or [])


def _groups(net):
    return list(net.networkInfo.portgroup or [])


def _switch(net, name):
    matches = [s for s in _switches(net) if s.name == name]
    if len(matches) > 1:
        raise ValueError('vSwitch name ambiguous')
    return matches[0] if matches else None


def _group(net, name):
    matches = [p for p in _groups(net) if p.spec.name == name]
    if len(matches) > 1:
        raise ValueError('Port group name ambiguous')
    return matches[0] if matches else None


def list_vswitches(manager, host_name):
    net = _network(_host(manager, host_name))
    return [{'name': s.name, 'mtu': getattr(s, 'mtu', None) or s.spec.mtu,
             'uplinks': list(s.pnic or []), 'portgroups': list(s.portgroup or [])}
            for s in _switches(net)]


def list_portgroups(manager, host_name):
    net = _network(_host(manager, host_name))
    return [{'name': p.spec.name, 'vswitch': p.spec.vswitchName, 'vlan_id': p.spec.vlanId}
            for p in _groups(net)]


def list_physical_nics(manager, host_name):
    net = _network(_host(manager, host_name))
    return [{'device': n.device, 'mac': n.mac,
             'speed_mb': n.linkSpeed.speedMb if n.linkSpeed else None,
             'full_duplex': n.linkSpeed.duplex if n.linkSpeed else None}
            for n in (net.networkInfo.pnic or [])]


def list_vm_adapters(manager, vm_name):
    vm = _vm(manager, vm_name)
    return [{'key': d.key, 'label': d.deviceInfo.label if d.deviceInfo else None,
             'mac': d.macAddress, 'address_type': d.addressType,
             'network': getattr(d.backing, 'deviceName', None),
             'connected': d.connectable.connected if d.connectable else None,
             'start_connected': d.connectable.startConnected if d.connectable else None}
            for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]


def create_isolated_network(manager, host_name, switch_name, portgroup_name, dry_run=True):
    """Create/reuse only an uplink-free standard switch and VLAN-0 port group.

    Existing compatible objects are reused. A failed portgroup creation attempts
    to remove only a switch created by this invocation, and reports any rollback
    failure. There is no atomicity across concurrent host configuration changes.
    """
    _nonempty(switch_name, 'switch_name')
    _nonempty(portgroup_name, 'portgroup_name')
    if type(dry_run) is not bool:
        raise ValueError('dry_run must be a boolean')
    net = _network(_host(manager, host_name))
    switch = _switch(net, switch_name)
    group = _group(net, portgroup_name)
    if switch is not None and (switch.pnic or getattr(switch.spec, 'bridge', None)):
        raise ValueError('Existing vSwitch has an uplink or bridge; refusing isolation claim')
    if group is not None and (group.spec.vswitchName != switch_name or group.spec.vlanId != 0):
        raise ValueError('Existing port group is incompatible')
    if group is not None and switch is None:
        raise ValueError('Port group references missing switch; refusing inconsistent state')
    actions = ([] if switch else ['create_vswitch']) + ([] if group else ['create_portgroup'])
    result = {'host': host_name, 'switch': switch_name, 'portgroup': portgroup_name,
              'dry_run': dry_run, 'actions': actions, 'isolated': True,
              'warning': 'No physical uplinks on this standard switch; guest routing, host VMkernel adapters or other port groups may bridge traffic.'}
    if dry_run or not actions:
        return result
    created_switch = False
    try:
        if switch is None:
            net.AddVirtualSwitch(vswitchName=switch_name, spec=vim.host.VirtualSwitch.Specification())
            created_switch = True
        if group is None:
            spec = vim.host.PortGroup.Specification(name=portgroup_name, vswitchName=switch_name,
                                                     vlanId=0, policy=vim.host.NetworkPolicy())
            net.AddPortGroup(portgrp=spec)
    except Exception as error:
        if created_switch:
            try:
                net.RemoveVirtualSwitch(vswitchName=switch_name)
            except Exception as rollback:
                raise RuntimeError(f'Network creation failed; rollback failed: {type(rollback).__name__}; manual inspection required') from error
        raise RuntimeError('Network creation failed; newly created switch rollback attempted where applicable') from error
    return result


def add_network_adapter(manager, vm_name, network_name, dry_run=True):
    """Add a VMXNET3 adapter without changing existing VM adapters.

    Idempotence is deliberately not inferred from network name: VMs may validly
    have multiple NICs on a network. The caller must inspect NICs before retrying.
    """
    _nonempty(network_name, 'network_name')
    if type(dry_run) is not bool:
        raise ValueError('dry_run must be a boolean')
    vm = _vm(manager, vm_name)
    host = vm.runtime.host
    if host is None:
        raise ValueError('VM is not assigned to a host')
    net = _network(host)
    if _group(net, network_name) is None:
        raise ValueError('Standard port group not found on VM host')
    result = {'vm': vm_name, 'network': network_name, 'dry_run': dry_run,
              'operation': 'add_adapter', 'retry_warning': 'Inspect VM adapters and task status before retrying.'}
    if dry_run:
        return result
    device = vim.vm.device.VirtualVmxnet3(key=-1,
        backing=vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(deviceName=network_name),
        connectable=vim.vm.device.VirtualDevice.ConnectInfo(startConnected=True, allowGuestControl=True,
                                                            connected=str(vm.runtime.powerState) == 'poweredOn'),
        addressType='generated')
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=device)
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change]))
    result['task_id'] = task._moId
    result['status'] = 'submitted'
    return result


# (name, description, parameter schema, required parameters, implementation)
HOST = {'host_name': {'type': 'string', 'minLength': 1}}
VM = {'vm_name': {'type': 'string', 'minLength': 1}}
DRY = {'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('listVSwitches', 'List standard vSwitches for an explicit host.', HOST, ['host_name'], list_vswitches),
    ('listPortGroups', 'List standard port groups for an explicit host.', HOST, ['host_name'], list_portgroups),
    ('listPhysicalNICs', 'List physical adapters for an explicit host.', HOST, ['host_name'], list_physical_nics),
    ('listVMNetworkAdapters', 'List VM Ethernet adapters.', VM, ['vm_name'], list_vm_adapters),
    ('createIsolatedNetwork', 'Create a standard switch without uplinks and a VLAN-0 port group; defaults to dry run.',
     {**HOST, 'switch_name': {'type': 'string', 'minLength': 1}, 'portgroup_name': {'type': 'string', 'minLength': 1}, **DRY},
     ['host_name', 'switch_name', 'portgroup_name'], create_isolated_network),
    ('addNetworkAdapter', 'Add a VMXNET3 adapter without altering existing adapters; defaults to dry run. Inspect task before retry.',
     {**VM, 'network_name': {'type': 'string', 'minLength': 1}, **DRY}, ['vm_name', 'network_name'], add_network_adapter),
]
