"""VM Ethernet adapter reconfiguration, by exact device key."""
import copy
import re
from pyVmomi import vim
from network_tools import _vm, _network, _group, _nonempty
from vm_tools import _flags


def _nic(vm, adapter_key):
    if type(adapter_key) is not int:
        raise ValueError('adapter_key must be an integer')
    if vm.config is None:
        raise ValueError('VM configuration unavailable')
    adapters = [d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]
    matches = [d for d in adapters if d.key == adapter_key]
    if len(matches) != 1:
        raise ValueError('Adapter key not found or ambiguous')
    return matches[0], adapters


def _submit(vm, operation, device, result):
    spec = vim.vm.device.VirtualDeviceSpec(operation=operation, device=device)
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[spec]))
    result.update(status='submitted', task_id=task._moId,
                  warning='Inspect the VM and task status before retrying.')
    return result


def remove_network_adapter(manager, vm_name, adapter_key, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    vm = _vm(manager, vm_name)
    nic, adapters = _nic(vm, adapter_key)
    if len(adapters) <= 1:
        raise ValueError('Refusing to remove the last network adapter')
    result = {'vm': vm_name, 'adapter_key': adapter_key, 'operation': 'remove', 'dry_run': dry_run}
    if dry_run:
        return result
    return _submit(vm, vim.vm.device.VirtualDeviceSpec.Operation.remove, nic, result)


def change_vm_network(manager, vm_name, adapter_key, network_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(network_name, 'network_name')
    vm = _vm(manager, vm_name)
    nic, _ = _nic(vm, adapter_key)
    host = vm.runtime.host
    if host is None or _group(_network(host), network_name) is None:
        raise ValueError('Standard port group not found on VM host')
    backing = nic.backing
    if not isinstance(backing, vim.vm.device.VirtualEthernetCard.NetworkBackingInfo):
        raise ValueError('Changing distributed or opaque backing is not supported')
    old = backing.deviceName
    result = {'vm': vm_name, 'adapter_key': adapter_key, 'previous_network': old,
              'network': network_name, 'changed': old != network_name, 'dry_run': dry_run,
              'warning': 'Changing a NIC network can interrupt VM connectivity.'}
    if dry_run or old == network_name:
        return result
    device = copy.deepcopy(nic)
    device.backing = vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(deviceName=network_name)
    return _submit(vm, vim.vm.device.VirtualDeviceSpec.Operation.edit, device, result)


def _set_connection(manager, vm_name, adapter_key, connected, confirm, dry_run):
    _flags(confirm, dry_run)
    vm = _vm(manager, vm_name)
    nic, _ = _nic(vm, adapter_key)
    if nic.connectable is None:
        raise ValueError('Adapter connectable settings unavailable')
    changed = nic.connectable.connected != connected or nic.connectable.startConnected != connected
    result = {'vm': vm_name, 'adapter_key': adapter_key, 'connected': connected,
              'start_connected': connected, 'changed': changed, 'dry_run': dry_run,
              'warning': 'This changes both live and start-connected settings.'}
    if dry_run or not changed:
        return result
    device = copy.deepcopy(nic)
    device.connectable.connected = connected
    device.connectable.startConnected = connected
    return _submit(vm, vim.vm.device.VirtualDeviceSpec.Operation.edit, device, result)


def connect_network_adapter(manager, vm_name, adapter_key, confirm=False, dry_run=True):
    return _set_connection(manager, vm_name, adapter_key, True, confirm, dry_run)


def disconnect_network_adapter(manager, vm_name, adapter_key, confirm=False, dry_run=True):
    return _set_connection(manager, vm_name, adapter_key, False, confirm, dry_run)


def set_network_adapter_mac(manager, vm_name, adapter_key, mac_address, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if not isinstance(mac_address, str) or not re.fullmatch(r'[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}', mac_address):
        raise ValueError('MAC address must have six hexadecimal octets')
    octets = bytes.fromhex(mac_address.replace(':', ''))
    if octets[0] & 1 or not any(octets):
        raise ValueError('MAC address must be a nonzero unicast address')
    mac = mac_address.lower()
    vm = _vm(manager, vm_name)
    nic, _ = _nic(vm, adapter_key)
    host = vm.runtime.host
    if host is None:
        raise ValueError('Cannot check MAC uniqueness without an assigned host')
    for candidate_vm in (host.vm or []):
        if candidate_vm.config is None:
            raise ValueError('Cannot verify VM MAC address uniqueness')
        for other in candidate_vm.config.hardware.device:
            if isinstance(other, vim.vm.device.VirtualEthernetCard) and other.macAddress:
                if candidate_vm == vm and other.key == adapter_key:
                    continue
                if other.macAddress.lower() == mac:
                    raise ValueError('MAC address already used by a VM on the host')
    old = nic.macAddress.lower() if nic.macAddress else None
    changed = old != mac or nic.addressType != 'manual'
    result = {'vm': vm_name, 'adapter_key': adapter_key, 'previous_mac': old, 'mac': mac,
              'dry_run': dry_run, 'changed': changed,
              'warning': 'Uniqueness checked only among VMs on this host; ESXi may reject the selected address.'}
    if dry_run or not changed:
        return result
    device = copy.deepcopy(nic)
    device.addressType = 'manual'
    device.macAddress = mac
    return _submit(vm, vim.vm.device.VirtualDeviceSpec.Operation.edit, device, result)


VM = {'vm_name': {'type': 'string', 'minLength': 1}, 'adapter_key': {'type': 'integer'}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('removeNetworkAdapter', 'Remove an adapter by device key, never the final adapter.', {**VM, **FLAGS}, ['vm_name', 'adapter_key'], remove_network_adapter),
    ('changeVMNetwork', 'Change a VM NIC to an existing standard port group on its host.', {**VM, 'network_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['vm_name', 'adapter_key', 'network_name'], change_vm_network),
    ('connectNetworkAdapter', 'Connect an adapter and enable start-connected.', {**VM, **FLAGS}, ['vm_name', 'adapter_key'], connect_network_adapter),
    ('disconnectNetworkAdapter', 'Disconnect an adapter and disable start-connected.', {**VM, **FLAGS}, ['vm_name', 'adapter_key'], disconnect_network_adapter),
    ('setNetworkAdapterMAC', 'Set a manual unicast MAC; uniqueness check is host-local only.', {**VM, 'mac_address': {'type': 'string'}, **FLAGS}, ['vm_name', 'adapter_key', 'mac_address'], set_network_adapter_mac),
]
