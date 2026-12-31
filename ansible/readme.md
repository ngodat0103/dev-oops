# Ansible

Configures everything that is not a Kubernetes workload. For the overall picture see the [main README](../README.md).

| Path | Manages |
|------|---------|
| `core/ubuntu-server/basic/` | Packages, users, disks, swap, NFS, Samba |
| `core/ubuntu-server/apps/` | Docker network, Traefik, GitLab, Agent DVR |
| `core/ubuntu-server/observation-and-monitoring/` | Prometheus, Grafana, Loki, InfluxDB, Alloy, cAdvisor, node-exporter |
| `core/ubuntu-server/system-cron/` | Restic backups to Google Drive |
| `core/ubuntu-server/iptables.yaml` | Firewall rules |
| `core/vpn-server/` | OpenVPN with OTP, swap |
| `teleport-agent/` | Teleport agents on the servers: install, join, upgrade |
| `collections/` | Roles shared with other playbooks and projects |
| `proxmox/` | Hypervisor: GRUB, power, saving firewall rules, APT repositories, node-exporter, disk metrics |
| `kubernetes/` | The cluster, through Kubespray. See [its readme](kubernetes/readme.md) |

## Usage

`core/`, `proxmox/` and `teleport-agent/` each have their own `ansible.cfg` and `inventory.ini`. There is no all-in-one playbook, so run the one you need:

```bash
cd ansible/core
ansible-playbook -i inventory.ini ubuntu-server/apps/traefik.yaml --check --diff
ansible-playbook -i inventory.ini ubuntu-server/apps/traefik.yaml
```

Some values are encrypted with Ansible Vault. Add `--ask-vault-pass` if no vault password is configured on your machine.

Some playbooks use roles that are not in this repository. Install them first:

```bash
ansible-galaxy role install geerlingguy.swap
ansible-galaxy collection install prometheus.prometheus grafana.grafana
```

`core/vpn-server/main.yaml` also needs the OpenVPN role, which `--recurse-submodules` does not fetch. From the repository root:

```bash
git clone https://github.com/ngodat0103/ansible-role-openvpn.git ansible/core/vpn-server/openvpn-role
```

## Shared roles

`collections/` holds the `ngodat0103.homelab` collection. Playbooks in `core/`, `proxmox/` and `teleport-agent/` can use its roles by full name, for example `ngodat0103.homelab.teleport_agent`. To use them in another project, see [its README](collections/ansible_collections/ngodat0103/homelab/README.md).

## Teleport agents

The playbook brings each agent to the version the Teleport cluster runs, one server at a time. Upgrade the Helm chart first, one major version at a time, then run:

```bash
cd ansible/teleport-agent
ansible-playbook main.yaml -K --check --diff
ansible-playbook main.yaml -K
```

It connects over the LAN, because the restart closes every SSH session that goes through Teleport. Details: [the role's README](collections/ansible_collections/ngodat0103/homelab/roles/teleport_agent/README.md).

### Join a new server

Add it to `teleport-agent/inventory.ini`, set `teleport_agent_labels` in `teleport-agent/host_vars/<server>.yaml` if you want labels, then run it with a token that expires after 30 minutes:

```bash
export TELEPORT_JOIN_TOKEN=$(kubectl -n teleport exec deploy/teleport-auth -c teleport -- \
  tctl tokens add --type=node --ttl=30m --format=json | jq -r .token)
ansible-playbook main.yaml -K --limit <server>
unset TELEPORT_JOIN_TOKEN
```

### Go back to an older version

```bash
ansible-playbook main.yaml -K --limit ubuntu-server -e teleport_agent_version=18.11.8 -e teleport_agent_allow_downgrade=true
```
