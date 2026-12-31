# ngodat0103.homelab

Shared Ansible roles from the [home-lab](https://github.com/ngodat0103/home-lab) repository.

| Role | Purpose |
|------|---------|
| [`teleport_agent`](roles/teleport_agent/README.md) | Install, join and upgrade Teleport SSH agents |

## Install

Add this to `requirements.yml`, with the release tag you want:

```yaml
collections:
  - name: https://github.com/ngodat0103/home-lab.git#/ansible/collections/ansible_collections/ngodat0103/homelab/
    type: git
    version: homelab-collection-1.0.0
```

```bash
ansible-galaxy collection install -r requirements.yml
```

## Release

Raise `version` in `galaxy.yml`, commit, then tag that commit `homelab-collection-<version>`.
