"""Read-only host security inventory, with explicit unknown states."""
from network_tools import _host, _network, _groups, _switch


def list_host_users(manager, host_name):
    host = _host(manager, host_name)
    directory = host.configManager.userDirectory
    if directory is None:
        raise ValueError('Host user directory unavailable')
    users = directory.RetrieveUserGroups(searchStr='', exactMatch=False, findUsers=True, findGroups=False)
    return [{'principal': u.principal, 'full_name': u.fullName, 'group': u.group} for u in users]


def list_permissions(manager, host_name):
    host = _host(manager, host_name)
    auth = manager.content.authorizationManager
    if auth is None:
        raise ValueError('Authorization manager unavailable')
    permissions = auth.RetrieveEntityPermissions(entity=host, inherited=True)
    return [{'principal': p.principal, 'group': p.group, 'role_id': p.roleId,
             'propagate': p.propagate, 'entity_id': p.entity._moId if p.entity else None}
            for p in permissions]


def list_firewall_rules(manager, host_name):
    host = _host(manager, host_name)
    system = host.configManager.firewallSystem
    if system is None or system.firewallInfo is None:
        raise ValueError('Firewall information unavailable')
    results = []
    for ruleset in (system.firewallInfo.ruleset or []):
        hosts = ruleset.allowedHosts
        results.append({'key': ruleset.key, 'label': ruleset.label, 'enabled': ruleset.enabled,
                        'required': ruleset.required, 'service': ruleset.service,
                        'all_ips': hosts.allIp if hosts else None,
                        'ip_addresses': list(hosts.ipAddress or []) if hosts else None,
                        'ip_networks': [{'network': n.network, 'prefix_length': n.prefixLength} for n in (hosts.ipNetwork or [])] if hosts else None,
                        'rules': [{'port': r.port, 'end_port': r.endPort,
                                   'direction': str(r.direction), 'protocol': str(r.protocol),
                                   'port_type': str(r.portType)} for r in (ruleset.rule or [])]})
    return results


def get_ssh_status(manager, host_name):
    host = _host(manager, host_name)
    system = host.configManager.serviceSystem
    if system is None or system.serviceInfo is None:
        raise ValueError('Host service information unavailable')
    matches = [service for service in (system.serviceInfo.service or []) if service.key == 'TSM-SSH']
    if len(matches) > 1:
        raise ValueError('SSH service is ambiguous')
    if not matches:
        return {'host': host_name, 'available': False, 'running': None, 'policy': None}
    service = matches[0]
    return {'host': host_name, 'available': True, 'running': service.running, 'policy': service.policy}


def get_lockdown_mode(manager, host_name):
    host = _host(manager, host_name)
    mode = host.config.lockdownMode if host.config else None
    return {'host': host_name, 'lockdown_mode': str(mode) if mode is not None else None}


def get_certificate_info(manager, host_name):
    host = _host(manager, host_name)
    system = host.configManager.certificateManager
    if system is None or system.certificateInfo is None:
        raise ValueError('Host certificate information unavailable')
    info = system.certificateInfo
    return {'host': host_name, 'subject': info.subject, 'issuer': info.issuer,
            'not_before': info.notBefore.isoformat() if info.notBefore else None,
            'not_after': info.notAfter.isoformat() if info.notAfter else None,
            'status': str(info.status) if info.status is not None else None,
            'kind': str(info.kind) if info.kind is not None else None}


def _security(policy):
    return policy.security if policy else None


def audit_network_security(manager, host_name):
    host = _host(manager, host_name)
    net = _network(host)
    groups = []
    for pg in _groups(net):
        switch = _switch(net, pg.spec.vswitchName)
        local = _security(pg.spec.policy)
        inherited = _security(switch.spec.policy) if switch else None
        values = {}
        for key in ('allowPromiscuous', 'macChanges', 'forgedTransmits'):
            setting = getattr(local, key, None) if local else None
            if setting is None and inherited:
                setting = getattr(inherited, key, None)
            values[key] = setting
        groups.append({'name': pg.spec.name, 'vswitch': pg.spec.vswitchName,
                       'vlan_id': pg.spec.vlanId, 'effective_security': values})
    return {'host': host_name, 'portgroups': groups,
            'warning': 'Unknown/inherited values are null, not necessarily secure. Distributed switches are not covered.'}


def audit_host_security(manager, host_name):
    # Individual checks fail rather than silently presenting a partial audit as complete.
    return {'host': host_name, 'ssh': get_ssh_status(manager, host_name),
            'lockdown': get_lockdown_mode(manager, host_name),
            'certificate': get_certificate_info(manager, host_name),
            'firewall_rules': list_firewall_rules(manager, host_name),
            'warning': 'Inventory only, not a complete hardening or compliance assessment.'}


HOST = {'host_name': {'type': 'string', 'minLength': 1}}
TOOLS = [
    ('listHostUsers', 'List users in the host user directory.', HOST, ['host_name'], list_host_users),
    ('listPermissions', 'List permissions on a host, including inherited permissions.', HOST, ['host_name'], list_permissions),
    ('listFirewallRules', 'List host firewall rulesets, rules and enabled status.', HOST, ['host_name'], list_firewall_rules),
    ('getSSHStatus', 'Get SSH service state and policy.', HOST, ['host_name'], get_ssh_status),
    ('getLockdownMode', 'Get host lockdown mode, or null when unavailable.', HOST, ['host_name'], get_lockdown_mode),
    ('getCertificateInfo', 'Get public host certificate metadata, not private keys.', HOST, ['host_name'], get_certificate_info),
    ('auditNetworkSecurity', 'Inventory effective standard port-group security policies; distributed networking is excluded.', HOST, ['host_name'], audit_network_security),
    ('auditHostSecurity', 'Summarize selected host security settings; not a compliance assessment.', HOST, ['host_name'], audit_host_security),
]
