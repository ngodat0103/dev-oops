# Home Lab Infrastructure

> *"Move fast and break things"* -- Mark Zuckerberg
> *"I moved fast. Things are broken."* -- Me, at 3 AM

Private infrastructure repository managing a single-node Proxmox environment that somehow runs production services, a Kubernetes cluster held together by optimism, and more YAML than any human should write in one lifetime.

**Domain:** `datrollout.dev`

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Hardware and Hosts](#hardware-and-hosts)
- [Network and DNS](#network-and-dns)
- [Platform Tooling](#platform-tooling)
- [Deployed Services](#deployed-services)
- [Storage](#storage)
- [Security](#security)
- [Observability](#observability)
- [Backup and Disaster Recovery](#backup-and-disaster-recovery)
- [Incidents, Findings and Troubleshooting](#incidents-findings-and-troubleshooting)
- [Repository Structure](#repository-structure)
- [Getting Started](#getting-started)

---

## Architecture Overview

Kubernetes is the primary runtime. Docker on ubuntu-server hosts what has not been migrated (and GitLab, which may never be).

```
                         Internet
                            |
                      "please be gentle"
                            |
                            v
                  +-------------------+
                  |    Cloudflare     |
                  | DNS / WAF / Proxy |
                  |  "the bodyguard"  |
                  +---------+---------+
                            |
                            v
+---------------------------------------------------------------+
|          Proxmox VE (pve-master, 192.168.1.120)               |
|                One node to rule them all.                     |
|                                                               |
|  +---------------------------------------------------------+  |
|  | Kubernetes   masters .180-.182   workers .190-.192      |  |
|  | Managed by ArgoCD. "One day this will replace           |  |
|  | everything. That day has started."                      |  |
|  +---------------------------------------------------------+  |
|  +----------------------------+  +-------------------------+  |
|  | ubuntu-server  .121        |  | vpn-server  .123        |  |
|  | Docker, GitLab, NFS        |  | OpenVPN + OTP           |  |
|  | (the workhorse)            |  |                         |  |
|  +----------------------------+  +-------------------------+  |
+---------------------------------------------------------------+
```

Traffic flow for a Cloudflare-proxied service:

```
Client -> Cloudflare (proxy/WAF) -> Traefik (reverse proxy) -> CrowdSec (middleware) -> Service
                                                                     |
                                                              "papers, please"
```

Not every public service takes this path. See [Ingress policy](#ingress-policy-traefik).

---

## Hardware and Hosts

One server. Everything runs on one server. Yes, the "cluster" too. No, it's not HA. Yes, I know.

| Component      | Specification                          | Notes                              |
|----------------|----------------------------------------|------------------------------------|
| CPU            | 2x Intel Xeon E5-2680 v4 (56 threads)  | Slightly aged but still kicking    |
| Memory         | 62 GB DDR4                             | Enough for K8s. Barely.            |
| Boot/VM disk   | 1.8 TB NVMe                            | The fast one. VMs live here.       |
| Data (HDD)     | 465 GB + 931 GB SATA                   | Spinning rust from a previous era  |
| Electricity    | Yes                                    | I don't talk about this            |

All VMs are defined in [`tf/proxmox/main.tf`](tf/proxmox/main.tf):

| Host             | IP                | vCPU | RAM                       | Disk   | Role |
|------------------|-------------------|------|---------------------------|--------|------|
| pve-master       | 192.168.1.120     | --   | --                        | --     | Proxmox VE hypervisor (the boss) |
| ubuntu-server    | 192.168.1.121     | 4    | 8 GB (2 GB balloon floor) | 256 GB + both HDDs | Docker host, NFS server |
| vpn-server       | 192.168.1.123     | 2    | 1 GB (0.5 GB balloon floor) | 20 GB | OpenVPN with OTP |
| K8s masters (x3) | 192.168.1.180-182 | 2    | 6 GB                      | 50 GB  | Control plane, stacked etcd |
| K8s workers (x3) | 192.168.1.190-192 | 8    | 8 GB                      | 250 GB | Workloads |

Kubernetes **v1.35.6** is deployed with Kubespray (`ansible/kubernetes`). The API server VIP is `192.168.1.185`. PriorityClasses protect the important pods when RAM runs short, highest first: `database-critical` (PostgreSQL), `critical-personal-services` (Nextcloud), `observability-critical` (Prometheus).

---

## Network and DNS

| Network         | Range              | Purpose |
|-----------------|--------------------|---------|
| LAN             | 192.168.1.0/24     | All VMs |
| Docker internal | 192.168.30.0/24    | Docker bridge on ubuntu-server |
| MetalLB pool    | 192.168.1.230-250  | Kubernetes LoadBalancer IPs |

MetalLB addresses in use: Traefik `.230`, PostgreSQL `.231`, qBittorrent `.232`, Prometheus `.233`, Loki `.234`.

DNS is managed by Terraform in [`tf/cloudflare/dns/main.tf`](tf/cloudflare/dns/main.tf):

| Records | Type | Path |
|---------|------|------|
| `bitwarden`, `grafana` | CNAME → DDNS, **proxied** | Cloudflare → K8s Traefik |
| `nextcloud`, `jellyfin`, `teleport`, `projects`, `cs2207`, `vpn-server` | CNAME → DDNS, DNS-only | Straight to the home IP |
| `argocd`, `pgadmin4`, `crowdsec-ui`, `juicefs`, `qbittorrent` | A → `192.168.1.230` | LAN/VPN only, K8s Traefik |
| `gitlab` | A → `192.168.1.121` | LAN/VPN only, Docker Traefik |

Nextcloud, Jellyfin and Teleport stay DNS-only to avoid Cloudflare's media and bandwidth limits.

The `sonarqube` and `alert-manager` hostnames have ingresses but no DNS record.

---

## Platform Tooling

### Terraform

State lives in Terraform Cloud. Reusable modules come from [terraform-module](https://github.com/ngodat0103/terraform-module), because copy-pasting HCL blocks is for people who haven't been hurt enough yet. Details: [`tf/readme.md`](tf/readme.md).

### Ansible

Configures everything that is not a Kubernetes workload: ubuntu-server, vpn-server, the Proxmox host, the Teleport agents, and the cluster itself through Kubespray. Details: [`ansible/readme.md`](ansible/readme.md).

### ArgoCD

GitOps with an app-of-apps chart. The toggles in [`kubernetes/argocd/app-of-app/values.yaml`](kubernetes/argocd/app-of-app/values.yaml) are the source of truth for what is active. Details: [`kubernetes/readme.md`](kubernetes/readme.md).

- **Syncing is manual** for every enabled app except `crowdsec`. A push to `master` changes nothing until you sync the app.
- **`crowdsec` auto-syncs** with prune and self-heal on every push.
- **Secrets** are committed encrypted with SOPS + Age and decrypted by ArgoCD at sync time.

---

## Deployed Services

### Kubernetes (production)

| Group | Active |
|-------|--------|
| User services | Vaultwarden, Nextcloud, Jellyfin, qBittorrent, SonarQube |
| Networking | Traefik, MetalLB, cert-manager |
| Security and access | CrowdSec (LAPI + AppSec) with UI, Teleport |
| Data | CloudNative-PG, pgAdmin4 |
| Observability | kube-prometheus-stack, Loki, Alloy |
| Storage and backup | OpenEBS, JuiceFS, NFS CSI driver, Velero |
| Misc | custom-manifest (CoreDNS override and friends) |

Disabled, manifests kept: `mongo`, `kafkaOperator`, `harbor`, `redis`, `agentDvr`, `chaosMesh`, `eck`, `argus`.

Traefik, Vaultwarden and CrowdSec run 2 replicas. PostgreSQL runs 2 instances.

CloudNative-PG databases: `nextcloud`, `vaultwarden`, `gitlabhq_production`, `grafana`, `sonarqube`, `juicefs`, `argus`, `crowsec` (sic), `teleport_backend`, `teleport_audit_event`.

### Docker on ubuntu-server

| Service | Where | Notes |
|---------|-------|-------|
| GitLab | `gitlab.datrollout.dev` (LAN) | Migration pending / possibly aborted due to complexity |
| Agent DVR | `http://192.168.1.121:8090` | Rolled back from K8s, May 2026 |
| Traefik | -- | Reverse proxy for the Docker apps |
| Monitoring | -- | Prometheus, Loki, InfluxDB, cAdvisor; Grafana, Alloy and node-exporter run as systemd units |

### Migration status

Every Docker service means hand-writing playbooks, labels, scrape configs and backup jobs. It's the YAML equivalent of digging a ditch with a spoon. In Kubernetes, a service is a boolean in `values.yaml`.

Done: qBittorrent, Jellyfin, Nextcloud, Vaultwarden, Teleport, CrowdSec, PostgreSQL. Left: GitLab, Agent DVR, then retiring ubuntu-server as a Docker host. Someday: more than one physical node.

---

## Storage

```mermaid
flowchart LR
    R2["Cloudflare R2"]
    HDD["ubuntu-server /mnt\n465 GB + 931 GB HDD"]
    DISK["Worker node disks"]

    R2 --> juicefs["JuiceFS CSI"]
    HDD --> nfs["NFS"]
    DISK --> openebs["OpenEBS hostpath"]
    DISK --> hostpath["Static hostPath PV"]

    juicefs --> cfg["Config/state: Jellyfin, qBittorrent,\nVaultwarden, pgAdmin4, Traefik, CrowdSec UI"]
    nfs --> media["Media/files: Jellyfin,\nqBittorrent, Nextcloud"]
    openebs --> db["PostgreSQL, Prometheus, Loki"]
    hostpath --> nc["Nextcloud app data"]
```

| Tier | Survives | Reclaim policy |
|------|----------|----------------|
| JuiceFS on R2 | Node and disk loss | `Retain` |
| NFS from ubuntu-server | Pod and worker loss, not a dead HDD | `Retain` |
| Nextcloud hostPath | Pod restarts, not worker loss | `Retain` |
| OpenEBS hostpath | Pod restarts, not worker loss | **`Delete`** |
| `emptyDir` | Nothing | -- |

> ⚠️ PostgreSQL volumes use `Delete`. Deleting a PostgreSQL PVC deletes that copy of the data, so recovery means the other replica or the [R2 backup](#backup-and-disaster-recovery).

In testing, the JuiceFS mount option `upload-delay=3h` cut Jellyfin's R2 writes by ~97.5% ([report](findings/juicefs-r2-high-write-report.md)). It is not active: neither the StorageClass nor Jellyfin's volume has it.

---

## Security

Traffic goes through multiple layers before it reaches anything useful. I'd rather explain downtime than a breach.

### Edge (Cloudflare WAF)

These rules live in `tf/cloudflare/dns/main.tf` and apply **only to proxied records** (`bitwarden`, `grafana`):

- Only traffic from Vietnam is allowed (sorry, rest of the world)
- UptimeRobot health checks and GitHub webhooks (`/webhook`) skip the geo-block
- Vaultwarden `/admin` is blocked, because even I don't trust myself with that URL exposed
- Grafana `/metrics` is blocked, because Grafana serves it without a login

### Ingress policy (Traefik)

Set these with the `traefik.ingress.kubernetes.io/router.middlewares` annotation. The definitions are in [`traefik/templates/middlewares/`](kubernetes/argocd/argocd-app/platform/traefik/templates/middlewares/).

| Exposure | Middlewares | Used by |
|----------|-------------|---------|
| Proxied, Cloudflare only | `allow-cloudflare-ip-only`, `crowdsec` | Grafana |
| Proxied | `crowdsec` | Vaultwarden |
| DNS-only | `vn-geo-filter`, `crowdsec` | Nextcloud, Jellyfin |
| Internal | `allow-local-ip-only` | ArgoCD, pgAdmin4, CrowdSec UI, JuiceFS, qBittorrent, Alertmanager |
| No DNS record | `crowdsec` | SonarQube |
| TLS passthrough | none | Teleport |

- Reference them as `traefik-<name>@kubernetescrd`, IP allowlist first.
- `allow-cloudflare-ip-only` checks the connection IP, so forged `X-Forwarded-For` headers don't help. It also returns 403 to LAN clients that go straight to Traefik.
- CrowdSec AppSec does not block Nextcloud requests to `/remote.php/`, `/ocs/` or `/index.php/`.
- `allow-local-ip-only` lists individual LAN hosts. New machine getting a 401? Add its IP there.
- Traefik never sees inside Teleport's traffic, so neither CrowdSec nor the WAF protects it. Teleport's own sign-in does: GitHub SSO only, limited to the teams in `kubernetes/argocd/argocd-app/stateless/teleport/teams/`.
- The Cloudflare IP ranges are repeated in the Traefik values and in three middlewares. If [Cloudflare's list](https://www.cloudflare.com/ips-v4) changes, update all of them.

TLS certificates come from Let's Encrypt with the Cloudflare DNS-01 challenge, which needs a valid Cloudflare API token. Traefik issues them, except Teleport's, which comes from cert-manager. If renewals fail, check Traefik's logs for `Error renewing ACME certificate`; for Teleport, run `kubectl -n teleport describe certificate teleport-tls`.

### CrowdSec

Runs in the cluster with PostgreSQL as its backend, and checks each request live for path traversal, XSS probing and brute force. If it becomes unreachable, Traefik **blocks all traffic** behind the `crowdsec` middleware:

```yaml
crowdsecAppsecUnreachableBlock: true
crowdsecAppsecFailureBlock: true
# Translation: "I'd rather the site be down than compromised"
```

### Access and secrets

| Tool | Scope |
|------|-------|
| Teleport | Zero-trust access to SSH, with GitHub SSO |
| OpenVPN | Remote network access with OTP |
| SOPS + Age | Kubernetes secrets, committed encrypted. Rules: `kubernetes/argocd/argocd-crd/.sops.yaml` |
| Ansible Vault | Infrastructure credentials |

Claude Code hooks limit what the AI can do, and it has to hand blocked commands to a human:

- [`secret_guard.py`](.claude/hooks/secret_guard.py) masks secret values in tool output, and blocks `terraform apply` and `destroy`.
- [`ansible_guard.py`](.claude/hooks/ansible_guard.py) blocks Ansible runs without both `--check` and `--diff`, except read-only ones.
- [`kube_guard.py`](.claude/hooks/kube_guard.py) blocks Kubernetes tools from reaching any cluster but this one.

---

## Observability

`kube-prometheus-stack` scrapes nodes, kube-state-metrics, etcd, the scheduler, Traefik, CloudNative-PG, CrowdSec, JuiceFS, SonarQube, Loki and the Proxmox host. kube-proxy monitoring is turned off. Prometheus keeps 14 days or 45 GiB, whichever comes first.

Alloy runs as a DaemonSet and ships all pod logs, plus each node's system logs and journal, to Loki. Query them in Grafana's Explore panel.

Alertmanager emails `critical` alerts. Everything else goes to the `null` receiver, also known as "future me's problem". UptimeRobot watches Vaultwarden and Nextcloud from outside.

### Grafana

`https://grafana.datrollout.dev`, public through Cloudflare. Configuration is in [`kube-prometheus-stack/values.yaml`](kubernetes/argocd/argocd-app/platform/kube-prometheus-stack/values.yaml).

- **Login:** GitHub only. Only `ngodat0103` gets a role (organization Admin); everyone else is rejected.
- **GitHub is down?** Set `auth.disable_login_form: false`, push, and sync `kube-prometheus-stack`. The local admin password works again.
- **Data:** stored in the `grafana` database on CloudNative-PG, so the pod has no volume of its own.
- **Secrets:** the admin login, GitHub OAuth app and database password are in `secrets.enc.yaml` next to the values file. The database password must match `cnpgRoles.grafana.password` in `stateful/postgresql/secrets.enc.yaml`.
- **Dashboards:** add a ConfigMap with the label `grafana_dashboard: "1"` and the annotation `grafana_folder: home-lab`. The folder lets one permission cover every dashboard.

---

## Backup and Disaster Recovery

| What | How |
|------|-----|
| PostgreSQL base backup | Daily at 00:00 UTC to `s3://cnpg-postgresql/` on R2 |
| PostgreSQL WAL | Continuous, via the Barman Cloud plugin |
| **PostgreSQL retention** | **1 day** |
| Targets | RPO < 5 minutes, RTO < 30 minutes |
| Kubernetes resources and volumes | **Nothing yet.** Velero is installed and pointed at R2, but has no schedule and no backups |
| JuiceFS data | Mirrored to the `juicefs-staging` R2 bucket on Saturdays and Sundays. Deletions are copied too, and the metadata in PostgreSQL is not included |
| Vaultwarden | Manual scripts in [`disaster-recovery/vaultwarden/`](disaster-recovery/vaultwarden/). Nothing in this repo schedules them, and restore doesn't support the Kubernetes deployment |

> ⚠️ With 1-day retention, point-in-time recovery only reaches back about a day. Bad data noticed after that can't be rolled back from here.

Restore procedure: [`disaster-recovery/postgresql/readme.md`](disaster-recovery/postgresql/readme.md).

The automated restore test is **disabled** and parked in [`backlog/postgresql-backup-test.yml`](backlog/postgresql-backup-test.yml). It needs fixing before it can be enabled; see [section 10](disaster-recovery/postgresql/readme.md#10-automated-backup-verification-ci) of the restore procedure. Until then nothing verifies the backups automatically. Schrödinger's backup.

---

## Incidents, Findings and Troubleshooting

> *"It works on day 1."* — Every flag I never flipped again.

**INCIDENT-0: The Great Kubespray Civil War** (2026-06-21, 1h 18m of downtime). Kubespray's bootstrap flags for ArgoCD, Traefik and MetalLB were still on after all three had moved to Helm. The next `cluster.yml` run started a custody battle. While fixing it I deleted ArgoCD `Application` resources, whose finalizer dutifully deleted the PVCs too. `Retain` volumes saved the data. [Full postmortem](ansible/kubernetes/INCIDENT-0.md).

What to remember:
- One deployer per component. Turn off bootstrap flags in the same change that moves a component to GitOps.
- Before deleting an ArgoCD `Application`, strip its `resources-finalizer.argocd.argoproj.io` finalizer, or it deletes everything it manages.
- Upgrade the cluster with `upgrade-cluster.yml`, not `cluster.yml`, and run the postmortem's checklist first.

| Document | About |
|----------|-------|
| [JuiceFS + R2 high writes](findings/juicefs-r2-high-write-report.md) | Jellyfin's SQLite flushes caused excess R2 writes; `upload-delay=3h` fixed it in testing |
| [PostgreSQL latency benchmark](findings/postgresql-latency-benchmark-report.md) | The database is fine (~1.5 ms); pgAdmin4 was the slow part |
| [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) | Proxmox, Terraform, MongoDB and JuiceFS issues |
| [ubuntu-server](ansible/core/ubuntu-server/TROUBLESHOOTING.md), [Docker apps](ansible/core/ubuntu-server/apps/TROUBLESHOOTING.md), [Kubespray](ansible/kubernetes/TROUBLESHOOTING.MD), [Proxmox](ansible/proxmox/TROUBLESHOOTING.md) | Area-specific issues |

---

## Repository Structure

```
.
├── ansible/
│   ├── collections/          # Shared roles (ngodat0103.homelab)
│   ├── core/                 # ubuntu-server and vpn-server
│   ├── kubernetes/           # Kubespray submodule, inventory, INCIDENT-0
│   ├── proxmox/              # Hypervisor configuration
│   └── teleport-agent/       # Teleport agents on the servers
├── kubernetes/argocd/
│   ├── argocd-crd/           # ArgoCD installation, SOPS rules
│   ├── app-of-app/           # App toggles and Application templates
│   ├── argocd-app/           # Per-app charts and values (platform, stateful, stateless)
│   └── custom-manifest/      # Ad-hoc manifests
├── tf/
│   ├── proxmox/              # VMs
│   ├── cloudflare/           # dns (records + WAF), storage (R2), terraform-module (submodule)
│   └── uptimerobot/          # External monitors
├── disaster-recovery/        # PostgreSQL and Vaultwarden recovery
├── maintainPage/             # Cloudflare maintenance page and its on/off script
├── custom-image/             # CNPG PostgreSQL 16 image with wal2json
├── findings/                 # Investigation reports
├── backlog/                  # Parked work
├── scripts/                  # Comment lint, and tests for it and the Kubernetes hook
├── .githooks/                # Pre-commit hook that runs the comment lint
├── .claude/                  # Claude Code hooks, settings and the sync-docs skill
├── CLAUDE.md                 # Rules for Claude Code
└── proposed-automation/      # Ideas, such as an agent that keeps this readme honest
```

---

## Getting Started

You need Terraform >= 1.6, Ansible, kubectl, Helm, the `argocd` CLI, SOPS with the Age key, and Cloudflare API credentials.

```bash
git clone --recurse-submodules https://github.com/ngodat0103/home-lab.git
cd home-lab
git config core.hooksPath .githooks
```

| Step | Where |
|------|-------|
| 1. Provision VMs | `cd tf/proxmox && terraform init && terraform plan`, then `terraform apply` |
| 2. Configure the servers | [`ansible/readme.md`](ansible/readme.md) |
| 3. Deploy Kubernetes | [`ansible/kubernetes/readme.md`](ansible/kubernetes/readme.md) |
| 4. Install ArgoCD and the apps | [`kubernetes/readme.md`](kubernetes/readme.md) |
| 5. Point DNS at it | `tf/cloudflare/dns` |

To show the maintenance page: `maintainPage/maintenance.sh enable` (or `disable`). Set `CLOUDFLARE_API_TOKEN` first.

---

*Powered by caffeine, spite, and 56 Xeon threads that could heat a small apartment.*
