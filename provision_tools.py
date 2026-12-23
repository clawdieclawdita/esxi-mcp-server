"""Explicit VM creation for standalone hosts with standard networks."""
import time
from pyVmomi import vim
from network_tools import _host, _nonempty
from inventory_tools import _datastore
from storage_tools import _iso_path
from datastore_tools import browse_datastore

D = vim.vm.device
SCSI = {'pvscsi': D.ParaVirtualSCSIController, 'lsisas': D.VirtualLsiLogicSASController}
NIC = {'vmxnet3': D.VirtualVmxnet3, 'e1000e': D.VirtualE1000e}
TEXT = {'type': 'string', 'minLength': 1}
POS = {'type': 'integer', 'minimum': 1}
BOOL = {'type': 'boolean'}
BASE = dict(name=TEXT, host_name=TEXT, cpu=POS, memory=POS, disk_gb=POS, guest_id=TEXT,
            network=TEXT, datastore=TEXT, thin=BOOL, power_on=BOOL,
            scsi=dict(TEXT, enum=list(SCSI)), nic=dict(TEXT, enum=list(NIC)),
            firmware=dict(TEXT, enum=['bios', 'efi']))
INSTALL = dict(BASE, iso_path=TEXT, boot_first=dict(TEXT, enum=['cdrom', 'disk']))
FLAGS = dict(confirm=dict(BOOL, default=False), dry_run=dict(BOOL, default=True))


class InputError(ValueError):
    pass


def _validate(fields, args):
    missing = fields.keys() - args.keys()
    if missing:
        raise InputError('Ask the user for: ' + ', '.join(sorted(missing)))
    if args.keys() - fields.keys() - FLAGS.keys():
        raise InputError('Unexpected parameters')
    for key, schema in {**fields, **FLAGS}.items():
        value = args.get(key, schema.get('default'))
        if schema['type'] == 'boolean':
            if type(value) is not bool:
                raise InputError('Expected boolean: ' + key)
        elif schema['type'] == 'integer':
            if type(value) is not int or value < 1:
                raise InputError('Expected positive integer: ' + key)
        else:
            _nonempty(value, key)
            if 'enum' in schema and value not in schema['enum']:
                raise InputError('Unsupported choice: ' + key)
    for key in ('name', 'datastore'):
        if args[key] in ('.', '..') or any(c in args[key] for c in '/\\[]\0'):
            raise InputError('Invalid ' + key)
    if not args.get('dry_run', True) and not args.get('confirm'):
        raise InputError('Execution requires explicit confirmation')


def _media(manager, host, path):
    ds = _iso_path(manager, path)
    if ds not in host.datastore:
        raise InputError('ISO datastore unavailable on selected host')
    folder = path.split('] ', 1)[1].rpartition('/')[0]
    listing = browse_datastore(manager, ds.name, folder, max_results=2000)
    if not any(e['path'] == path and e['type'].endswith('IsoImageInfo') for e in listing['entries'] or []):
        raise InputError('Cannot verify exact ISO file')
    return ds


def _spec(a, ds, net, media):
    # Negative keys are local references within this one CreateVM spec.
    ctrl = SCSI[a['scsi']](key=-101, busNumber=0, sharedBus='noSharing')
    disk = D.VirtualDisk(key=-102, controllerKey=ctrl.key, unitNumber=0,
        capacityInKB=a['disk_gb'] << 20, backing=D.VirtualDisk.FlatVer2BackingInfo(
            fileName=f'[{ds.name}]', datastore=ds, diskMode='persistent', thinProvisioned=a['thin']))
    card = NIC[a['nic']](key=-103, addressType='generated',
        backing=D.VirtualEthernetCard.NetworkBackingInfo(network=net, deviceName=net.name))
    devices = [ctrl, disk, card]
    cfg = vim.vm.ConfigSpec(name=a['name'], guestId=a['guest_id'], firmware=a['firmware'],
        memoryMB=a['memory'], numCPUs=a['cpu'], files=vim.vm.FileInfo(vmPathName=f'[{ds.name}]'))
    if media is not None:
        sata = D.VirtualAHCIController(key=-104, busNumber=0)
        cd = D.VirtualCdrom(key=-105, controllerKey=sata.key, unitNumber=0,
            backing=D.VirtualCdrom.IsoBackingInfo(fileName=a['iso_path'], datastore=media),
            connectable=D.VirtualDevice.ConnectInfo(startConnected=True, connected=False, allowGuestControl=False))
        devices.extend([sata, cd])
        boot = vim.vm.BootOptions
        order = [boot.BootableCdromDevice(), boot.BootableDiskDevice(deviceKey=disk.key)]
        cfg.bootOptions = boot(bootOrder=order if a['boot_first'] == 'cdrom' else order[::-1])
    cfg.deviceChange = [D.VirtualDeviceSpec(operation='add', device=d,
                        fileOperation='create' if d is disk else None) for d in devices]
    return cfg


def _wait(task, result, stage):
    result.update(stage=stage, task_id=task._moId)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        info = task.info
        if info.state in ('success', 'error'):
            result['status'] = info.state
            return info
        time.sleep(.25)
    result.update(status='pending', warning='Check task before retrying; no further steps scheduled')
    return None


def _run(manager, fields, a):
    _validate(fields, a)
    host = _host(manager, a['host_name'], allow_ip=True)
    if host.runtime.connectionState != 'connected' or host.runtime.inMaintenanceMode:
        raise InputError('Host unavailable')
    if manager.find_vm(a['name']) is not None:
        raise InputError('VM name already exists')
    hw = host.summary.hardware
    used = host.summary.quickStats.overallMemoryUsage
    if used is None or a['cpu'] > hw.numCpuThreads or a['memory'] + used > hw.memorySize >> 20:
        raise InputError('Insufficient or unknown host resources')
    ds = _datastore(manager, a['datastore'])
    if ds not in host.datastore or not ds.summary.accessible or ds.summary.freeSpace < a['disk_gb'] << 30:
        raise InputError('Insufficient space or datastore unavailable')
    networks = [n for n in host.network if n.name == a['network']]
    if len(networks) != 1 or networks[0].__class__ != vim.Network:
        raise InputError('Select one standard host network')
    media = _media(manager, host, a['iso_path']) if 'iso_path' in a else None
    cfg = _spec(a, ds, networks[0], media)
    result = dict(request=a, dry_run=a.get('dry_run', True), status='preview')
    if result['dry_run']:
        return result
    folder = manager.datacenter_obj.vmFolder
    task = folder.CreateVM_Task(config=cfg, pool=host.parent.resourcePool, host=host)
    info = _wait(task, result, 'create')
    if not info or info.state != 'success':
        return result
    vm = info.result
    result.update(created=True, vm_id=vm._moId, create_task=task._moId)
    if a['power_on']:
        try:
            _wait(vm.PowerOnVM_Task(), result, 'power_on')
        except Exception:
            result.update(status='unknown', stage='power_on', warning='VM created; inspect power state before retrying')
            return result
    result['power_state'] = vm.runtime.powerState
    if result['status'] == 'success' and a['power_on'] and result['power_state'] != 'poweredOn':
        result['status'] = 'power_unverified'
    return result


def create_vm(manager, **args):
    return _run(manager, BASE, args)


def provision_vm(manager, **args):
    return _run(manager, INSTALL, args)


HELP = ' Ask user for all configuration; memory in MiB, disk_gb in GiB. Preview until confirm=true and dry_run=false.'
TOOLS = [
    ('createVM', 'Create VM without installation media.' + HELP, {**BASE, **FLAGS}, list(BASE), create_vm),
    ('provisionVM', 'Create VM with exact [datastore] folder/file.iso and boot priority.' + HELP,
     {**INSTALL, **FLAGS}, list(INSTALL), provision_vm),
]
