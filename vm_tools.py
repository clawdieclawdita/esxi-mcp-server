"""Guarded VM reconfiguration tools; no connectivity is established here."""
from pyVmomi import vim
from network_tools import _nonempty, _vm


def _flags(confirm, dry_run):
    if type(confirm) is not bool or type(dry_run) is not bool:
        raise ValueError('confirm and dry_run must be booleans')
    if not dry_run and not confirm:
        raise ValueError('confirm=true required when dry_run=false')


def _positive(value, name):
    if type(value) is not int or value < 1:
        raise ValueError(f'{name} must be a positive integer')


def set_vm_cpu(manager, vm_name, cpu_count, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _positive(cpu_count, 'cpu_count')
    vm = _vm(manager, vm_name)
    cfg = vm.config
    if cfg is None:
        raise ValueError('VM configuration unavailable')
    old = cfg.hardware.numCPU
    if cpu_count != old and str(vm.runtime.powerState) != 'poweredOff':
        if cpu_count < old or not cfg.cpuHotAddEnabled:
            raise ValueError('CPU change requires powered-off VM or supported CPU hot-add')
    cores_per_socket = cfg.hardware.numCoresPerSocket
    if not cores_per_socket or cpu_count % cores_per_socket != 0:
        raise ValueError('CPU count must be divisible by existing cores per socket')
    result = {'vm': vm_name, 'previous_cpu_count': old, 'cpu_count': cpu_count,
              'dry_run': dry_run, 'changed': cpu_count != old}
    if dry_run or cpu_count == old:
        return result
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(numCPUs=cpu_count))
    result.update(status='submitted', task_id=task._moId,
                  warning='Check task status and VM configuration before retrying.')
    return result


def set_vm_memory(manager, vm_name, memory_mb, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _positive(memory_mb, 'memory_mb')
    vm = _vm(manager, vm_name)
    cfg = vm.config
    if cfg is None:
        raise ValueError('VM configuration unavailable')
    old = cfg.hardware.memoryMB
    if memory_mb != old and str(vm.runtime.powerState) != 'poweredOff':
        if memory_mb < old or not cfg.memoryHotAddEnabled:
            raise ValueError('Memory change requires powered-off VM or supported memory hot-add')
    result = {'vm': vm_name, 'previous_memory_mb': old, 'memory_mb': memory_mb,
              'dry_run': dry_run, 'changed': memory_mb != old}
    if dry_run or memory_mb == old:
        return result
    task = vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(memoryMB=memory_mb))
    result.update(status='submitted', task_id=task._moId,
                  warning='Check task status and VM configuration before retrying.')
    return result


def rename_vm(manager, vm_name, new_name, confirm=False, dry_run=True):
    _flags(confirm, dry_run)
    _nonempty(new_name, 'new_name')
    vm = _vm(manager, vm_name)
    result = {'vm_id': vm._moId, 'previous_name': vm.name, 'new_name': new_name,
              'dry_run': dry_run, 'changed': vm.name != new_name,
              'warning': 'Renaming does not rename VM files. Check task status before retrying.'}
    if dry_run or vm.name == new_name:
        return result
    # VMware itself enforces inventory naming rules and name collisions.
    task = vm.Rename_Task(newName=new_name)
    result.update(status='submitted', task_id=task._moId)
    return result


VM = {'vm_name': {'type': 'string', 'minLength': 1}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
TOOLS = [
    ('setVMCPU', 'Change vCPU count, enforcing powered-state/hot-add safeguards; dry-run by default.',
     {**VM, 'cpu_count': {'type': 'integer', 'minimum': 1}, **FLAGS}, ['vm_name', 'cpu_count'], set_vm_cpu),
    ('setVMMemory', 'Change VM memory in MB, enforcing powered-state/hot-add safeguards; dry-run by default.',
     {**VM, 'memory_mb': {'type': 'integer', 'minimum': 1}, **FLAGS}, ['vm_name', 'memory_mb'], set_vm_memory),
    ('renameVM', 'Rename VM inventory entry, not its files; dry-run by default.',
     {**VM, 'new_name': {'type': 'string', 'minLength': 1}, **FLAGS}, ['vm_name', 'new_name'], rename_vm),
]
