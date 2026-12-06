# Create or restore the Herdr "Helios" workspace. Idempotent: reuses what exists, recreates missing panes,
# restarts agents whose pane is back at a shell prompt. Never touches other workspaces.
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$cfg = Get-Content (Join-Path $repo 'helios.config.json') -Raw | ConvertFrom-Json

function Invoke-Herdr {
    $out = & herdr @args
    if ($LASTEXITCODE -ne 0) { throw "herdr $($args -join ' ') failed: $out" }
    if ($out) { ($out -join "`n") | ConvertFrom-Json }
}

# Fresh PATH from the registry: the herdr server may predate installs such as kiro-cli.
$freshPath = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')

# label, agent kind (herdr), helios agent name
$wanted = @(
    @{ label = 'claude-orchestrator'; kind = 'claude'; agent = 'claude' },
    @{ label = 'antigravity-worker';  kind = 'agy';    agent = 'agy' },
    @{ label = 'kiro-agent';          kind = 'kiro';   agent = 'kiro' },
    @{ label = 'gemini-agent';        kind = 'gemini'; agent = 'gemini' }
) | Where-Object { $cfg.agents.($_.agent).enabled }

$ws = (Invoke-Herdr workspace list).result.workspaces | Where-Object { $_.label -eq 'Helios' } | Select-Object -First 1
if (-not $ws) {
    $created = Invoke-Herdr workspace create --label Helios --cwd $repo --no-focus
    $ws = $created.result.workspace
    Write-Host "created workspace Helios ($($ws.workspace_id))"
} else {
    Write-Host "workspace Helios exists ($($ws.workspace_id))"
}
$wsId = $ws.workspace_id

function Get-HeliosPanes { (Invoke-Herdr pane list).result.panes | Where-Object { $_.workspace_id -eq $wsId } }

$panes = @(Get-HeliosPanes)
$shell = $panes | Where-Object { $_.label -eq 'helios-shell' } | Select-Object -First 1
if (-not $shell) {
    $shell = $panes | Where-Object { -not $_.label -and -not $_.agent } | Select-Object -First 1
    if (-not $shell) { throw 'no free pane in Helios workspace for the primary shell' }
    Invoke-Herdr pane rename $shell.pane_id helios-shell | Out-Null
    Write-Host "primary shell: $($shell.pane_id) -> helios-shell"
}

$anchor = $null
foreach ($w in $wanted) {
    $p = @(Get-HeliosPanes) | Where-Object { $_.label -eq $w.label } | Select-Object -First 1
    if (-not $p) {
        # first agent pane goes to the right of the shell; the rest stack below it
        $args2 = if ($anchor) { @('pane', 'split', $anchor, '--direction', 'down') } else { @('pane', 'split', $shell.pane_id, '--direction', 'right', '--ratio', '0.45') }
        $new = Invoke-Herdr @args2 --cwd $repo --no-focus
        $p = $new.result.pane
        Invoke-Herdr pane rename $p.pane_id $w.label | Out-Null
        Write-Host "created pane $($w.label) ($($p.pane_id))"
    }
    if (-not $anchor) { $anchor = $p.pane_id }
    if ($p.agent -eq $w.kind) {
        Write-Host "$($w.label): agent $($w.kind) already running ($($p.agent_status))"
        continue
    }
    # pane shells inherit the herdr server's (possibly stale) PATH; refresh it before launching the agent
    & herdr pane run $p.pane_id "`$env:Path = '$freshPath'; Clear-Host" | Out-Null
    Start-Sleep -Milliseconds 800
    try {
        Invoke-Herdr agent start $w.label --kind $w.kind --pane $p.pane_id --timeout 90000 | Out-Null
        Write-Host "$($w.label): started $($w.kind)"
    } catch {
        Write-Warning "$($w.label): could not start $($w.kind): $_"
        Write-Warning "  look at the pane (it may be asking you to trust the folder), then run 'helios workspace' again"
    }
}

Write-Host "`nverification (herdr agent list, Helios workspace):"
(Invoke-Herdr agent list).result.agents | Where-Object { $_.workspace_id -eq $wsId } |
    ForEach-Object { "  {0,-22} kind={1,-7} status={2}" -f $_.name, $_.agent, $_.agent_status }
