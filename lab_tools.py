"""Opt-in lab orchestration using explicitly marked VM clones.

Operations submit vSphere tasks and are not atomic. No external state database,
VMs outside marked folders, or pre-existing networks are adopted for deletion.
"""
import copy
import re
from pyVmomi import vim
from network_tools import _host, _network, _group, _switch, _vm, create_isolated_network, PORTS, _validate_ports, SwitchError
from network_tools import MTU, VLAN, _mtu, _vlan, _check_adapter
from snapshot_tools import CAPTURE, _nodes, create_bulk_snapshots
from switch_tools import delete_portgroup, delete_vswitch
from vm_tools import _flags


def _names(lab_id):
    if not isinstance(lab_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}', lab_id):
        raise ValueError('lab_id must contain only lowercase letters, numbers and hyphens')
    return f'apx-lab-{lab_id}', f'apx-lab-{lab_id}-sw', f'apx-lab-{lab_id}-pg', f'APX-LAB:{lab_id}'


def _folder(manager, lab_id, required=True):
    folder_name, _, _, _ = _names(lab_id)
    parent = manager.datacenter_obj.vmFolder
    matches = [x for x in parent.childEntity if isinstance(x, vim.Folder) and x.name == folder_name]
    if len(matches) > 1 or (required and not matches):
        raise ValueError('Lab folder not found or ambiguous')
    return matches[0] if matches else None


def _members(manager, lab_id):
    folder = _folder(manager, lab_id)
    _, _, _, marker = _names(lab_id)
    members = []
    for child in folder.childEntity:
        if not isinstance(child, vim.VirtualMachine) or child.config is None:
            raise ValueError('Lab folder contains unexpected or inaccessible objects')
        if child.config.annotation != marker:
            raise ValueError('Lab folder contains an unmarked VM; refusing operation')
        members.append(child)
    return folder, members


def _inventory_vms(manager):
    view = manager.content.viewManager.CreateContainerView(manager.content.rootFolder, [vim.VirtualMachine], True)
    try:
        return list(view.view)
    finally:
        view.Destroy()


NIC_POLICIES = ['remove', 'replace_vmxnet3']


def _lab_devices(src, policy, portgroup):
    hardware = src.config.hardware
    if hardware is None or hardware.device is None:
        raise ValueError('Source VM device inventory unavailable')
    changes = []
    for device in hardware.device:
        if isinstance(device, vim.vm.device.VirtualPCIPassthrough):
            raise ValueError('PCI passthrough prevents verification of lab isolation')
        if isinstance(device, vim.vm.device.VirtualEthernetCard):
            changes.append(vim.vm.device.VirtualDeviceSpec(operation='remove', device=device))
    if policy == 'replace_vmxnet3':
        _check_adapter(src, 'vmxnet3')
        nic = vim.vm.device.VirtualVmxnet3(key=-1,
            backing=vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(deviceName=portgroup),
            connectable=vim.vm.device.VirtualDevice.ConnectInfo(startConnected=True, connected=False, allowGuestControl=False),
            addressType='generated')
        changes.append(vim.vm.device.VirtualDeviceSpec(operation='add', device=nic))
    return changes


def _deploy(manager, lab_id, host_name, sources, confirm, dry_run, num_ports, mtu, vlan_id, original_nic_policy):
    _validate_ports(num_ports)
    _flags(confirm, dry_run)
    _mtu(mtu)
    _vlan(vlan_id)
    if original_nic_policy not in NIC_POLICIES:
        raise ValueError('original_nic_policy must be remove or replace_vmxnet3')
    folder_name, switch_name, portgroup_name, marker = _names(lab_id)
    if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
        raise ValueError('sources must contain between 1 and 20 source VM names')
    if any(not isinstance(s, str) or not s.strip() or s != s.strip() for s in sources) or len(set(sources)) != len(sources):
        raise ValueError('Source VM names must be unique nonempty trimmed strings')
    if manager.content.about.apiType != 'VirtualCenter':
        raise ValueError('Lab cloning requires vCenter')
    if _folder(manager, lab_id, required=False) is not None:
        raise ValueError('Lab folder already exists; refusing to adopt')
    host = _host(manager, host_name)
    net = _network(host)
    if _switch(net, switch_name) is not None or _group(net, portgroup_name) is not None:
        raise ValueError('Lab network name already exists; refusing to adopt')
    if host.runtime.connectionState != 'connected' or host.runtime.inMaintenanceMode or host.runtime.powerState != 'poweredOn':
        raise ValueError('Lab host unavailable or in maintenance')
    pool = host.parent.resourcePool
    if pool is None:
        raise ValueError('Host resource pool unavailable')
    all_vms = _inventory_vms(manager)
    src_objects, names, specs, versions = [], [], [], []
    for source in sources:
        matches = [vm for vm in all_vms if vm.name == source]
        if len(matches) != 1:
            raise ValueError('Source VM not found or name ambiguous')
        src = matches[0]
        if src.config is None:
            raise ValueError('Source VM configuration unavailable')
        dest = f'{lab_id}-{source}'
        if any(vm.name == dest for vm in all_vms) or dest in names:
            raise ValueError('Destination VM name already exists')
        names.append(dest)
        src_objects.append(src)
        versions.append(src.config.changeVersion)
        changes = _lab_devices(src, original_nic_policy, portgroup_name)
        specs.append(vim.vm.CloneSpec(location=vim.vm.RelocateSpec(pool=pool, host=host), powerOn=False, template=False,
                                      config=vim.vm.ConfigSpec(annotation=marker, deviceChange=changes)))
    result = {'lab_id': lab_id, 'host': host_name, 'folder': folder_name,
              'switch': switch_name, 'portgroup': portgroup_name, 'num_ports': num_ports,
              'mtu': mtu, 'vlan_id': vlan_id, 'original_nic_policy': original_nic_policy,
              'power_on': False, 'new_adapter': 'vmxnet3' if original_nic_policy == 'replace_vmxnet3' else None,
              'vms': [{'source': s.name, 'destination': n,
                       'removed_nic_keys': [c.device.key for c in spec.config.deviceChange if c.operation == 'remove']}
                      for s, n, spec in zip(src_objects, names, specs)],
              'dry_run': dry_run,
              'warning': 'All source NICs removed from clones. Verify clone NICs and host network before power-on. Clone support depends on endpoint/version. Tasks are asynchronous and lab creation is not atomic.'}
    if dry_run:
        return result
    folder = manager.datacenter_obj.vmFolder.CreateFolder(name=folder_name)
    try:
        create_isolated_network(manager, host_name, switch_name, portgroup_name, dry_run=False, confirm=True,
                                num_ports=num_ports, mtu=mtu, vlan_id=vlan_id)
    except Exception as exc:
        if isinstance(exc, SwitchError):
            result['error'] = str(exc)
        try:
            task = folder.Destroy_Task()
            result.update(status='partial', phase='network', error_type=type(exc).__name__, cleanup_task_id=task._moId)
        except Exception as cleanup:
            result.update(status='partial', phase='network', error_type=type(exc).__name__, cleanup_error_type=type(cleanup).__name__)
        return result
    submitted = []
    for source, name, spec, version in zip(src_objects, names, specs, versions):
        try:
            if source.config.changeVersion != version:
                raise ValueError('Source configuration changed during lab creation')
            check = create_isolated_network(manager, host_name, switch_name, portgroup_name,
                                            num_ports=num_ports, mtu=mtu, vlan_id=vlan_id)
            if check['actions']:
                raise ValueError('Lab network disappeared')
            task = source.CloneVM_Task(folder=folder, name=name, spec=spec)
            submitted.append({'name': name, 'task_id': task._moId})
        except Exception as exc:
            result.update(status='partial', phase='clone', submitted=submitted, failed_vm=name,
                          error_type=type(exc).__name__)
            return result
    result.update(status='submitted', submitted=submitted)
    return result


def deploy_lab(manager, lab_id, host_name, source_vms, confirm=False, dry_run=True, *, num_ports=None, mtu=None, vlan_id=None, original_nic_policy=None):
    return _deploy(manager, lab_id, host_name, source_vms, confirm, dry_run, num_ports, mtu, vlan_id, original_nic_policy)


def clone_lab(manager, lab_id, source_lab_id, host_name, confirm=False, dry_run=True, *, num_ports=None, mtu=None, vlan_id=None, original_nic_policy=None):
    _validate_ports(num_ports)
    _flags(confirm, dry_run)
    _names(source_lab_id)
    if lab_id == source_lab_id:
        raise ValueError('Source and destination labs must differ')
    _, members = _members(manager, source_lab_id)
    if not members:
        raise ValueError('Source lab has no VMs')
    return _deploy(manager, lab_id, host_name, [vm.name for vm in members], confirm, dry_run, num_ports, mtu, vlan_id, original_nic_policy)


def isolate_vm(manager, vm_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    vm = _vm(manager, vm_name)
    if vm.config is None:
        raise ValueError('VM configuration unavailable')
    adapters = [d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]
    if any(d.connectable is None for d in adapters):
        raise ValueError('Adapter connection settings unavailable; refusing partial isolation')
    changes = []
    for adapter in adapters:
        if adapter.connectable.connected or adapter.connectable.startConnected:
            device = copy.deepcopy(adapter)
            device.connectable.connected = False
            device.connectable.startConnected = False
            changes.append(vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=device))
    result = {'vm': vm_name, 'adapter_keys': [d.key for d in adapters], 'changed': bool(changes),
              'dry_run': dry_run, 'warning': 'Disconnects every NIC and disables start-connected; VM may become unreachable.'}
    if dry_run or not changes:
        return result
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(changeVersion=vm.config.changeVersion, deviceChange=changes))
    result.update(status='submitted', task_id=task._moId)
    return result


def snapshot_lab(manager, lab_id, snapshot_name, confirm=False, dry_run=True, *, memory, quiesce):
    _flags(confirm, dry_run)
    _, members = _members(manager, lab_id)
    if not members:
        raise ValueError('Lab has no VMs')
    result = create_bulk_snapshots(manager, [vm.name for vm in members], snapshot_name,
                                   description=f'Lab snapshot {lab_id}', memory=memory, quiesce=quiesce, confirm=confirm, dry_run=dry_run)
    result['lab_id'] = lab_id
    return result


def restore_lab(manager, lab_id, snapshot_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if not isinstance(snapshot_name, str) or not snapshot_name.strip() or snapshot_name != snapshot_name.strip():
        raise ValueError('snapshot_name must be a nonempty trimmed string')
    _, members = _members(manager, lab_id)
    if not members:
        raise ValueError('Lab has no VMs')
    targets = []
    for vm in members:
        matches = [node.snapshot for node, _ in _nodes(vm.snapshot) if node.name == snapshot_name]
        if len(matches) != 1:
            raise ValueError('Each lab VM must have exactly one matching snapshot')
        targets.append((vm, matches[0]))
    result = {'lab_id': lab_id, 'snapshot_name': snapshot_name, 'dry_run': dry_run,
              'targets': [{'vm': vm.name, 'snapshot_id': snap._moId} for vm, snap in targets],
              'warning': 'Revert discards subsequent changes. Multiple VM tasks are not atomic; inspect each before retry.'}
    if dry_run:
        return result
    submitted = []
    for vm, snap in targets:
        try:
            task = snap.RevertToSnapshot_Task()
            submitted.append({'vm': vm.name, 'task_id': task._moId})
        except Exception as exc:
            result.update(status='partial', submitted=submitted, failed_vm=vm.name, error_type=type(exc).__name__)
            return result
    result.update(status='submitted', submitted=submitted)
    return result


def destroy_lab(manager, lab_id, host_name, confirm=False, dry_run=True, confirm_lab_id='', confirm_folder_id='', confirm_switch_key='', confirm_portgroup_key=''):
    _flags(confirm, dry_run)
    folder, members = _members(manager, lab_id)
    _, switch_name, portgroup_name, _ = _names(lab_id)
    host = _host(manager, host_name)
    if any(vm.runtime.host != host for vm in members):
        raise ValueError('Every lab VM must reside on the specified host')
    if any(str(vm.runtime.powerState) != 'poweredOff' for vm in members):
        raise ValueError('All lab VMs must be powered off before destruction')
    net = _network(host)
    switch = _switch(net, switch_name)
    group = _group(net, portgroup_name)
    if group is not None and group.spec.vswitchName != switch_name:
        raise ValueError('Lab port group is attached to an unexpected switch; refusing destruction')
    switch_key = switch.key if switch else None
    group_key = group.key if group else None
    result = {'lab_id': lab_id, 'vm_names': [vm.name for vm in members], 'host': host_name,
              'folder_id': folder._moId, 'switch_key': switch_key, 'portgroup_key': group_key,
              'dry_run': dry_run, 'warning': 'Destroys marked VM clones and their files. Network/folder cleanup is a separate retry after VM tasks finish.'}
    if dry_run:
        return result
    if confirm_lab_id != lab_id or confirm_folder_id != folder._moId:
        raise ValueError('confirm_lab_id and confirm_folder_id must exactly match the preview')
    if (switch and confirm_switch_key != switch_key) or (group and confirm_portgroup_key != group_key):
        raise ValueError('Switch and port group keys must exactly match the preview')
    if members:
        # Never delete VMs whose backing files are external, chained or shared.
        inventories = _inventory_vms(manager)
        seen_paths = set()
        all_paths = {}
        for other in inventories:
            if other.layoutEx is None:
                raise ValueError('Cannot verify VM file dependencies across inventory')
            for file in (other.layoutEx.file or []):
                all_paths.setdefault(file.name, set()).add(other._moId)
        for vm in members:
            home = vm.config.files.vmPathName
            match = re.fullmatch(r'(\[[^\]]+\] .+)/[^/]+\.vmx', home or '')
            if not match:
                raise ValueError('Cannot verify VM home folder')
            prefix = match.group(1) + '/'
            for file in (vm.layoutEx.file or []):
                if not file.name.startswith(prefix) or all_paths.get(file.name, set()) - {vm._moId}:
                    raise ValueError('Cannot delete VM with external or shared layout files')
            for disk in (d for d in vm.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk)):
                backing = disk.backing
                if (not isinstance(backing, vim.vm.device.VirtualDisk.FlatVer2BackingInfo)
                        or backing.parent is not None or backing.sharing not in (None, 'sharingNone')
                        or not backing.fileName or not backing.fileName.startswith(prefix)):
                    raise ValueError('Cannot delete VM with external, chained or shared disk')
                if backing.fileName in seen_paths or all_paths.get(backing.fileName, set()) - {vm._moId}:
                    raise ValueError('Cannot delete VM with a disk referenced by another VM')
                seen_paths.add(backing.fileName)
        submitted = []
        for vm in members:
            try:
                task = vm.Destroy_Task()
                submitted.append({'vm': vm.name, 'task_id': task._moId})
            except Exception as exc:
                result.update(status='partial', submitted=submitted, failed_vm=vm.name, error_type=type(exc).__name__)
                return result
        result.update(status='submitted', submitted=submitted, next_step='Wait for tasks, then invoke again to clean up network and folder.')
        return result
    # Only after folder contents have actually disappeared: dependency-aware network cleanup.
    try:
        pg = delete_portgroup(manager, host_name, portgroup_name, confirm=True, dry_run=False)
        sw = delete_vswitch(manager, host_name, switch_name, confirm=True, dry_run=False)
        task = folder.Destroy_Task()
    except Exception as exc:
        result.update(status='partial', phase='cleanup', error_type=type(exc).__name__,
                      warning='VMs are gone; inspect network and folder before retrying.')
        return result
    result.update(status='submitted', portgroup_changed=pg['changed'], switch_changed=sw['changed'], folder_task_id=task._moId)
    return result


FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
LAB = {'lab_id': {'type': 'string', 'pattern': '^[a-z0-9][a-z0-9-]{0,31}$'}}
HOST = {'host_name': {'type': 'string', 'minLength': 1}}
TOOLS = [
    ('deployLab', 'Create isolated networking and powered-off VM clones without inherited NICs; not atomic.', {**LAB, **HOST, **PORTS, **MTU, **VLAN, 'original_nic_policy': {'type': 'string', 'enum': NIC_POLICIES}, 'source_vms': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'uniqueItems': True, 'items': {'type': 'string'}}, **FLAGS}, ['lab_id', 'host_name', 'source_vms', 'num_ports', 'mtu', 'vlan_id', 'original_nic_policy'], deploy_lab),
    ('destroyLab', 'Delete marked lab clones and files in stages; exact lab ID, folder ID and network keys from preview required.', {**LAB, **HOST, 'confirm_lab_id': {'type': 'string', 'default': ''}, 'confirm_folder_id': {'type': 'string', 'default': ''}, 'confirm_switch_key': {'type': 'string', 'default': ''}, 'confirm_portgroup_key': {'type': 'string', 'default': ''}, **FLAGS}, ['lab_id', 'host_name'], destroy_lab),
    ('isolateVM', 'Disconnect every VM NIC and disable start-connected in one reconfiguration.', {'vm_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['vm_name'], isolate_vm),
    ('cloneLab', 'Clone marked lab VMs into a new lab and isolated network; not atomic.', {**LAB, 'source_lab_id': {'type': 'string'}, **HOST, **PORTS, **MTU, **VLAN, 'original_nic_policy': {'type': 'string', 'enum': NIC_POLICIES}, **FLAGS}, ['lab_id', 'source_lab_id', 'host_name', 'num_ports', 'mtu', 'vlan_id', 'original_nic_policy'], clone_lab),
    ('snapshotLab', 'Create named snapshots for marked lab VMs; not atomic.', {**LAB, **CAPTURE, 'snapshot_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['lab_id', 'snapshot_name', 'memory', 'quiesce'], snapshot_lab),
    ('restoreLab', 'Revert every marked lab VM to its uniquely named snapshot; not atomic.', {**LAB, 'snapshot_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['lab_id', 'snapshot_name'], restore_lab),
]
