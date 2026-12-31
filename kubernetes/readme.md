# Kubernetes Workloads

Everything running in the production cluster, managed by ArgoCD. For the overall picture see the [main README](../README.md). For building the cluster itself see [`ansible/kubernetes`](../ansible/kubernetes/readme.md).

## Layout

| Path | Contents |
|------|----------|
| `argocd/argocd-crd/` | ArgoCD's own Helm values, install script and SOPS rules |
| `argocd/app-of-app/` | One `Application` template per app, switched on and off in `values.yaml` |
| `argocd/argocd-app/platform/` | Cluster services: Traefik, CrowdSec, cert-manager, monitoring, storage |
| `argocd/argocd-app/stateful/` | Apps with data: PostgreSQL, Nextcloud, Jellyfin, qBittorrent |
| `argocd/argocd-app/stateless/` | Vaultwarden, Teleport |
| `argocd/custom-manifest/` | Ad-hoc manifests, such as the CoreDNS override |

Some apps use an upstream chart directly, with their values inside the `app-of-app` template (for example SonarQube, pgAdmin4 and Velero).

## Install or upgrade ArgoCD

```bash
cd argocd/argocd-crd
./argocd.sh --diff    # preview
./argocd.sh --apply
```

## Change an app

1. Edit its files and push to `master`.
2. Review the diff in ArgoCD (`argocd.datrollout.dev`, LAN only), then sync.

Syncing is manual, except for `crowdsec`, which syncs itself on every push. To enable or disable an app, change its toggle in `argocd/app-of-app/values.yaml`.

If an app uses something another app provides, sync the provider first. For example, sync `traefik` before an ingress that uses a new middleware.

> ⚠️ Before deleting an `Application`, remove its `resources-finalizer.argocd.argoproj.io` finalizer. Otherwise ArgoCD also deletes everything the app manages, including PVCs. See [INCIDENT-0](../ansible/kubernetes/INCIDENT-0.md).

## Secrets

Encrypted `*.enc.yaml` files are committed and decrypted by ArgoCD at sync time. Edit them with `sops edit <file>`. Plaintext `secrets.yaml` files are ignored by Git and should stay that way.

These Secrets are not in Git, so create them by hand on a new cluster:

| Namespace | Secrets |
|-----------|---------|
| `argocd` | `sops-age-key` (key `keys.txt`), before installing ArgoCD |
| `traefik` | `traefik-secret` |
| `crowdsec` | `crowdsec`, `crowdsec-ui` |
| `prod-postgresql` | `cloudflare-r2`, `postgres-admin` |
| `kube-prometheus-stack` | `alertmanager-smtp-credentials` |
| `pgadmin4` | `pgadmin4-secret` |
| `sonarqube` | `sonarqube` |
| `velero` | `velero-secret` |

The database passwords of Grafana and Teleport each live in two places that must match: the app's own encrypted file (for Teleport, inside `pg-pass`), and `cnpgRoles` in `stateful/postgresql/secrets.enc.yaml`.

## Exposing an app

Pick the middlewares from the [ingress policy](../README.md#ingress-policy-traefik), then add the DNS record in `tf/cloudflare/dns/main.tf`. Before making an app public, check for pages that need no login, such as `/metrics`.

## Teleport access

To give someone access, add them to a GitHub team listed in `stateless/teleport/teams/`. To map another team, add a file there and sync `teleport`. Files in `stateless/teleport/role/` are deployed only if their kind is `TeleportRoleV7`.

GitHub is the only way to sign in. If it fails, SSH to the servers directly over the LAN. To bring back password login, revert commit `b6bf76b`, push, and sync `teleport`.
