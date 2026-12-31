# Cloudflare DNS and WAF

DNS records and WAF rules for `datrollout.dev`.

- **Public records** are CNAMEs to the DDNS hostname. **Internal records** are A records to LAN IPs.
- **WAF rules** only apply to records with `proxied = true`. They allow UptimeRobot and GitHub webhooks, block traffic from outside Vietnam, and block Vaultwarden `/admin` and Grafana `/metrics`.
- `uptimerobot-ips.txt` holds the UptimeRobot addresses used by the health check rule. It is git-ignored, so create it before running `terraform plan` on a fresh clone.

Changing a record's type (such as A to CNAME) deletes and recreates it, so expect a short DNS gap. Review `terraform plan` before `terraform apply`.
