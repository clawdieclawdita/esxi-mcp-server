"""Guarded virtual disk and ISO operations. No datastore file deletion."""
import copy
import re
from pyVmomi import vim
from network_tools import _vm, _host, _nonempty
from inventory_tools import _datastore
from vm_tools import _flags


def _device(vm, key, kind):
    if type(key) is not int:
        raise ValueError('device_key must be an integer')
    if vm.config is None:
        raise ValueError('VM configuration unavailable')
    matches = [d for d in vm.config.hardware.device if isinstance(d, kind) and d.key == key]
    if len(matches) != 1:
        raise ValueError('Device key not found or ambiguous')
    return matches[0]


def _task(vm, change, result):
    config = vim.vm.ConfigSpec(deviceChange=[change], changeVersion=vm.config.changeVersion)
    task = vm.ReconfigVM_Task(spec=config)
    result.update(status='submitted', task_id=task._moId,
                  warning='Inspect task and VM configuration before retrying.')
    return result


def _powered_off(vm):
    if str(vm.runtime.powerState) != 'poweredOff':
        raise ValueError('This disk operation requires a powered-off VM')


DISK_MODES = ['persistent', 'independent_persistent', 'independent_nonpersistent']


def _check_mount(vm, ds, write=False):
    host = vm.runtime.host
    mounts = [m.mountInfo for m in (ds.host or []) if m.key == host]
    if len(mounts) != 1 or not mounts[0].mounted or not mounts[0].accessible:
        raise ValueError('Datastore must be mounted and accessible on the VM host')
    if write and mounts[0].accessMode != 'readWrite':
        raise ValueError('Datastore must be writable on the VM host')


def add_virtual_disk(manager, vm_name, controller_key, disk_name, capacity_gb, datastore,
                     unit_number, disk_mode, thin, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if type(capacity_gb) is not int or not 1 <= capacity_gb <= 65536:
        raise ValueError('capacity_gb must be an integer from 1 to 65536')
    _nonempty(datastore, 'datastore')
    if re.search(r'[\[\]/\\\x00-\x1f]', datastore) or datastore in ('.', '..'):
        raise ValueError('Invalid datastore name')
    if type(unit_number) is not int or not 0 <= unit_number <= 15:
        raise ValueError('unit_number must be a SCSI slot from 0 to 15')
    if disk_mode not in DISK_MODES:
        raise ValueError(f'disk_mode must be one of {DISK_MODES}')
    if type(thin) is not bool:
        raise ValueError('thin must be boolean')
    if not isinstance(disk_name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.vmdk', disk_name):
        raise ValueError('disk_name must be a simple .vmdk filename')
    vm = _vm(manager, vm_name)
    _powered_off(vm)
    if vm.snapshot and vm.snapshot.rootSnapshotList:
        raise ValueError('Cannot add a disk while VM snapshots exist')
    controller = _device(vm, controller_key, vim.vm.device.VirtualSCSIController)
    match = re.fullmatch(r'\[([^\]]+)\] (.+)/[^/]+\.vmx', vm.config.files.vmPathName)
    if not match or '\\' in match.group(2) or any(part in ('', '.', '..') for part in match.group(2).split('/')):
        raise ValueError('VM home datastore path is unavailable or invalid')
    ds = _datastore(manager, datastore)
    _check_mount(vm, ds, write=True)
    summary = ds.summary
    if not summary.accessible or summary.maintenanceMode not in (None, 'normal'):
        raise ValueError('Datastore unavailable or in maintenance')
    size = capacity_gb * 1024**3
    if summary.freeSpace is None or size > summary.freeSpace:
        raise ValueError('Insufficient free space for full disk capacity')
    info = ds.info
    if any(limit and size > limit for limit in (info.maxVirtualDiskCapacity, info.maxFileSize)):
        raise ValueError('Disk capacity exceeds datastore limit')
    if thin and not ds.capability.perFileThinProvisioningSupported:
        raise ValueError('Datastore does not advertise per-file thin provisioning')
    file_name = f'[{datastore}] {match.group(2)}/{disk_name}'
    layout = vm.layoutEx
    if layout is None:
        raise ValueError('VM file layout unavailable; cannot check filename collision')
    if any(f.name == file_name for f in (layout.file or [])):
        raise ValueError('Disk filename already exists in VM file layout')
    used = {d.unitNumber for d in vm.config.hardware.device if d.controllerKey == controller.key}
    if unit_number in used or unit_number in (7, controller.scsiCtlrUnitNumber):
        raise ValueError('unit_number is occupied or reserved on this SCSI controller')
    result = {'vm': vm_name, 'controller_key': controller_key, 'unit_number': unit_number,
              'datastore': datastore, 'disk_mode': disk_mode, 'file': file_name,
              'capacity_gb': capacity_gb, 'thin': thin, 'dry_run': dry_run,
              'warning': 'Destination directory and collisions outside VM layout are checked by ESXi.'}
    if disk_mode == 'independent_nonpersistent':
        result['warning'] += ' Disk changes are discarded on power-off or reset.'
    backing = vim.vm.device.VirtualDisk.FlatVer2BackingInfo(fileName=file_name, datastore=ds,
                                                            diskMode=disk_mode, thinProvisioned=thin)
    disk = vim.vm.device.VirtualDisk(key=-1, controllerKey=controller_key, unitNumber=unit_number,
                                     backing=backing, capacityInKB=capacity_gb * 1024 * 1024)
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.add,
        fileOperation=vim.vm.device.VirtualDeviceSpec.FileOperation.create, device=disk)
    return result if dry_run else _task(vm, change, result)


def expand_virtual_disk(manager, vm_name, device_key, capacity_gb, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if type(capacity_gb) is not int or not 1 <= capacity_gb <= 65536:
        raise ValueError('capacity_gb must be an integer from 1 to 65536')
    vm = _vm(manager, vm_name)
    _powered_off(vm)
    if vm.snapshot and vm.snapshot.rootSnapshotList:
        raise ValueError('Cannot expand a disk while VM snapshots exist')
    disk = _device(vm, device_key, vim.vm.device.VirtualDisk)
    if not isinstance(disk.backing, vim.vm.device.VirtualDisk.FlatVer2BackingInfo):
        raise ValueError('Only standard flat VMDK backing is supported')
    new_kb = capacity_gb * 1024 * 1024
    if new_kb < disk.capacityInKB:
        raise ValueError('Disk shrink is not supported')
    result = {'vm': vm_name, 'device_key': device_key, 'previous_capacity_kb': disk.capacityInKB,
              'capacity_gb': capacity_gb, 'changed': new_kb != disk.capacityInKB, 'dry_run': dry_run,
              'warning': 'Guest partitions and filesystems are not resized.'}
    if dry_run or not result['changed']:
        return result
    device = copy.deepcopy(disk)
    device.capacityInKB = new_kb
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=device)
    return _task(vm, change, result)


def remove_virtual_disk(manager, vm_name, device_key, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    vm = _vm(manager, vm_name)
    _powered_off(vm)
    if vm.snapshot and vm.snapshot.rootSnapshotList:
        raise ValueError('Cannot detach a disk while VM snapshots exist')
    disk = _device(vm, device_key, vim.vm.device.VirtualDisk)
    result = {'vm': vm_name, 'device_key': device_key, 'dry_run': dry_run,
              'warning': 'Only detaches the disk; backing files are NOT deleted.'}
    if dry_run:
        return result
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.remove, device=disk)
    return _task(vm, change, result)


def _iso_path(manager, iso_path):
    if not isinstance(iso_path, str):
        raise ValueError('iso_path must be a datastore path')
    match = re.fullmatch(r'\[([^\]]+)\] (.+)', iso_path)
    if not match or not match.group(2).lower().endswith('.iso'):
        raise ValueError('iso_path must be in [datastore] folder/file.iso format')
    if '\\' in match.group(2) or any(x in ('', '.', '..') for x in match.group(2).split('/')):
        raise ValueError('ISO path contains invalid path components')
    datastore = _datastore(manager, match.group(1))
    if not datastore.summary.accessible:
        raise ValueError('ISO datastore is inaccessible')
    return datastore


def mount_iso(manager, vm_name, device_key, iso_path, start_connected, connected,
              allow_guest_control, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if any(type(flag) is not bool for flag in (start_connected, connected, allow_guest_control)):
        raise ValueError('start_connected, connected and allow_guest_control must be booleans')
    datastore = _iso_path(manager, iso_path)
    vm = _vm(manager, vm_name)
    state = str(vm.runtime.powerState)
    if state not in ('poweredOn', 'poweredOff') or (connected and state != 'poweredOn'):
        raise ValueError('VM must be on or off; connected=true requires a powered-on VM')
    _check_mount(vm, datastore)
    cd = _device(vm, device_key, vim.vm.device.VirtualCdrom)
    result = {'vm': vm_name, 'device_key': device_key, 'iso_path': iso_path, 'dry_run': dry_run,
              'start_connected': start_connected, 'connected': connected, 'allow_guest_control': allow_guest_control,
              'warning': 'ISO existence and media readability are validated by ESXi when the task runs.'}
    device = copy.deepcopy(cd)
    device.backing = vim.vm.device.VirtualCdrom.IsoBackingInfo(fileName=iso_path, datastore=datastore)
    device.connectable = vim.vm.device.VirtualDevice.ConnectInfo(
        startConnected=start_connected, connected=connected, allowGuestControl=allow_guest_control)
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=device)
    return result if dry_run else _task(vm, change, result)


def unmount_iso(manager, vm_name, device_key, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    vm = _vm(manager, vm_name)
    cd = _device(vm, device_key, vim.vm.device.VirtualCdrom)
    is_iso = isinstance(cd.backing, vim.vm.device.VirtualCdrom.IsoBackingInfo)
    result = {'vm': vm_name, 'device_key': device_key, 'changed': is_iso, 'dry_run': dry_run}
    if dry_run or not is_iso:
        return result
    device = copy.deepcopy(cd)
    device.backing = vim.vm.device.VirtualCdrom.AtapiBackingInfo(deviceName='', useAutoDetect=True)
    if device.connectable is None:
        device.connectable = vim.vm.device.VirtualDevice.ConnectInfo()
    device.connectable.startConnected = False
    device.connectable.connected = False
    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=device)
    return _task(vm, change, result)


def set_boot_order(manager, vm_name, order, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    if not isinstance(order, list) or not 1 <= len(order) <= 16:
        raise ValueError('order must contain between 1 and 16 entries')
    vm = _vm(manager, vm_name)
    _powered_off(vm)
    boot_devices, seen = [], set()
    for item in order:
        if not isinstance(item, dict) or set(item) - {'type', 'device_key'}:
            raise ValueError('Each boot entry must have only type and optional device_key')
        kind = item.get('type')
        key = item.get('device_key')
        if kind in ('disk', 'network'):
            if type(key) is not int:
                raise ValueError('Disk and network boot entries require an integer device_key')
            device_type = vim.vm.device.VirtualDisk if kind == 'disk' else vim.vm.device.VirtualEthernetCard
            _device(vm, key, device_type)
            boot_type = vim.vm.BootOptions.BootableDiskDevice if kind == 'disk' else vim.vm.BootOptions.BootableEthernetDevice
            entry = boot_type(deviceKey=key)
            identity = (kind, key)
        elif kind in ('cdrom', 'floppy') and key is None:
            device_type = vim.vm.device.VirtualCdrom if kind == 'cdrom' else vim.vm.device.VirtualFloppy
            if not any(isinstance(d, device_type) for d in vm.config.hardware.device):
                raise ValueError(f'VM has no {kind} device')
            entry = (vim.vm.BootOptions.BootableCdromDevice() if kind == 'cdrom'
                     else vim.vm.BootOptions.BootableFloppyDevice())
            identity = (kind, None)
        else:
            raise ValueError('Unsupported boot entry')
        if identity in seen:
            raise ValueError('Duplicate boot entry')
        seen.add(identity)
        boot_devices.append(entry)
    result = {'vm': vm_name, 'order': order, 'dry_run': dry_run,
              'warning': 'Firmware and guest support determine whether a device is bootable.'}
    if dry_run:
        return result
    options = copy.deepcopy(vm.config.bootOptions) if vm.config.bootOptions else vim.vm.BootOptions()
    options.bootOrder = boot_devices
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(bootOptions=options, changeVersion=vm.config.changeVersion))
    result.update(status='submitted', task_id=task._moId)
    return result


def rescan_storage(manager, host_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    host = _host(manager, host_name)
    system = host.configManager.storageSystem
    if system is None:
        raise ValueError('Host storage system unavailable')
    result = {'host': host_name, 'dry_run': dry_run, 'operations': ['rescan_all_hba', 'rescan_vmfs'],
              'warning': 'Discovery can change visible storage; the two operations are not atomic.'}
    if dry_run:
        return result
    system.RescanAllHba()
    try:
        system.RescanVmfs()
    except Exception as exc:
        result.update(status='partial', completed=['rescan_all_hba'], error_type=type(exc).__name__)
        return result
    result['status'] = 'request_completed'
    return result


VM = {'vm_name': {'type': 'string', 'minLength': 1}}
KEY = {'device_key': {'type': 'integer'}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('setBootOrder', 'Set ordered disk, network, CD-ROM or floppy boot devices on a powered-off VM.', {**VM, 'order': {'type': 'array', 'minItems': 1, 'maxItems': 16, 'items': {'type': 'object', 'properties': {'type': {'type': 'string', 'enum': ['disk', 'network', 'cdrom', 'floppy']}, 'device_key': {'type': 'integer'}}, 'required': ['type'], 'additionalProperties': False}}, **FLAGS}, ['vm_name', 'order'], set_boot_order),
    ('rescanStorage', 'Rescan all HBAs then VMFS on a host; operation is not atomic.', {'host_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['host_name'], rescan_storage),
    ('addVirtualDisk', 'Create a disk in the VM-relative directory on the selected datastore. Independent nonpersistent changes are discarded on power-off.',
     {**VM, 'controller_key': {'type': 'integer'}, 'disk_name': {'type': 'string'},
      'capacity_gb': {'type': 'integer', 'minimum': 1, 'maximum': 65536}, 'thin': {'type': 'boolean'},
      'datastore': {'type': 'string', 'minLength': 1}, 'disk_mode': {'type': 'string', 'enum': DISK_MODES},
      'unit_number': {'type': 'integer', 'minimum': 0, 'maximum': 15, 'not': {'const': 7}}, **FLAGS},
     ['vm_name', 'controller_key', 'disk_name', 'capacity_gb', 'datastore', 'unit_number', 'disk_mode', 'thin'], add_virtual_disk),
    ('expandVirtualDisk', 'Grow a flat VMDK on a powered-off VM without snapshots; guest filesystem is not expanded.', {**VM, **KEY, 'capacity_gb': {'type': 'integer', 'minimum': 1}, **FLAGS}, ['vm_name', 'device_key', 'capacity_gb'], expand_virtual_disk),
    ('removeVirtualDisk', 'Detach a virtual disk from a powered-off VM; never deletes the backing files.', {**VM, **KEY, **FLAGS}, ['vm_name', 'device_key'], remove_virtual_disk),
    ('mountISO', 'Attach an ISO to an existing CD drive. connected=true requires a running VM.',
     {**VM, **KEY, 'iso_path': {'type': 'string', 'minLength': 1}, 'start_connected': {'type': 'boolean'},
      'connected': {'type': 'boolean'}, 'allow_guest_control': {'type': 'boolean'}, **FLAGS},
     ['vm_name', 'device_key', 'iso_path', 'start_connected', 'connected', 'allow_guest_control'], mount_iso),
    ('unmountISO', 'Unmount an ISO from an existing CD drive.', {**VM, **KEY, **FLAGS}, ['vm_name', 'device_key'], unmount_iso),
]
