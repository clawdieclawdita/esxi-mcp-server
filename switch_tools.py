"""Conservative standard switch and port group management."""
import copy
from pyVmomi import vim
from network_tools import _host, _network, _switch, _group, _groups, _nonempty
from vm_tools import _flags


def _vlan(value):
    if type(value) is not int or not 0 <= value <= 4094:
        raise ValueError('vlan_id must be an integer from 0 to 4094 (4095 trunk is not supported)')


def _unused_group(host, net, name):
    """Fail closed if a port group is used by a VMkernel or VM adapter."""
    for nic in list(net.networkInfo.vnic or []) + list(net.networkInfo.consoleVnic or []):
        if nic.portgroup == name:
            raise ValueError('Port group is used by a host VMkernel/console adapter')
    if host.vm is None:
        raise ValueError('Cannot verify host VM inventory')
    for vm in host.vm:
        if vm.config is None or vm.config.hardware is None or vm.config.hardware.device is None:
            raise ValueError('Cannot verify all VM adapter dependencies')
        for device in vm.config.hardware.device:
            if isinstance(device, vim.vm.device.VirtualEthernetCard):
                backing = device.backing
                if isinstance(backing, vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo):
                    continue  # A distributed port cannot reference this standard port group.
                if not isinstance(backing, vim.vm.device.VirtualEthernetCard.NetworkBackingInfo) or not backing.deviceName:
                    raise ValueError('Cannot verify VM adapter backing dependencies')
                if backing.deviceName == name:
                    raise ValueError('Port group is used by a VM network adapter')


def _switch_has_groups(net, switch, switch_name):
    if net.networkInfo.portgroup is None:
        raise ValueError('Cannot verify switch port group dependencies')
    return bool(getattr(switch, 'portgroup', None)) or any(
        group.spec.vswitchName == switch_name for group in _groups(net))


def create_vswitch(manager, host_name, switch_name, mtu=1500, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    if type(mtu) is not int or not 1280 <= mtu <= 9000:
        raise ValueError('mtu must be an integer between 1280 and 9000')
    net = _network(_host(manager, host_name))
    existing = _switch(net, switch_name)
    if existing:
        if existing.spec.mtu != mtu:
            raise ValueError('Existing switch differs; refusing to alter it')
        return {'host': host_name, 'switch': switch_name, 'changed': False, 'dry_run': dry_run}
    result = {'host': host_name, 'switch': switch_name, 'mtu': mtu, 'changed': True, 'dry_run': dry_run}
    if not dry_run:
        net.AddVirtualSwitch(vswitchName=switch_name, spec=vim.host.VirtualSwitch.Specification(mtu=mtu))
        result['status'] = 'request_completed'
    return result


_SECURITY_FIELDS = {'allow_promiscuous': 'allowPromiscuous', 'mac_changes': 'macChanges', 'forged_transmits': 'forgedTransmits'}


def _security_policy(spec, security):
    if security is None:
        return False
    if not isinstance(security, dict) or not security or set(security) - set(_SECURITY_FIELDS) or any(type(v) is not bool for v in security.values()):
        raise ValueError('security must contain supported boolean settings')
    if spec.policy is None:
        spec.policy = vim.host.NetworkPolicy()
    if spec.policy.security is None:
        spec.policy.security = vim.host.NetworkPolicy.SecurityPolicy()
    changed = False
    for name, value in security.items():
        field = _SECURITY_FIELDS[name]
        if getattr(spec.policy.security, field) != value:
            setattr(spec.policy.security, field, value)
            changed = True
    return changed


def update_vswitch(manager, host_name, switch_name, mtu=None, confirm=False, dry_run=True, security=None):
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    if mtu is None and security is None:
        raise ValueError('Provide mtu or security settings')
    if mtu is not None and (type(mtu) is not int or not 1280 <= mtu <= 9000):
        raise ValueError('mtu must be an integer between 1280 and 9000')
    net = _network(_host(manager, host_name))
    switch = _switch(net, switch_name)
    if not switch:
        raise ValueError('vSwitch not found')
    if switch.pnic or getattr(switch.spec, 'bridge', None) or _switch_has_groups(net, switch, switch_name):
        raise ValueError('Cannot update an attached switch; disconnect dependencies first')
    spec = copy.deepcopy(switch.spec)
    security_changed = _security_policy(spec, security)
    previous_mtu = getattr(switch, 'mtu', None) or switch.spec.mtu
    changed = security_changed or (mtu is not None and previous_mtu != mtu)
    result = {'host': host_name, 'switch': switch_name, 'previous_mtu': previous_mtu,
              'mtu': mtu, 'security': security, 'changed': changed, 'dry_run': dry_run}
    if not dry_run and changed:
        if mtu is not None:
            spec.mtu = mtu
        net.UpdateVirtualSwitch(vswitchName=switch_name, spec=spec)
        result['status'] = 'request_completed'
    return result


def delete_vswitch(manager, host_name, switch_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    net = _network(_host(manager, host_name))
    switch = _switch(net, switch_name)
    if switch is None:
        return {'host': host_name, 'switch': switch_name, 'changed': False, 'dry_run': dry_run}
    if switch.pnic or getattr(switch.spec, 'bridge', None) or _switch_has_groups(net, switch, switch_name):
        raise ValueError('Cannot delete a switch with port groups or physical uplinks')
    result = {'host': host_name, 'switch': switch_name, 'changed': True, 'dry_run': dry_run}
    if not dry_run:
        net.RemoveVirtualSwitch(vswitchName=switch_name)
        result['status'] = 'request_completed'
    return result


def create_portgroup(manager, host_name, switch_name, portgroup_name, vlan_id=0, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    _nonempty(portgroup_name, 'portgroup_name')
    _vlan(vlan_id)
    net = _network(_host(manager, host_name))
    if _switch(net, switch_name) is None:
        raise ValueError('vSwitch not found')
    group = _group(net, portgroup_name)
    if group:
        if group.spec.vswitchName != switch_name or group.spec.vlanId != vlan_id:
            raise ValueError('Existing port group differs; refusing to alter it')
        return {'host': host_name, 'portgroup': portgroup_name, 'changed': False, 'dry_run': dry_run}
    result = {'host': host_name, 'switch': switch_name, 'portgroup': portgroup_name,
              'vlan_id': vlan_id, 'changed': True, 'dry_run': dry_run}
    if not dry_run:
        spec = vim.host.PortGroup.Specification(name=portgroup_name, vswitchName=switch_name,
                                               vlanId=vlan_id, policy=vim.host.NetworkPolicy())
        net.AddPortGroup(portgrp=spec)
        result['status'] = 'request_completed'
    return result


def update_portgroup(manager, host_name, portgroup_name, vlan_id=None, confirm=False, dry_run=True, security=None):
    _flags(confirm, dry_run)
    _nonempty(portgroup_name, 'portgroup_name')
    if vlan_id is None and security is None:
        raise ValueError('Provide vlan_id or security settings')
    if vlan_id is not None:
        _vlan(vlan_id)
    host = _host(manager, host_name)
    net = _network(host)
    group = _group(net, portgroup_name)
    if group is None:
        raise ValueError('Port group not found')
    spec = copy.deepcopy(group.spec)
    security_changed = _security_policy(spec, security)
    changed = security_changed or (vlan_id is not None and group.spec.vlanId != vlan_id)
    if changed:
        _unused_group(host, net, portgroup_name)
    result = {'host': host_name, 'portgroup': portgroup_name, 'previous_vlan_id': group.spec.vlanId,
              'vlan_id': vlan_id, 'security': security, 'changed': changed, 'dry_run': dry_run}
    if not dry_run and changed:
        if vlan_id is not None:
            spec.vlanId = vlan_id
        net.UpdatePortGroup(pgName=portgroup_name, portgrp=spec)
        result['status'] = 'request_completed'
    return result


def delete_portgroup(manager, host_name, portgroup_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(portgroup_name, 'portgroup_name')
    host = _host(manager, host_name)
    net = _network(host)
    group = _group(net, portgroup_name)
    if group is None:
        return {'host': host_name, 'portgroup': portgroup_name, 'changed': False, 'dry_run': dry_run}
    _unused_group(host, net, portgroup_name)
    result = {'host': host_name, 'portgroup': portgroup_name, 'changed': True, 'dry_run': dry_run}
    if not dry_run:
        net.RemovePortGroup(pgName=portgroup_name)
        result['status'] = 'request_completed'
    return result


def _uplink(manager, host_name, switch_name, nic_name, attach, confirm, dry_run):
    _flags(confirm, dry_run)
    _nonempty(switch_name, 'switch_name')
    _nonempty(nic_name, 'nic_name')
    net = _network(_host(manager, host_name))
    switch = _switch(net, switch_name)
    if switch is None:
        raise ValueError('vSwitch not found')
    if _switch_has_groups(net, switch, switch_name):
        raise ValueError('Uplink changes are blocked while the switch has port groups')
    pnics = [p for p in (net.networkInfo.pnic or []) if p.device == nic_name]
    if len(pnics) != 1:
        raise ValueError('Physical NIC not found or ambiguous')
    pnic = pnics[0]
    bridge = switch.spec.bridge
    if bridge is not None and not isinstance(bridge, vim.host.VirtualSwitch.BondBridge):
        raise ValueError('Unsupported vSwitch bridge type')
    devices = list(bridge.nicDevice or []) if bridge else []
    if attach:
        for other in net.networkInfo.vswitch or []:
            if other.name != switch_name and pnic.key in (other.pnic or []):
                raise ValueError('Physical NIC is already attached to another vSwitch')
        for proxy in net.networkInfo.proxySwitch or []:
            if pnic.key in (proxy.pnic or []):
                raise ValueError('Physical NIC is already attached to a distributed switch')
    changed = (nic_name not in devices) if attach else (nic_name in devices)
    result = {'host': host_name, 'switch': switch_name, 'nic': nic_name,
              'operation': 'assign' if attach else 'remove', 'changed': changed, 'dry_run': dry_run}
    if dry_run or not changed:
        return result
    spec = copy.deepcopy(switch.spec)
    if attach:
        if spec.bridge is None:
            spec.bridge = vim.host.VirtualSwitch.BondBridge(nicDevice=[nic_name])
        else:
            spec.bridge.nicDevice = devices + [nic_name]
    else:
        remaining = [device for device in devices if device != nic_name]
        if remaining:
            spec.bridge.nicDevice = remaining
        else:
            spec.bridge = None
    net.UpdateVirtualSwitch(vswitchName=switch_name, spec=spec)
    result['status'] = 'request_completed'
    return result


def assign_uplink(manager, host_name, switch_name, nic_name, confirm=False, dry_run=True):
    return _uplink(manager, host_name, switch_name, nic_name, True, confirm, dry_run)


def remove_uplink(manager, host_name, switch_name, nic_name, confirm=False, dry_run=True):
    return _uplink(manager, host_name, switch_name, nic_name, False, confirm, dry_run)


HOST = {'host_name': {'type': 'string', 'minLength': 1}}
SW = {'switch_name': {'type': 'string', 'minLength': 1}}
PG = {'portgroup_name': {'type': 'string', 'minLength': 1}}
VLAN = {'vlan_id': {'type': 'integer', 'minimum': 0, 'maximum': 4094}}
MTU = {'mtu': {'type': 'integer', 'minimum': 1280, 'maximum': 9000}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
SECURITY = {'security': {'type': 'object', 'minProperties': 1, 'additionalProperties': False,
                         'properties': {name: {'type': 'boolean'} for name in _SECURITY_FIELDS}}}
TOOLS = [
    ('assignUplink', 'Attach an unused physical NIC only to a switch without port groups.', {**HOST, **SW, 'nic_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['host_name', 'switch_name', 'nic_name'], assign_uplink),
    ('removeUplink', 'Detach a physical NIC only from a switch without port groups.', {**HOST, **SW, 'nic_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['host_name', 'switch_name', 'nic_name'], remove_uplink),
    ('createVSwitch', 'Create an uplink-free standard switch; existing switches are not modified.', {**HOST, **SW, **MTU, **FLAGS}, ['host_name', 'switch_name'], create_vswitch),
    ('updateVSwitch', 'Update MTU or security policy only on a switch without port groups or uplinks.', {**HOST, **SW, **MTU, **SECURITY, **FLAGS}, ['host_name', 'switch_name'], update_vswitch),
    ('deleteVSwitch', 'Delete only a switch without port groups or uplinks.', {**HOST, **SW, **FLAGS}, ['host_name', 'switch_name'], delete_vswitch),
    ('createPortGroup', 'Create a standard port group, rejecting incompatible existing names.', {**HOST, **SW, **PG, **VLAN, **FLAGS}, ['host_name', 'switch_name', 'portgroup_name'], create_portgroup),
    ('updatePortGroup', 'Change VLAN or security only when no VMkernel, console or VM adapter uses the port group.', {**HOST, **PG, **VLAN, **SECURITY, **FLAGS}, ['host_name', 'portgroup_name'], update_portgroup),
    ('deletePortGroup', 'Delete a port group only if no VMkernel, console or VM adapter uses it.', {**HOST, **PG, **FLAGS}, ['host_name', 'portgroup_name'], delete_portgroup),
]
