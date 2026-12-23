"""Standard vSwitch operations. No connections are opened by this module.

All changes are opt-in (dry_run=False). Calls are scoped to an explicitly named
host; a duplicate inventory name is an error, never a first-match selection.
"""
from pyVmomi import vim, vmodl


PORTS = {'num_ports': {'type': 'integer', 'minimum': 1, 'maximum': 2147483647,
                       'description': 'Requested switch port count. Host limits apply.'}}


VLAN = {'vlan_id': {'type': 'integer', 'minimum': 0, 'maximum': 4094}}
MTU = {'mtu': {'type': 'integer', 'minimum': 1280, 'maximum': 9000}}
ADAPTERS = {'vmxnet3': vim.vm.device.VirtualVmxnet3, 'e1000e': vim.vm.device.VirtualE1000e,
            'e1000': vim.vm.device.VirtualE1000}


def _flags(confirm, dry_run):
    if type(confirm) is not bool or type(dry_run) is not bool:
        raise ValueError('confirm and dry_run must be booleans')
    if not dry_run and not confirm:
        raise ValueError('confirm=true required when dry_run=false')


def _vlan(value):
    if type(value) is not int or not 0 <= value <= 4094:
        raise ValueError('vlan_id must be an integer from 0 to 4094 (4095 trunk is not supported)')


def _mtu(mtu):
    if type(mtu) is not int or not 1280 <= mtu <= 9000:
        raise ValueError('mtu must be an integer between 1280 and 9000')


def _check_adapter(vm, adapter_type):
    if not isinstance(adapter_type, str) or adapter_type not in ADAPTERS:
        raise ValueError('adapter_type must be vmxnet3, e1000e or e1000')
    version = vm.config.version or ''
    minimum = {'vmxnet3': 7, 'e1000e': 8, 'e1000': 4}[adapter_type]
    if not version.startswith('vmx-') or not version[4:].isdigit() or int(version[4:]) < minimum:
        raise ValueError(f'{adapter_type} requires VM hardware version {minimum} or later')


class SwitchError(ValueError):
    """Safe switch validation and creation errors for MCP clients."""


def _validate_ports(num_ports):
    if type(num_ports) is not int or not 1 <= num_ports <= PORTS['num_ports']['maximum']:
        raise SwitchError('num_ports is required and must be a positive 32-bit integer')


def _add_switch(net, name, num_ports, **options):
    spec = vim.host.VirtualSwitch.Specification(numPorts=num_ports, **options)
    try:
        net.AddVirtualSwitch(vswitchName=name, spec=spec)
    except vmodl.fault.InvalidArgument as exc:
        raise SwitchError('ESXi rejected the switch settings (InvalidArgument). Check num_ports, MTU and switch name.') from exc
    except vmodl.MethodFault as exc:
        raise SwitchError('ESXi could not create the switch: ' + type(exc).__name__) from exc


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


def create_isolated_network(manager, host_name, switch_name, portgroup_name, dry_run=True, *, num_ports=None, mtu=None, vlan_id=None, confirm=False):
    """Create/reuse only an uplink-free standard switch and explicit VLAN port group.

    Existing compatible objects are reused. A failed portgroup creation attempts
    to remove only a switch created by this invocation, and reports any rollback
    failure. There is no atomicity across concurrent host configuration changes.
    """
    _validate_ports(num_ports)
    _mtu(mtu)
    _vlan(vlan_id)
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    _nonempty(portgroup_name, 'portgroup_name')
    net = _network(_host(manager, host_name))
    switch = _switch(net, switch_name)
    group = _group(net, portgroup_name)
    if switch is not None and (switch.pnic or getattr(switch.spec, 'bridge', None)):
        raise ValueError('Existing vSwitch has an uplink or bridge; refusing isolation claim')
    if switch is not None and switch.spec.mtu != mtu:
        raise ValueError('Existing switch MTU differs')
    if any(pg.spec.vswitchName == switch_name and pg.spec.name != portgroup_name for pg in _groups(net)):
        raise ValueError('Other port groups on isolated switch')
    if any(nic.portgroup == portgroup_name for nic in [*net.networkInfo.vnic, *net.networkInfo.consoleVnic]):
        raise ValueError('VMkernel or console NIC on isolated network')
    if group is not None and (group.spec.vswitchName != switch_name or group.spec.vlanId != vlan_id):
        raise ValueError('Existing port group is incompatible')
    if group is not None and switch is None:
        raise ValueError('Port group references missing switch; refusing inconsistent state')
    actions = ([] if switch else ['create_vswitch']) + ([] if group else ['create_portgroup'])
    result = {'host': host_name, 'switch': switch_name, 'portgroup': portgroup_name,
              'dry_run': dry_run, 'num_ports': num_ports, 'actions': actions, 'mtu': mtu, 'vlan_id': vlan_id, 'isolated': True,
              'warning': 'No physical uplinks on this standard switch; guest routing, host VMkernel adapters or other port groups may bridge traffic.'}
    if dry_run or not actions:
        return result
    created_switch = False
    try:
        if switch is None:
            _add_switch(net, switch_name, num_ports, mtu=mtu)
            created_switch = True
        if group is None:
            spec = vim.host.PortGroup.Specification(name=portgroup_name, vswitchName=switch_name,
                                                     vlanId=vlan_id, policy=vim.host.NetworkPolicy())
            net.AddPortGroup(portgrp=spec)
    except SwitchError:
        raise
    except Exception as error:
        if created_switch:
            try:
                net.RemoveVirtualSwitch(vswitchName=switch_name)
            except Exception as rollback:
                raise RuntimeError(f'Network creation failed; rollback failed: {type(rollback).__name__}; manual inspection required') from error
        raise RuntimeError('Network creation failed; newly created switch rollback attempted where applicable') from error
    return result


def add_network_adapter(manager, vm_name, network_name, dry_run=True, *, adapter_type, start_connected,
                        allow_guest_control, confirm=False):
    """Add an Ethernet adapter without changing existing VM adapters.

    Idempotence is deliberately not inferred from network name: VMs may validly
    have multiple NICs on a network. The caller must inspect NICs before retrying.
    """
    _flags(confirm, dry_run)
    if type(start_connected) is not bool or type(allow_guest_control) is not bool:
        raise ValueError('start_connected and allow_guest_control must be booleans')
    _nonempty(network_name, 'network_name')
    vm = _vm(manager, vm_name)
    _check_adapter(vm, adapter_type)
    if sum(isinstance(d, vim.vm.device.VirtualEthernetCard) for d in vm.config.hardware.device) >= 10:
        raise ValueError('VM already has ten network adapters')
    if vm.runtime.powerState not in ('poweredOff', 'poweredOn'):
        raise ValueError('VM must be powered off or on')
    connected = start_connected and vm.runtime.powerState == 'poweredOn'
    host = vm.runtime.host
    if host is None:
        raise ValueError('VM is not assigned to a host')
    net = _network(host)
    if _group(net, network_name) is None:
        raise ValueError('Standard port group not found on VM host')
    result = {'vm': vm_name, 'network': network_name, 'dry_run': dry_run,
              'adapter_type': adapter_type, 'start_connected': start_connected, 'connected': connected,
              'allow_guest_control': allow_guest_control, 'operation': 'add_adapter', 'retry_warning': 'Inspect VM adapters and task status before retrying.'}
    if dry_run:
        return result
    device = ADAPTERS[adapter_type](key=-1,
        backing=vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(deviceName=network_name),
        connectable=vim.vm.device.VirtualDevice.ConnectInfo(startConnected=start_connected, allowGuestControl=allow_guest_control,
                                                            connected=connected),
        addressType='generated')
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=device)
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change]))
    result['task_id'] = task._moId
    result['status'] = 'submitted'
    return result


# (name, description, parameter schema, required parameters, implementation)
HOST = {'host_name': {'type': 'string', 'minLength': 1}}
VM = {'vm_name': {'type': 'string', 'minLength': 1}}
DRY = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('listVSwitches', 'List standard vSwitches for an explicit host.', HOST, ['host_name'], list_vswitches),
    ('listPortGroups', 'List standard port groups for an explicit host.', HOST, ['host_name'], list_portgroups),
    ('listPhysicalNICs', 'List physical adapters for an explicit host.', HOST, ['host_name'], list_physical_nics),
    ('listVMNetworkAdapters', 'List VM Ethernet adapters.', VM, ['vm_name'], list_vm_adapters),
    ('createIsolatedNetwork', 'Create a standard switch without uplinks and a explicit VLAN port group; defaults to dry run.',
     {**HOST, **PORTS, **MTU, **VLAN, 'switch_name': {'type': 'string', 'minLength': 1}, 'portgroup_name': {'type': 'string', 'minLength': 1}, **DRY},
     ['host_name', 'switch_name', 'portgroup_name', 'num_ports', 'mtu', 'vlan_id'], create_isolated_network),
    ('addNetworkAdapter', 'Add an Ethernet adapter without altering existing adapters; defaults to dry run. Inspect task before retry.',
     {**VM, 'network_name': {'type': 'string', 'minLength': 1}, **DRY,
      'adapter_type': {'type': 'string', 'enum': list(ADAPTERS)}, 'start_connected': {'type': 'boolean'},
      'allow_guest_control': {'type': 'boolean'}},
     ['vm_name', 'network_name', 'adapter_type', 'start_connected', 'allow_guest_control'], add_network_adapter),
]
