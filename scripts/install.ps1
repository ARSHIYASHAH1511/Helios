# Adds one dot-source line for helios.ps1 to the CurrentUserAllHosts profile. Idempotent; backs up first.
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'helios.ps1'
$line = ". '$target'  # HELIOS"
$profilePath = $PROFILE.CurrentUserAllHosts
if (Test-Path $profilePath) {
    if ((Get-Content $profilePath -Raw) -match [regex]::Escape($target)) { Write-Host "already installed in $profilePath"; return }
    $bak = "$profilePath.helios-backup-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Copy-Item $profilePath $bak
    Write-Host "backed up existing profile to $bak"
} else {
    New-Item -ItemType Directory -Force (Split-Path $profilePath) | Out-Null
}
Add-Content -Path $profilePath -Value $line -Encoding utf8
Write-Host "added helios to $profilePath (open a new terminal, or run: . '$target')"
