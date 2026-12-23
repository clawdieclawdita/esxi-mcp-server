import os
import json
import logging
import ssl
import argparse
import asyncio
from dataclasses import dataclass
from typing import Optional, Dict, Any

# MCP protocol related imports
from mcp.server.lowlevel import Server  # MCP server base class
import guardian
from mcp import types  # MCP type definitions

# pyVmomi VMware API imports
from pyVim import connect
from pyVmomi import vim, vmodl
import network_tools
import inventory_tools
import snapshot_tools
import vm_tools
import host_tools
import switch_tools
import adapter_tools
import security_tools
import monitor_tools
import storage_tools
import datastore_tools
import upload_tools
import lab_tools
import provision_tools

# Configuration data class for storing configuration options
@dataclass
class Config:
    vcenter_host: str
    vcenter_user: str
    vcenter_password: str
    datacenter: Optional[str] = None   # Datacenter name (optional)
    cluster: Optional[str] = None      # Cluster name (optional)
    datastore: Optional[str] = None    # Datastore name (optional)
    network: Optional[str] = None      # Virtual network name (optional)
    insecure: bool = False             # Whether to skip SSL certificate verification (default: False)
    log_file: Optional[str] = None     # Log file path (if not specified, output to console)
    log_level: str = "INFO"            # Log level

# VMware management class, encapsulating pyVmomi operations for vSphere
class VMwareManager:
    def __init__(self, config: Config):
        self.config = config
        self.si = None               # Service instance (ServiceInstance)
        self.content = None          # vSphere content root
        self.datacenter_obj = None
        self.resource_pool = None
        self.datastore_obj = None
        self.network_obj = None
        self._connect_vcenter()

    def _connect_vcenter(self):
        """Connect to vCenter/ESXi and retrieve main resource object references."""
        try:
            if self.config.insecure:
                # Connection method without SSL certificate verification
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False  # Disable hostname checking
                context.verify_mode = ssl.CERT_NONE
                self.si = connect.SmartConnect(
                    host=self.config.vcenter_host,
                    user=self.config.vcenter_user,
                    pwd=self.config.vcenter_password,
                    sslContext=context)
            else:
                # Standard SSL verification connection
                self.si = connect.SmartConnect(
                    host=self.config.vcenter_host,
                    user=self.config.vcenter_user,
                    pwd=self.config.vcenter_password)
        except Exception as e:
            logging.error(f"Failed to connect to vCenter/ESXi: {e}")
            raise
        # Retrieve content root object
        self.content = self.si.RetrieveContent()
        logging.info("Successfully connected to VMware vCenter/ESXi API")

        # Retrieve target datacenter object
        if self.config.datacenter:
            # Find specified datacenter by name
            self.datacenter_obj = next((dc for dc in self.content.rootFolder.childEntity
                                        if isinstance(dc, vim.Datacenter) and dc.name == self.config.datacenter), None)
            if not self.datacenter_obj:
                logging.error(f"Datacenter named {self.config.datacenter} not found")
                raise Exception(f"Datacenter {self.config.datacenter} not found")
        else:
            # Default to the first available datacenter
            self.datacenter_obj = next((dc for dc in self.content.rootFolder.childEntity
                                        if isinstance(dc, vim.Datacenter)), None)
        if not self.datacenter_obj:
            raise Exception("No datacenter object found")

        # Retrieve resource pool (if a cluster is configured, use the cluster's resource pool; otherwise, use the host resource pool)
        compute_resource = None
        if self.config.cluster:
            # Find specified cluster
            for folder in self.datacenter_obj.hostFolder.childEntity:
                if isinstance(folder, vim.ClusterComputeResource) and folder.name == self.config.cluster:
                    compute_resource = folder
                    break
            if not compute_resource:
                logging.error(f"Cluster named {self.config.cluster} not found")
                raise Exception(f"Cluster {self.config.cluster} not found")
        else:
            # Default to the first ComputeResource (cluster or standalone host)
            compute_resource = next((cr for cr in self.datacenter_obj.hostFolder.childEntity
                                      if isinstance(cr, vim.ComputeResource)), None)
        if not compute_resource:
            raise Exception("No compute resource (cluster or host) found")
        self.resource_pool = compute_resource.resourcePool
        logging.info(f"Using resource pool: {self.resource_pool.name}")

        # Retrieve datastore object
        if self.config.datastore:
            # Find specified datastore in the datacenter
            self.datastore_obj = next((ds for ds in self.datacenter_obj.datastoreFolder.childEntity
                                       if isinstance(ds, vim.Datastore) and ds.name == self.config.datastore), None)
            if not self.datastore_obj:
                logging.error(f"Datastore named {self.config.datastore} not found")
                raise Exception(f"Datastore {self.config.datastore} not found")
        else:
            # Default to the datastore with the largest available capacity
            datastores = [ds for ds in self.datacenter_obj.datastoreFolder.childEntity if isinstance(ds, vim.Datastore)]
            if not datastores:
                raise Exception("No available datastore found in the datacenter")
            # Select the one with the maximum free space
            self.datastore_obj = max(datastores, key=lambda ds: ds.summary.freeSpace)
        logging.info(f"Using datastore: {self.datastore_obj.name}")

        # Retrieve network object (network or distributed virtual portgroup)
        if self.config.network:
            # Find specified network in the datacenter network list
            networks = self.datacenter_obj.networkFolder.childEntity
            self.network_obj = next((net for net in networks if net.name == self.config.network), None)
            if not self.network_obj:
                logging.error(f"Network {self.config.network} not found")
                raise Exception(f"Network {self.config.network} not found")
            logging.info(f"Using network: {self.network_obj.name}")
        else:
            self.network_obj = None  # If no network is specified, VM creation can choose to not connect to a network

    def list_vms(self) -> list:
        """List all virtual machine names."""
        vm_list = []
        # Create a view to iterate over all virtual machines
        container = self.content.viewManager.CreateContainerView(self.content.rootFolder, [vim.VirtualMachine], True)
        for vm in container.view:
            vm_list.append(vm.name)
        container.Destroy()
        return vm_list

    def find_vm(self, name: str) -> Optional[vim.VirtualMachine]:
        """Find virtual machine object by name."""
        container = self.content.viewManager.CreateContainerView(self.content.rootFolder, [vim.VirtualMachine], True)
        vm_obj = None
        for vm in container.view:
            if vm.name == name:
                vm_obj = vm
                break
        container.Destroy()
        return vm_obj

    def get_vm_performance(self, vm_name: str) -> Dict[str, Any]:
        """Retrieve performance data (CPU, memory, storage, and network) for the specified virtual machine."""
        vm = self.find_vm(vm_name)
        if not vm:
            raise Exception(f"VM {vm_name} not found")
        # CPU and memory usage (obtained from quickStats)
        stats = {}
        qs = vm.summary.quickStats
        stats["cpu_usage"] = qs.overallCpuUsage  # MHz
        stats["memory_usage"] = qs.guestMemoryUsage  # MB
        # Storage usage (committed storage, in GB)
        committed = vm.summary.storage.committed if vm.summary.storage else 0
        stats["storage_usage"] = round(committed / (1024**3), 2)  # Convert to GB
        # Network usage (obtained from host or VM NIC statistics, latest sample)
        # Here we simply obtain the latest performance counter for VM network I/O
        net_bytes_transmitted = 0
        net_bytes_received = 0
        try:
            pm = self.content.perfManager
            # Define performance counter IDs to query: network transmitted and received bytes
            counter_ids = []
            for c in pm.perfCounter:
                counter_full_name = f"{c.groupInfo.key}.{c.nameInfo.key}.{c.rollupType}"
                if counter_full_name in ("net.transmitted.average", "net.received.average"):
                    counter_ids.append(c.key)
            if counter_ids:
                query = vim.PerformanceManager.QuerySpec(maxSample=1, entity=vm, metricId=[vim.PerformanceManager.MetricId(counterId=cid, instance="*") for cid in counter_ids])
                stats_res = pm.QueryStats(querySpec=[query])
                for series in stats_res[0].value:
                    # Sum data from each network interface
                    if series.id.counterId == counter_ids[0]:
                        net_bytes_transmitted = sum(series.value)
                    elif series.id.counterId == counter_ids[1]:
                        net_bytes_received = sum(series.value)
            stats["network_transmit_KBps"] = net_bytes_transmitted
            stats["network_receive_KBps"] = net_bytes_received
        except Exception as e:
            # If obtaining performance counters fails, log the error but do not terminate
            logging.warning(f"Failed to retrieve network performance data: {e}")
            stats["network_transmit_KBps"] = None
            stats["network_receive_KBps"] = None
        return stats

    def clone_vm(self, template_name, new_name, host_name, datastore, resource_pool,
                 folder, power_on, confirm=False, dry_run=True):
        snapshot_tools.validate_flags(power_on=power_on, confirm=confirm, dry_run=dry_run)
        placement = dict(template_name=template_name, new_name=new_name, host_name=host_name,
                         datastore=datastore, resource_pool=resource_pool, folder=folder)
        for key, value in placement.items():
            network_tools._nonempty(value, key)
        if any(c in new_name for c in '/\\\x00'):
            raise ValueError('Invalid clone name')
        if self.content.about.apiType != 'VirtualCenter':
            raise ValueError('CloneVM_Task requires vCenter; standalone ESXi is unsupported')

        def inventory(root, kind):
            view = self.content.viewManager.CreateContainerView(root, [kind], True)
            try:
                return list(view.view)
            finally:
                view.Destroy()

        def unique(objects, name, field):
            matches = [obj for obj in objects if obj.name == name]
            if len(matches) != 1:
                raise ValueError(f'{field} not found or ambiguous in selected inventory')
            return matches[0]

        dc = self.datacenter_obj
        vms = inventory(dc, vim.VirtualMachine)
        source = unique(vms, template_name, 'template_name')
        if any(vm.name == new_name for vm in vms):
            raise ValueError('new_name already exists in datacenter')
        host = unique(inventory(dc, vim.HostSystem), host_name, 'host_name')
        if (host.runtime.connectionState != 'connected' or host.runtime.inMaintenanceMode
                or host.runtime.powerState != 'poweredOn'):
            raise ValueError('Target host is not connected, powered on and outside maintenance')
        ds = inventory_tools._datastore(self, datastore)
        if ds not in host.datastore or not ds.summary.accessible or ds.summary.maintenanceMode not in (None, 'normal'):
            raise ValueError('Datastore unavailable on selected host')
        storage = source.summary.storage
        if not storage or storage.committed is None or ds.summary.freeSpace < storage.committed:
            raise ValueError('Cannot verify sufficient datastore space for committed source bytes')
        pool = unique([p for p in inventory(dc, vim.ResourcePool) if p.owner == host.parent],
                      resource_pool, 'resource_pool')
        target = unique([dc.vmFolder, *inventory(dc.vmFolder, vim.Folder)], folder, 'folder')
        if power_on and any(net not in host.network for net in source.network):
            raise ValueError('Source VM network unavailable on target host')
        location = vim.vm.RelocateSpec(host=host, pool=pool, datastore=ds)
        spec = vim.vm.CloneSpec(powerOn=power_on, template=False, location=location)
        result = dict(placement, power_on=power_on, dry_run=dry_run,
                      source_committed_bytes=storage.committed,
                      warning='Clone inherits source network settings. Check guest identity before power-on.')
        if not dry_run:
            task = source.CloneVM_Task(folder=target, name=new_name, spec=spec)
            result.update(status='submitted', task_id=task._moId)
        return result

    def delete_vm(self, name: str) -> str:
        """Delete the specified virtual machine."""
        vm = self.find_vm(name)
        if not vm:
            raise Exception(f"Virtual machine {name} not found")
        try:
            task = vm.Destroy_Task()
            while task.info.state not in [vim.TaskInfo.State.success, vim.TaskInfo.State.error]:
                continue
            if task.info.state == vim.TaskInfo.State.error:
                raise task.info.error
        except Exception as e:
            logging.error(f"Failed to delete virtual machine: {e}")
            raise
        logging.info(f"Virtual machine deleted: {name}")
        return f"VM '{name}' deleted."

    def power_on_vm(self, name: str) -> str:
        """Power on the specified virtual machine."""
        vm = self.find_vm(name)
        if not vm:
            raise Exception(f"Virtual machine {name} not found")
        if vm.runtime.powerState == vim.VirtualMachine.PowerState.poweredOn:
            return f"VM '{name}' is already powered on."
        task = vm.PowerOnVM_Task()
        while task.info.state not in [vim.TaskInfo.State.success, vim.TaskInfo.State.error]:
            continue
        if task.info.state == vim.TaskInfo.State.error:
            raise task.info.error
        logging.info(f"Virtual machine powered on: {name}")
        return f"VM '{name}' powered on."

    def power_off_vm(self, name: str) -> str:
        """Power off the specified virtual machine."""
        vm = self.find_vm(name)
        if not vm:
            raise Exception(f"Virtual machine {name} not found")
        if vm.runtime.powerState == vim.VirtualMachine.PowerState.poweredOff:
            return f"VM '{name}' is already powered off."
        task = vm.PowerOffVM_Task()
        while task.info.state not in [vim.TaskInfo.State.success, vim.TaskInfo.State.error]:
            continue
        if task.info.state == vim.TaskInfo.State.error:
            raise task.info.error
        logging.info(f"Virtual machine powered off: {name}")
        return f"VM '{name}' powered off."

# ---------------- MCP Server Definition ----------------

# Initialize MCP Server object
mcp_server = Server(name="VMware-MCP-Server", version="0.0.1")
def tool_authenticate() -> str:
    """Compatibility probe only. Credentials belong to the transport."""
    _check_auth()
    return 'Authentication successful.'


# Tool 3: Clone virtual machine
def tool_clone_vm(**arguments):
    _check_auth()
    return manager.clone_vm(**arguments)

# Tool 4: Delete virtual machine
def tool_delete_vm(name: str) -> str:
    """Delete the specified virtual machine."""
    _check_auth()
    return manager.delete_vm(name)

# Tool 5: Power on virtual machine
def tool_power_on(name: str) -> str:
    """Power on the specified virtual machine."""
    _check_auth()
    return manager.power_on_vm(name)

# Tool 6: Power off virtual machine
def tool_power_off(name: str) -> str:
    """Power off the specified virtual machine."""
    _check_auth()
    return manager.power_off_vm(name)

# Tool 7: List all virtual machines
def tool_list_networks() -> list:
    """List datacenter networks without mutating host or VM configuration."""
    _check_auth()
    return [{'name': network.name, 'id': network._moId}
            for network in manager.datacenter_obj.network]


def tool_list_vms() -> list:
    """Return a list of all virtual machine names."""
    _check_auth()
    return manager.list_vms()

# Resource 1: Retrieve virtual machine performance data
def resource_vm_performance(vm_name: str) -> dict:
    """Retrieve CPU, memory, storage, and network usage for the specified virtual machine."""
    _check_auth()
    return manager.get_vm_performance(vm_name)

# Internal helper: Check API access permissions
def _check_auth():
    if guardian.current.get() is None:
        raise PermissionError('Unauthorized')


# ==========================================================
# MCP TOOL REGISTRATION - OFFICIAL LOW LEVEL SDK
# ==========================================================

def _schema(properties=None, required=None):
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


def _snapshot_vm(vm_name):
    _check_auth()
    return network_tools._vm(manager, vm_name)


_snapshot_nodes = snapshot_tools._nodes


def tool_list_snapshots(vm_name):
    info = _snapshot_vm(vm_name).snapshot
    return [dict(snapshot_id=n.snapshot._moId, parent_id=parent, name=n.name,
                 created=n.createTime.isoformat(), current=n.snapshot == info.currentSnapshot)
            for n, parent in _snapshot_nodes(info)]


def _snapshot_result(task):
    import time
    deadline = time.monotonic() + 15
    while True:
        info = task.info
        if info.state == vim.TaskInfo.State.success:
            return {'status': 'success', 'task_id': task._moId}
        if info.state == vim.TaskInfo.State.error:
            raise RuntimeError(f'Snapshot task {task._moId} failed: {info.error.localizedMessage}')
        if time.monotonic() >= deadline:
            return {'status': 'pending', 'task_id': task._moId,
                    'message': 'Check ESXi task status before retrying.'}
        time.sleep(0.5)


def tool_create_snapshot(vm_name, name, memory, quiesce, description='', confirm=False, dry_run=True):
    snapshot_tools.validate_flags(memory=memory, quiesce=quiesce, confirm=confirm, dry_run=dry_run)
    vm = _snapshot_vm(vm_name)
    snapshot_tools.validate_create(vm, name, description, memory, quiesce)
    options = dict(name=name, description=description, memory=memory, quiesce=quiesce)
    result = dict(vm=vm_name, dry_run=dry_run, **options)
    if not dry_run:
        result.update(_snapshot_result(vm.CreateSnapshot_Task(**options)))
    return result


def tool_delete_snapshot(vm_name, snapshot_id, remove_children, consolidate, confirm=False, dry_run=True):
    snapshot_tools.validate_flags(remove_children=remove_children, consolidate=consolidate,
                                  confirm=confirm, dry_run=dry_run)
    network_tools._nonempty(snapshot_id, 'snapshot_id')
    vm = _snapshot_vm(vm_name)
    snapshot_tools.require_api(manager, (5, 0))
    if not vm.capability.snapshotOperationsSupported:
        raise ValueError('Snapshot removal unsupported on selected VM')
    nodes = list(_snapshot_nodes(vm.snapshot))
    matches = [n.snapshot for n, _ in nodes if n.snapshot._moId == snapshot_id]
    if len(matches) != 1:
        raise ValueError('Snapshot ID not found or ambiguous on this VM')
    affected = {snapshot_id}
    if remove_children:
        for node, parent in nodes:
            if parent in affected:
                affected.add(node.snapshot._moId)
    result = dict(vm=vm_name, dry_run=dry_run, snapshot_id=snapshot_id,
                  remove_children=remove_children, consolidate=consolidate,
                  affected_snapshot_ids=sorted(affected))
    if not dry_run:
        task = matches[0].RemoveSnapshot_Task(removeChildren=remove_children, consolidate=consolidate)
        result.update(_snapshot_result(task))
    return result


_CLONE_NAMES = ('template_name', 'new_name', 'host_name', 'datastore', 'resource_pool', 'folder')
_VM_NAME = {'vm_name': {'type': 'string', 'minLength': 1}}
_TOOL_DEFINITIONS = [
    types.Tool(name='listNetworks', description='List networks visible in the configured datacenter.', inputSchema=_schema()),
    types.Tool(name='listSnapshots', description='List snapshot IDs and hierarchy for one VM.',
               inputSchema=_schema(_VM_NAME, ['vm_name'])),
    types.Tool(name='createSnapshot', description='Preview or confirm snapshot creation. memory and quiesce are mutually exclusive.',
               inputSchema=_schema({**_VM_NAME, 'name': {'type': 'string', 'minLength': 1},
                                    'description': {'type': 'string'}, **snapshot_tools.CAPTURE,
                                    **snapshot_tools.FLAGS}, ['vm_name', 'name', 'memory', 'quiesce'])),
    types.Tool(name='deleteSnapshot', description='Preview or confirm snapshot removal by ID, optionally including descendants.',
               inputSchema=_schema({**_VM_NAME, 'snapshot_id': {'type': 'string', 'minLength': 1},
                                    'remove_children': {'type': 'boolean'}, 'consolidate': {'type': 'boolean'},
                                    **snapshot_tools.FLAGS}, ['vm_name', 'snapshot_id', 'remove_children', 'consolidate'])),
    types.Tool(
        name="authenticate",
        description="Verify current transport authentication; never submit credentials",
        inputSchema=_schema(),
    ),
    types.Tool(
        name="listVMs",
        description="List all virtual machines on ESXi",
        inputSchema=_schema(),
    ),
    types.Tool(
        name="powerOn",
        description="Power on a virtual machine",
        inputSchema=_schema(
            {"name": {"type": "string"}},
            ["name"]
        ),
    ),
    types.Tool(
        name="powerOff",
        description="Force power off a virtual machine",
        inputSchema=_schema(
            {"name": {"type": "string"}},
            ["name"]
        ),
    ),
    types.Tool(
        name="cloneVM",
        description="Preview or confirm cloning in vCenter. Inherits source network settings.",
        inputSchema=_schema({**{key: {'type': 'string', 'minLength': 1} for key in _CLONE_NAMES},
                             'power_on': {'type': 'boolean'}, **snapshot_tools.FLAGS},
                            [*_CLONE_NAMES, 'power_on']),
    ),
    types.Tool(
        name="deleteVM",
        description="Permanently delete a virtual machine",
        inputSchema=_schema(
            {"name": {"type": "string"}},
            ["name"]
        ),
    ),
    types.Tool(
        name="vmStats",
        description="Retrieve virtual machine performance statistics",
        inputSchema=_schema(
            {"vm_name": {"type": "string"}},
            ["vm_name"]
        ),
    ),
]


_EXTRA_TOOLS = (network_tools.TOOLS + inventory_tools.TOOLS + snapshot_tools.TOOLS + vm_tools.TOOLS +
                host_tools.TOOLS + switch_tools.TOOLS + adapter_tools.TOOLS + security_tools.TOOLS + monitor_tools.TOOLS + storage_tools.TOOLS + datastore_tools.TOOLS + upload_tools.TOOLS + lab_tools.TOOLS + provision_tools.TOOLS)
for _name, _description, _properties, _required, _handler in _EXTRA_TOOLS:
    _TOOL_DEFINITIONS.append(types.Tool(name=_name, description=_description,
                                        inputSchema=_schema(_properties, _required)))
_EXTRA_HANDLERS = {name: handler for name, _, _, _, handler in _EXTRA_TOOLS}


async def mcp_list_tools():
    """Return all officially registered MCP tools."""
    return _TOOL_DEFINITIONS


_EXPLICIT_OPERATIONS = {
    'createSnapshot', 'deleteSnapshot', 'cloneVM', 'createBulkSnapshots', 'revertSnapshot',
    'createVSwitch', 'createPortGroup', 'createIsolatedNetwork', 'addNetworkAdapter',
    'deployLab', 'cloneLab', 'snapshotLab', 'addVirtualDisk', 'mountISO',
    'enterMaintenanceMode', 'exitMaintenanceMode', 'rebootHost',
}


async def mcp_call_tool(name: str, arguments: dict):
    """Dispatch MCP tool calls to VMwareManager."""

    _check_auth()
    if name not in guardian.current.get().tools:
        raise PermissionError('Unauthorized')
    arguments = arguments or {}

    if name in _EXPLICIT_OPERATIONS:
        _check_auth()
        schema = next(t.input_schema for t in _TOOL_DEFINITIONS if t.name == name)
        missing = set(schema['required']) - arguments.keys()
        if missing:
            raise ValueError('Missing required parameters: ' + ', '.join(sorted(missing)))
        if arguments.keys() - schema['properties'].keys():
            raise ValueError('Unexpected tool parameters')

    handlers = {
        "authenticate": tool_authenticate,
        "listVMs": tool_list_vms,
        "listNetworks": tool_list_networks,
        "listSnapshots": tool_list_snapshots,
        "createSnapshot": tool_create_snapshot,
        "deleteSnapshot": tool_delete_snapshot,
        "powerOn": tool_power_on,
        "powerOff": tool_power_off,
        "cloneVM": tool_clone_vm,
        "deleteVM": tool_delete_vm,
        "vmStats": resource_vm_performance,
    }

    if name in _EXTRA_HANDLERS:
        _check_auth()
        import asyncio
        import functools
        logging.info('Management tool requested: %s (dry_run=%s)', name, arguments.get('dry_run', True))
        try:
            result = await asyncio.to_thread(functools.partial(_EXTRA_HANDLERS[name], manager, **arguments))
        except Exception as exc:
            logging.warning('Management tool failed: %s (%s)', name, type(exc).__name__)
            raise
        logging.info('Management tool completed: %s', name)
        return [types.TextContent(type='text', text=json.dumps(result, ensure_ascii=False, default=str))]

    handler = handlers.get(name)

    if handler is None:
        raise ValueError(f"Unknown MCP tool: {name}")

    logging.info("Executing MCP tool: %s", name)

    try:
        if name in ('listSnapshots', 'createSnapshot', 'deleteSnapshot', 'cloneVM'):
            import asyncio
            result = await asyncio.to_thread(handler, **arguments)
        else:
            result = handler(**arguments)

        if isinstance(result, str):
            output = result
        else:
            output = json.dumps(
                result,
                ensure_ascii=False,
                default=str,
            )

        return [
            types.TextContent(
                type="text",
                text=output,
            )
        ]

    except Exception:
        logging.exception("MCP tool failed: %s", name)
        raise


logging.info(
    "Registered %d MCP tools",
    len(_TOOL_DEFINITIONS),
)

# ==========================================================

# ==========================================================
# MCP SDK V2 - REQUEST HANDLER REGISTRATION
# ==========================================================

async def _registered_list_tools(ctx, params):
    _check_auth()
    guardian.audit('list')
    allowed = guardian.current.get().tools
    return types.ListToolsResult(tools=[t for t in _TOOL_DEFINITIONS if t.name in allowed])


async def _registered_call_tool(ctx, params):
    name = params.name
    agent = guardian.current.get()
    if not agent or name not in agent.tools:
        guardian.audit('denied', name if name in CATALOG else None)
        return types.CallToolResult(is_error=True, content=[types.TextContent(type='text', text='Unauthorized')])
    guardian.audit('start', name)
    try:
        result = await mcp_call_tool(name, params.arguments or {})
    except Exception as exc:
        guardian.audit('error', name)
        message = 'Operation failed; verify parameters and permissions'
        if isinstance(exc, ValueError) and str(exc).startswith('Missing required parameters: '):
            message = str(exc)
        return types.CallToolResult(is_error=True, content=[types.TextContent(type='text', text=message)])
    guardian.audit('completed', name)
    return types.CallToolResult(content=result)


CATALOG = frozenset(t.name for t in _TOOL_DEFINITIONS)

mcp_server.add_request_handler(
    "tools/list",
    types.PaginatedRequestParams,
    _registered_list_tools
)

mcp_server.add_request_handler(
    "tools/call",
    types.CallToolRequestParams,
    _registered_call_tool
)

logging.info("MCP tools/list and tools/call handlers registered")

def main():
    global manager
    parser = argparse.ArgumentParser(description="MCP VMware ESXi Management Server")
    parser.add_argument("--config", "-c", help="Configuration file path (JSON or YAML)", default=None)
    parser.add_argument('--transport', required=True, choices=['stdio', 'http'])
    parser.add_argument('--policy', required=True)
    parser.add_argument('--host')
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    if args.transport == 'http' and (not args.host or not args.port):
        parser.error('HTTP requires --host and --port')
    with open(args.policy) as f:
        policy = guardian.Policy(json.load(f), CATALOG)
    agent = policy.key(os.getenv('GUARDIAN_KEY', ''))
    if args.transport == 'stdio' and not agent:
        parser.error('STDIO requires GUARDIAN_KEY matching policy')

    # Attempt to load configuration from a file or environment variables
    config_data = {}
    config_path = args.config or os.environ.get("MCP_CONFIG_FILE")
    if config_path:
        # Parse JSON or YAML based on the file extension
        if config_path.endswith((".yml", ".yaml")):
            import yaml
            with open(config_path, 'r') as f:
                config_data = yaml.safe_load(f)
        elif config_path.endswith(".json"):
            with open(config_path, 'r') as f:
                config_data = json.load(f)
        else:
            raise ValueError("Unsupported configuration file format. Please use JSON or YAML")
    # Override configuration from environment variables (higher priority than file)
    env_map = {
        "VCENTER_HOST": "vcenter_host",
        "VCENTER_USER": "vcenter_user",
        "VCENTER_PASSWORD": "vcenter_password",
        "VCENTER_DATACENTER": "datacenter",
        "VCENTER_CLUSTER": "cluster",
        "VCENTER_DATASTORE": "datastore",
        "VCENTER_NETWORK": "network",
        "VCENTER_INSECURE": "insecure"
    }
    for env_key, cfg_key in env_map.items():
        if env_key in os.environ:
            val = os.environ[env_key]
            # Boolean type conversion
            if cfg_key == "insecure":
                config_data[cfg_key] = val.lower() in ("1", "true", "yes")
            else:
                config_data[cfg_key] = val

    # Construct Config object from config_data
    required_keys = ["vcenter_host", "vcenter_user", "vcenter_password"]
    for k in required_keys:
        if k not in config_data or not config_data[k]:
            raise Exception(f"Missing required configuration item: {k}")
    config = Config(**config_data)
    if type(config.insecure) is not bool:
        raise ValueError("insecure must be a boolean")

    # Only structured events go to stderr, never SDK payloads or tracebacks.
    logging.disable(logging.CRITICAL)
    manager = VMwareManager(config)
    if args.transport == 'stdio':
        asyncio.run(guardian.stdio(mcp_server, agent))
    else:
        import uvicorn
        uvicorn.run(guardian.Gateway(mcp_server, policy), host=args.host, port=args.port,
                    access_log=False, ws='none', lifespan='on')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        guardian.audit('startup_failed')
        raise SystemExit(1) from None
