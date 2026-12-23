"""Bounded read-only datastore searches and conservative disk candidates."""
import time
from pyVmomi import vim
from inventory_tools import _datastore


def _folder(datastore_name, folder):
    if not isinstance(folder, str) or folder.startswith('/') or '\\' in folder:
        raise ValueError('folder must be a relative datastore path')
    if folder and any(part in ('', '.', '..') for part in folder.split('/')):
        raise ValueError('folder contains invalid components')
    return f'[{datastore_name}]' + (f' {folder}' if folder else '')


def _search(manager, datastore_name, folder, recursive, iso_only=False, max_results=500):
    if type(recursive) is not bool or type(max_results) is not int or not 1 <= max_results <= 2000:
        raise ValueError('Invalid recursive flag or max_results (1..2000)')
    ds = _datastore(manager, datastore_name)
    if not ds.summary.accessible or ds.browser is None:
        raise ValueError('Datastore or its browser is unavailable')
    path = _folder(datastore_name, folder)
    spec = vim.host.DatastoreBrowser.SearchSpec(details=vim.host.DatastoreBrowser.FileInfo.Details(fileType=True, fileSize=True, modification=True))
    if iso_only:
        spec.matchPattern = ['*.iso', '*.ISO']
    task = (ds.browser.SearchDatastoreSubFolders_Task(datastorePath=path, searchSpec=spec) if recursive
            else ds.browser.SearchDatastore_Task(datastorePath=path, searchSpec=spec))
    deadline = time.monotonic() + 15
    while True:
        info = task.info
        if info.state == vim.TaskInfo.State.error:
            raise RuntimeError(f'Datastore search task failed: {task._moId}')
        if info.state == vim.TaskInfo.State.success:
            break
        if time.monotonic() >= deadline:
            return {'status': 'pending', 'task_id': task._moId, 'entries': None,
                    'warning': 'Search still running; inspect task before retrying.'}
        time.sleep(0.25)
    folders = info.result if recursive else [info.result]
    entries = []
    truncated = False
    for item in (folders or []):
        for f in (item.file or []):
            if len(entries) >= max_results:
                truncated = True
                break
            parent = item.folderPath.rstrip('/')
            full_path = (parent.rstrip() + ' ' + f.path if parent.rstrip() == f'[{datastore_name}]'
                         else parent + '/' + f.path)
            entries.append({'folder': item.folderPath, 'name': f.path,
                            'path': full_path,
                            'type': type(f).__name__, 'size_bytes': f.fileSize,
                            'modified': f.modification.isoformat() if f.modification else None})
        if truncated:
            break
    return {'status': 'success', 'task_id': task._moId, 'entries': entries, 'truncated': truncated,
            'warning': 'max_results limits the returned list, not the server-side search.'}


def browse_datastore(manager, datastore_name, folder='', max_results=500):
    return _search(manager, datastore_name, folder, False, False, max_results)


def list_isos(manager, datastore_name, folder='', max_results=500):
    return _search(manager, datastore_name, folder, True, True, max_results)


def find_orphaned_disks(manager, datastore_name, folder='', max_results=2000):
    result = _search(manager, datastore_name, folder, True, False, max_results)
    if result['status'] != 'success':
        return result
    if result['truncated']:
        raise ValueError('Search exceeded max_results; narrow folder before scanning')
    view = manager.content.viewManager.CreateContainerView(manager.content.rootFolder, [vim.VirtualMachine], True)
    try:
        referenced = set()
        for vm in view.view:
            if vm.layoutEx is None:
                raise ValueError('VM file layout unavailable; cannot compare inventory safely')
            referenced.update(f.name for f in (vm.layoutEx.file or []))
    finally:
        view.Destroy()
    candidates = [item for item in result['entries'] if item['path'].lower().endswith('.vmdk')
                  and item['path'] not in referenced]
    return {'status': 'success', 'datastore': datastore_name, 'candidates': candidates,
            'warning': 'Candidates only, NOT confirmed orphans: unregistered VMs, inaccessible inventory, linked disks, backups and external consumers may use these files. Never delete solely from this result.'}


DS = {'datastore_name': {'type': 'string', 'minLength': 1}}
FOLDER = {'folder': {'type': 'string', 'default': ''}}
MAX = {'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 2000, 'default': 500}}
TOOLS = [
    ('browseDatastore', 'Browse one datastore folder, with bounded returned results.', {**DS, **FOLDER, **MAX}, ['datastore_name'], browse_datastore),
    ('listISOs', 'Search recursively for ISO images, with bounded returned results.', {**DS, **FOLDER, **MAX}, ['datastore_name'], list_isos),
    ('findOrphanedDisks', 'Find VMDK candidates absent from accessible registered VM layouts; never proof that deletion is safe.', {**DS, **FOLDER, **MAX}, ['datastore_name'], find_orphaned_disks),
]
