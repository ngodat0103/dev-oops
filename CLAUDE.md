# Home lab

Infrastructure for one Proxmox host running a Kubernetes cluster and two VMs. The owner is a DevOps engineer: skip explanations of standard tools.

## Rules

### Comments

Write a comment only for a trap or a reference, always with a source:

```yaml
# Trap: what goes wrong and when.
# Source: <URL or path in this repo>

# Reference: <URL or path in this repo>
```

- Never describe what the code does, add section banners, or leave commented-out code.
- Open the source and check that it supports the trap before citing it. No source means no comment.
- Vendored values and `group_vars` follow the same rule: keep only the settings, not the upstream comments.
- Check with `python3 scripts/comment_lint.py [files]`. After changing the lint, run `python3 scripts/test_comment_lint.py`.

### Docs

Do not edit README, troubleshooting or other `*.md` docs unless asked. If a change makes a doc wrong, say so and suggest `/sync-docs`. Update this file only when asked.

### What to leave to the user

- `terraform apply` and `destroy`. Run `plan` only.
- Ansible without `--check --diff`. Tasks with `check_mode: false` run for real even then.
- Syncing ArgoCD apps, `argocd.sh --apply`, and any other change to a live system.
- Any Kubernetes cluster other than the home lab, and switching the context. `kube_guard.py` blocks both.
- Editing `.claude/settings.json` or `.claude/hooks/secret_guard.py`; the hook blocks it.

If a hook blocks a command, give the user the exact command to run. Hooks mask secrets in tool output, so never write a masked value back to a file.

## Layout

| Path | Owns |
|------|------|
| `tf/` | VMs, Cloudflare DNS, WAF and R2, UptimeRobot. One Terraform Cloud workspace per directory |
| `ansible/core`, `ansible/proxmox`, `ansible/teleport-agent` | Hosts and Docker apps. Each has its own `ansible.cfg` and inventory; run playbooks from there |
| `ansible/kubernetes` | The cluster, through the Kubespray submodule. Settings are in `group_vars/`, next to `production.ini` |
| `kubernetes/argocd/app-of-app` | One ArgoCD `Application` per app; `values.yaml` turns them on and off |
| `kubernetes/argocd/argocd-app` | Charts, values and manifests per app |
| `kubernetes/argocd/argocd-crd` | ArgoCD itself, installed with `argocd.sh` |

Background: [README.md](README.md). Per-area guides: [ansible](ansible/readme.md), [kubernetes](kubernetes/readme.md), [tf](tf/readme.md).

## Commands

```bash
git config core.hooksPath .githooks                                  # once per clone
cd tf/<project> && terraform plan
cd ansible/core && ansible-playbook <playbook> --check --diff
cd ansible/kubernetes/kubespray && ansible-playbook -i ../production.ini upgrade-cluster.yml --check --diff
cd kubernetes/argocd/argocd-crd && ./argocd.sh --diff
```

## Conventions

- Commits: `type(scope): summary`, for example `fix(teleport): route tsh auth connections through Traefik`.
- Secrets are committed only as `*.enc.yaml` (SOPS + Age) or Ansible Vault values. Change an existing file with `sops edit <file>`. For a new one, pass `--config kubernetes/argocd/argocd-crd/.sops.yaml`, because SOPS does not find it from `argocd-app/`.
- Chart upgrades change `version` and `appVersion` in `Chart.yaml`, or `targetRevision` in the `app-of-app` template.
- New ingress: choose middlewares from the [ingress policy](README.md#ingress-policy-traefik), IP allowlist first, then add the DNS record in `tf/cloudflare/dns/main.tf`.

## Traps

- **A push deploys CrowdSec.** It is the only enabled app that auto-syncs. A config change restarts AppSec, and Traefik blocks all traffic behind the `crowdsec` middleware while AppSec is unreachable. Everything else waits for a manual sync.
- **Deleting an ArgoCD `Application` deletes its PVCs** if it has the `resources-finalizer.argocd.argoproj.io` finalizer. Remove the finalizer first. See [INCIDENT-0](ansible/kubernetes/INCIDENT-0.md).
- **One deployer per component.** Kubespray addon flags stay `false` for anything ArgoCD or Helm manages. Upgrade with `upgrade-cluster.yml`, never `cluster.yml`.
- **The cluster guard hardcodes the API server addresses.** If the VIP or a control plane IP changes, update `ALLOWED_SERVERS` in `.claude/hooks/kube_guard.py`, then run `python3 scripts/test_kube_guard.py`.
- **PostgreSQL PVCs use reclaim policy `Delete`,** and backups are kept for one day.
- **`files/*` in charts become ConfigMaps.** Even a comment change there shows up as a diff in ArgoCD.
- **`home-lab` and `dev-oops` are the same GitHub repository.** Both names appear in `repoURL`.
- **The Kubespray submodule has a local, uncommitted change** to the drain settings. Do not reset, clean or update the submodule without asking.
