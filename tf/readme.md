# Terraform

For the overall picture see the [main README](../README.md).

| Directory | Manages |
|-----------|---------|
| `proxmox/` | All VMs: ubuntu-server, vpn-server, Kubernetes nodes |
| `cloudflare/dns/` | DNS records and WAF rules for `datrollout.dev` ([readme](cloudflare/dns/readme.md)) |
| `cloudflare/storage/` | R2 object storage |
| `uptimerobot/` | External monitors for Vaultwarden and Nextcloud |

Each directory is a separate project with its state in Terraform Cloud (see its `workspace.tf`) and its inputs in `vars.tf`:

```bash
terraform init
terraform plan
terraform apply
```

Modules come from [ngodat0103/terraform-module](https://github.com/ngodat0103/terraform-module). `cloudflare/terraform-module` is that repository as a submodule, for reading and editing.
