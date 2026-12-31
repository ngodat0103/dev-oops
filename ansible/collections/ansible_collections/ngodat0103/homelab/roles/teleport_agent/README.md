# teleport_agent

Installs, joins and upgrades Teleport SSH agents (Community Edition) on Debian and Ubuntu, from Teleport's APT repository.

```yaml
- name: Teleport agents
  hosts: teleport_agents
  become: true
  serial: 1
  any_errors_fatal: true
  roles:
    - role: ngodat0103.homelab.teleport_agent
      vars:
        teleport_agent_proxy: teleport.example.com:443
        teleport_agent_join_token: "{{ lookup('ansible.builtin.env', 'TELEPORT_JOIN_TOKEN') }}"
```

Keep `serial: 1` and `any_errors_fatal: true`, so a bad upgrade stops at the first server. Connect to the servers directly, not through Teleport: the restart closes every SSH session that goes through the agent.

## Variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `teleport_agent_proxy` | required | Public proxy address, `host:port` |
| `teleport_agent_version` | the cluster's version | Exact version to install |
| `teleport_agent_allow_downgrade` | `false` | Allow a version older than the installed one |
| `teleport_agent_join_token` | empty | Join token, only needed for a server that has not joined |
| `teleport_agent_nodename` | `inventory_hostname` | Name shown in Teleport |
| `teleport_agent_labels` | `{}` | SSH labels, set when the server joins |

## Behaviour

- **Versions:** refuses to go past the cluster's version, skip a major version, or downgrade without permission.
- **Joining:** writes `/etc/teleport.yaml` only if a token is given and the agent is not ready. A working agent's config is never changed, so later changes to the labels or name are not applied.
- **Restarts:** only when the binary or config changed.
- **Hold:** the `teleport` package is put on hold, so `apt upgrade` leaves it alone.
- **Check mode:** skips the install when the APT channel changes, because the new channel is not written yet.

Upgrading from 18 to 19 has been run on real servers. Joining a new server has not: only its generated config was tested.
