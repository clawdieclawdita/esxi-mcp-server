"""Snapshot operations; callers receive task IDs, never an assumed success."""
import datetime
from network_tools import _nonempty, _vm


def _nodes(snapshot_info):
    pending = [(node, None) for node in (snapshot_info.rootSnapshotList if snapshot_info else [])]
    while pending:
        node, parent = pending.pop()
        yield node, parent
        pending.extend((child, node.snapshot._moId) for child in (node.childSnapshotList or []))


def _serialize(snapshot_info):
    return [{'snapshot_id': node.snapshot._moId, 'parent_id': parent,
             'name': node.name, 'created': node.createTime.isoformat(),
             'current': node.snapshot == snapshot_info.currentSnapshot}
            for node, parent in _nodes(snapshot_info)]


def get_snapshot_tree(manager, vm_name):
    vm = _vm(manager, vm_name)
    return {'vm': vm.name, 'snapshots': _serialize(vm.snapshot)}


def get_snapshot_usage(manager, vm_name):
    """Summarize files referenced by snapshot layouts, not exclusive consumption."""
    vm = _vm(manager, vm_name)
    layout = vm.layoutEx
    if layout is None:
        raise ValueError('VM extended file layout unavailable')
    files = {f.key: f for f in (layout.file or [])}
    snapshots = []
    for snapshot in (layout.snapshot or []):
        keys = set()
        for key in (snapshot.dataKey, snapshot.memoryKey):
            if key is not None and key in files:
                keys.add(key)
        for disk in (snapshot.disk or []):
            for unit in (disk.chain or []):
                keys.update(unit.fileKey or [])
        missing = keys.difference(files)
        known = [files[key] for key in keys if key in files]
        snapshots.append({'snapshot_id': snapshot.key._moId,
                          'referenced_file_count': len(keys),
                          'referenced_files_bytes': sum(f.size for f in known if f.size is not None),
                          'missing_file_keys': sorted(missing),
                          'unknown_size_count': sum(f.size is None for f in known)})
    return {'vm': vm_name, 'snapshots': snapshots,
            'layout_timestamp': layout.timestamp.isoformat() if layout.timestamp else None,
            'warning': 'Files may include shared or base disks; sizes are referenced logical file sizes, not exclusive snapshot consumption. Values can overlap between snapshots.'}


def revert_snapshot(manager, vm_name, snapshot_id, confirm=False, dry_run=True):
    _nonempty(snapshot_id, 'snapshot_id')
    if type(confirm) is not bool or type(dry_run) is not bool:
        raise ValueError('confirm and dry_run must be booleans')
    vm = _vm(manager, vm_name)
    matches = [n.snapshot for n, _ in _nodes(vm.snapshot) if n.snapshot._moId == snapshot_id]
    if len(matches) != 1:
        raise ValueError('Snapshot ID not found or ambiguous on this VM')
    result = {'vm': vm_name, 'snapshot_id': snapshot_id, 'dry_run': dry_run,
              'warning': 'Reverting discards changes since the snapshot. Inspect task status before retry.'}
    if dry_run:
        return result
    if not confirm:
        raise ValueError('confirm=true required to revert a snapshot')
    task = matches[0].RevertToSnapshot_Task()
    result.update(status='submitted', task_id=task._moId)
    return result


def consolidate_disks(manager, vm_name, confirm=False, dry_run=True):
    if type(confirm) is not bool or type(dry_run) is not bool:
        raise ValueError('confirm and dry_run must be booleans')
    vm = _vm(manager, vm_name)
    needed = vm.runtime.consolidationNeeded
    result = {'vm': vm_name, 'consolidation_needed': needed, 'dry_run': dry_run}
    if dry_run or not needed:
        return result
    if not confirm:
        raise ValueError('confirm=true required to consolidate disks')
    task = vm.ConsolidateVMDisks_Task()
    result.update(status='submitted', task_id=task._moId,
                  warning='Inspect task status before retrying.')
    return result


def find_old_snapshots(manager, vm_names, days):
    if not isinstance(vm_names, list) or not vm_names or len(vm_names) > 100:
        raise ValueError('vm_names must contain between 1 and 100 names')
    if any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in vm_names):
        raise ValueError('VM names must be nonempty trimmed strings')
    if type(days) is not int or not 0 <= days <= 36500:
        raise ValueError('days must be an integer from 0 to 36500')
    if len(set(vm_names)) != len(vm_names):
        raise ValueError('Duplicate VM names are not allowed')
    threshold = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    results = []
    for name in vm_names:
        vm = _vm(manager, name)
        for node, parent in _nodes(vm.snapshot):
            created = node.createTime
            if created.tzinfo is None:
                raise ValueError('Snapshot timestamp has no timezone; age cannot be safely calculated')
            if created < threshold:
                results.append({'vm': name, 'snapshot_id': node.snapshot._moId, 'parent_id': parent,
                                'name': node.name, 'created': created.isoformat()})
    return {'threshold': threshold.isoformat(), 'snapshots': results,
            'warning': 'Age uses the MCP server clock; incorrect host clock can invalidate results.'}


def create_bulk_snapshots(manager, vm_names, name, description='', confirm=False, dry_run=True):
    if not isinstance(vm_names, list) or not vm_names or len(vm_names) > 100:
        raise ValueError('vm_names must contain between 1 and 100 names')
    if any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in vm_names):
        raise ValueError('VM names must be nonempty trimmed strings')
    if len(set(vm_names)) != len(vm_names):
        raise ValueError('Duplicate VM names are not allowed')
    _nonempty(name, 'name')
    if not isinstance(description, str) or type(confirm) is not bool or type(dry_run) is not bool:
        raise ValueError('Invalid description, confirmation, or dry_run')
    vms = [_vm(manager, vm_name) for vm_name in vm_names]
    for vm in vms:
        if any(n.name == name for n, _ in _nodes(vm.snapshot)):
            raise ValueError(f'Snapshot name already exists on VM {vm.name}')
    result = {'dry_run': dry_run, 'vms': list(vm_names), 'snapshot_name': name,
              'warning': 'Bulk operation is not atomic; inspect every task and VM before retrying.'}
    if dry_run:
        return result
    if not confirm:
        raise ValueError('confirm=true required to create multiple snapshots')
    submitted = []
    for vm in vms:
        try:
            task = vm.CreateSnapshot_Task(name=name, description=description, memory=False, quiesce=False)
            submitted.append({'vm': vm.name, 'task_id': task._moId, 'status': 'submitted'})
        except Exception as exc:
            result.update(status='partial', submitted=submitted,
                          failed_vm=vm.name, error_type=type(exc).__name__)
            return result
    result.update(status='submitted', submitted=submitted)
    return result


VM = {'vm_name': {'type': 'string', 'minLength': 1}}
FLAGS = {'confirm': {'type': 'boolean', 'default': False}, 'dry_run': {'type': 'boolean', 'default': True}}
NAMES = {'vm_names': {'type': 'array', 'minItems': 1, 'maxItems': 100,
                      'uniqueItems': True, 'items': {'type': 'string', 'minLength': 1}}}
TOOLS = [
    ('getSnapshotTree', 'Get the snapshot tree and current snapshot of a VM.', VM, ['vm_name'], get_snapshot_tree),
    ('getSnapshotUsage', 'Report sizes of files referenced by snapshots; shared files may be counted multiple times.', VM, ['vm_name'], get_snapshot_usage),
    ('revertSnapshot', 'Revert a VM to a specific snapshot; dry-run by default and confirm required.',
     {**VM, 'snapshot_id': {'type': 'string', 'minLength': 1}, **FLAGS}, ['vm_name', 'snapshot_id'], revert_snapshot),
    ('consolidateDisks', 'Consolidate a VM only when needed; dry-run by default and confirm required.',
     {**VM, **FLAGS}, ['vm_name'], consolidate_disks),
    ('findOldSnapshots', 'Find snapshots older than a number of days among explicitly named VMs.',
     {**NAMES, 'days': {'type': 'integer', 'minimum': 0, 'maximum': 36500}}, ['vm_names', 'days'], find_old_snapshots),
    ('createBulkSnapshots', 'Create disk-only snapshots on selected VMs; not atomic; dry-run by default and confirm required.',
     {**NAMES, 'name': {'type': 'string', 'minLength': 1}, 'description': {'type': 'string'}, **FLAGS},
     ['vm_names', 'name'], create_bulk_snapshots),
]
