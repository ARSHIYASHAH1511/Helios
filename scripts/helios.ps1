# Defines the `helios` command. Dot-sourced from the PowerShell profile by scripts/install.ps1.
$global:HeliosRoot = Split-Path -Parent $PSScriptRoot

function global:helios {
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $py) { Write-Error 'helios: python not found on PATH'; return }
    $code = "import sys; sys.path.insert(0, r'$global:HeliosRoot'); from helios.__main__ import main; sys.exit(main() or 0)"
    & $py -X utf8 -c $code @args
}
