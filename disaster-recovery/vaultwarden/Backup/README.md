# Vaultwarden Backup & Restore Scripts

Back up the Vaultwarden database and data directory to S3 as an encrypted archive. The newest 7 are kept by default (`MAX_BACKUPS_TO_KEEP`).

- **Back up:** copy `env.example` to `.env`, fill it in, then run `./backup.sh [ENV_FILE]`. Nothing in this repository schedules it.
- **Restore:** run `python restore.py <file>.tar.gz.enc` for Docker Compose, or add `--mode remote` for a server over SSH. If the file is not found locally, it is downloaded from S3. `restore.sh` is empty.
- **Kubernetes is not supported.** The live deployment keeps its data on JuiceFS and its database in CloudNative-PG, and `restore.py` handles neither.

> ⚠️ Keep `BACKUP_PASSWORD` somewhere other than Vaultwarden. Without it the backups can't be decrypted.
