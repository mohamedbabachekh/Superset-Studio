SHARPSIGHT SUPERSET — REBUILDING .119 FROM A KIT

The kit is one file, sharpsight-119-kit-<date>.tar.gz, made every night at 03:00 UTC (04:00 in Morocco) on .119 by backup-full.sh and
copied to .70 (D:\BACKUPS\Superset, the last 14). It holds everything the platform needs: the Docker images, every
database (dashboards, charts, datasets, connections, users, roles, tags, the Santé journal), the chart cache, the
compose files and code, the cron jobs, the certificate, and — encrypted — the passwords and keys.

YOU NEED
  · a Linux server with Docker and docker compose 2.24 or later, ~40 GB free, access to Oracle and the CEM;
  · root once, for the systemd slice the containers run in (host/sharpsight.slice; RESTORE.sh prints the command);
  · the kit (from .70) and its .sha256 file;
  · THE PASSPHRASE of the secrets (BACKUP_KIT_PASSPHRASE): it is kept outside .119 by the owner. Without it the
    passwords (.env, cem.env, database roles, keys) cannot be read, and they would have to be set again by hand.

REBUILD
  sha256sum -c sharpsight-119-kit-<date>.tar.gz.sha256
  tar -xzf sharpsight-119-kit-<date>.tar.gz
  cd sharpsight-119-kit-<date>
  ./RESTORE.sh
It checks the kit, asks the passphrase, loads the images, puts the kit's folder back in your home folder, fills the
volumes, restores the roles and the databases, starts the platform, installs the cron jobs and host files, then
compares the result with what the kit recorded and prints « result: N ok, 0 FAILED ». Any FAILED line says what.

PROVE A KIT WITHOUT A NEW SERVER
  ./RESTORE.sh --drill        on any server with Docker, even beside the running platform: an isolated copy
                              (project ss-restore-drill, internal network, nothing published, no refresher, no cron),
                              checked the same way, then removed. --keep leaves it to look at.

AFTER A REBUILD ON ANOTHER ADDRESS
  · certificate: docker volume rm <project>_devkit-certs is NOT needed — run
      docker compose run --rm devkit-cert   (makes one for the new address), then docker compose restart devkit-proxy
  · the SharpSight platform (.59): point it at the new address;
  · Oracle / CEM: make sure they accept the new address;
  · the copy to .70: ~/.config/sharpsight/backup-70.conf is restored; run backup-superset-db.sh --test once.
