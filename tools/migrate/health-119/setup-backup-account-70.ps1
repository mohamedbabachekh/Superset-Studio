# Run ONCE on 10.99.177.70, in PowerShell "as administrator" (RDP). Prepares the copy of Superset's nightly backup
# from superset-srv (.119), all in one go; running it again changes nothing that is already in place.
#   1. the folder D:\BACKUPS\Superset;
#   2. a local account « superset-backup », not an administrator, with a long random password nobody knows;
#   3. write (and delete, for the 14-night rotation) on that folder only;
#   4. .119's public key (made for this copy only) in a file sshd reads for this account only — OpenSSH for Windows
#      7.7 does not find a key in the profile of an account that never logged on;
#   5. a block in sshd_config for this account only: key only, no password, no shell, no tunnel, SFTP only. The file
#      is backed up, checked with `sshd -t` before the restart, and put back if the check fails.
# Undo: remove the « Match User superset-backup » block from sshd_config (or restore the backup), Restart-Service sshd,
#       Remove-LocalUser superset-backup, delete C:\ProgramData\ssh\superset_backup_authorized_keys.
$ErrorActionPreference = 'Stop'
$User   = 'superset-backup'
$Folder = 'D:\BACKUPS\Superset'
$PubKey = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJSpT4d00mEChS7ERkYNfEPbBS9sZWLXVx2Q+Ya1Bn3i superset-srv backup to .70'
$Cfg    = Join-Path $env:ProgramData 'ssh\sshd_config'
$Keys   = Join-Path $env:ProgramData 'ssh\superset_backup_authorized_keys'
$Sshd   = 'C:\Program Files\OpenSSH\sshd.exe'
if (-not (Test-Path $Sshd)) { $Sshd = (Get-CimInstance Win32_Service -Filter "Name='sshd'").PathName.Trim('"') }

# 1. the folder
New-Item -ItemType Directory -Force $Folder | Out-Null
Write-Host "1. Dossier : $Folder"

# 2. the account
if (-not (Get-LocalUser -Name $User -ErrorAction SilentlyContinue)) {
  $chars = [char[]]'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!#%+=?'
  $pw = -join (1..32 | ForEach-Object { $chars | Get-Random })
  New-LocalUser -Name $User -Password (ConvertTo-SecureString $pw -AsPlainText -Force) -PasswordNeverExpires `
    -UserMayNotChangePassword -Description 'Sauvegarde Superset depuis .119 (SFTP)' | Out-Null
  Write-Host "2. Compte $User créé (mot de passe aléatoire, non conservé)"
} else {
  Write-Host "2. Compte $User déjà présent"
}

# 3. rights on the folder only
icacls $Folder /grant "${User}:(OI)(CI)M" | Out-Null
Write-Host "3. Droit de modification sur $Folder"

# 4. the key: SYSTEM and Administrators full control, the account may read it, nobody else
Set-Content -Path $Keys -Value $PubKey -Encoding ascii
icacls $Keys /inheritance:r /grant 'SYSTEM:F' /grant '*S-1-5-32-544:F' /grant "${User}:R" | Out-Null
Write-Host "4. Clé de .119 dans $Keys"

# 5. sshd_config: a block for this account only, appended once, checked before the restart
$text = Get-Content $Cfg -Raw
if ($text -notmatch "Match User $User") {
  $backup = "$Cfg.before-superset-backup-$(Get-Date -Format yyyyMMdd-HHmm)"
  Copy-Item $Cfg $backup
  $block = @"

# superset-srv (.119) copies Superset's nightly backup to D:\BACKUPS\Superset: key in a file of its own, SFTP only
Match User $User
    AuthorizedKeysFile __PROGRAMDATA__/ssh/superset_backup_authorized_keys
    PasswordAuthentication no
    AllowTcpForwarding no
    PermitTTY no
    ForceCommand internal-sftp
"@
  Add-Content -Path $Cfg -Value $block -Encoding ascii
  $check = & $Sshd -t -f $Cfg 2>&1 | Out-String
  if ($LASTEXITCODE -ne 0) {
    Copy-Item $backup $Cfg -Force
    throw "sshd_config refusé par sshd -t ($($check.Trim())) : l’ancien fichier est remis, rien n’a été redémarré."
  }
  Write-Host "5. sshd_config complété et vérifié (copie : $backup)"
  Restart-Service sshd
  Start-Sleep -Seconds 2
  Write-Host "   sshd redémarré : $((Get-Service sshd).Status)"
} else {
  Write-Host "5. Le bloc pour $User est déjà dans sshd_config"
}

# what else sshd_config says that could refuse the account
$limits = Get-Content $Cfg | Where-Object { $_ -match '^\s*(AllowUsers|AllowGroups|DenyUsers|DenyGroups)\b' }
if ($limits) { Write-Host "Attention, sshd_config limite les comptes :"; $limits | ForEach-Object { "   $_" } }
Write-Host "`nTerminé. Dites-le à Claude : il teste la copie depuis .119."
