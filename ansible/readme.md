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
| `proxmox/` | Hypervisor: GRUB, power, firewall, APT repositories, node-exporter, disk metrics |
| `kubernetes/` | The cluster, through Kubespray. See [its readme](kubernetes/readme.md) |

## Usage

`core/` and `proxmox/` each have their own `ansible.cfg` and `inventory.ini`. There is no all-in-one playbook, so run the one you need:

```bash
cd ansible/core
ansible-playbook -i inventory.ini ubuntu-server/apps/traefik.yaml --check --diff
ansible-playbook -i inventory.ini ubuntu-server/apps/traefik.yaml
```

Some values are encrypted with Ansible Vault. Add `--ask-vault-pass` if no vault password is configured on your machine.
