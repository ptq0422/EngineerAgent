[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)][int]$WebPort = 32621,
    [ValidateRange(1024, 65535)][int]$AgentPort = 32624,
    [string]$ConfigDirectory,
    [string]$Python,
    [string]$Node = 'node',
    [switch]$Restart
)

$ErrorActionPreference = 'Stop'
if ($WebPort -eq $AgentPort) { throw 'Web and agent ports must be different.' }

$engineer = Join-Path $PSScriptRoot 'engineer'
$commonGit = & git -C $PSScriptRoot rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the primary checkout.' }
$primary = Split-Path $commonGit
if (-not $ConfigDirectory) { $ConfigDirectory = Join-Path $primary 'engineer' }
$ConfigDirectory = (Resolve-Path -LiteralPath $ConfigDirectory).Path
if (-not $Python) {
    $Python = Join-Path $PSScriptRoot 'agent-core/.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $Python)) {
        $Python = Join-Path $primary 'agent-core/.venv/Scripts/python.exe'
    }
}
$Python = (Resolve-Path -LiteralPath $Python).Path
$wpsProject = Join-Path $PSScriptRoot 'mcp/WpsMCP'
$wpsPython = Join-Path $wpsProject '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $wpsPython -PathType Leaf)) {
    $uv = Get-Command -Name uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($uv) {
        & $uv.Source --directory $wpsProject sync --locked --python 3.13
        if ($LASTEXITCODE -ne 0) { Write-Warning 'WpsMCP dependency installation failed. See the uv output above.' }
    } else {
        Write-Warning 'WpsMCP is missing its Python environment. Install uv to restore it.'
    }
}
$nodeExe = (Get-Command -Name $Node -CommandType Application | Select-Object -First 1).Source
$launcher = Join-Path $engineer 'workbench_launcher.py'
$statusPath = Join-Path $engineer '.data/workbench-startup.json'
$stopPath = Join-Path $engineer '.data/workbench-stop'
$taskName = 'EngineerAgent.Workbench'
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$arguments = '"{0}" --node "{1}" --config-dir "{2}" --web-port {3} --agent-port {4}' -f $launcher, $nodeExe, $ConfigDirectory, $WebPort, $AgentPort

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    if ($existing.Actions.Count -ne 1 -or $existing.Actions[0].Arguments -notmatch '^"[^"]+[\\/]engineer[\\/]workbench_launcher\.py" ') {
        throw "The task name $taskName is already used by another program."
    }
    if ($existing.State -eq 'Running') {
        if (-not $Restart) { throw 'The workbench is already running. Use -Restart to restart it.' }
        if ($existing.Actions[0].Arguments -notlike ('"' + $launcher + '" *')) {
            throw 'The workbench was started from a different checkout. Restart it from that checkout.'
        }
        $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($status.state -ne 'ready' -or -not $status.supervisorPid) {
            throw 'The previous start is still in progress. See its status and logs before restarting.'
        }
        Set-Content -LiteralPath $stopPath -Encoding ascii -Value $status.supervisorPid
        $stopDeadline = [DateTime]::UtcNow.AddSeconds(15)
        while ((Get-ScheduledTask -TaskName $taskName).State -eq 'Running') {
            if ([DateTime]::UtcNow -ge $stopDeadline) { throw 'The previous workbench did not stop.' }
            Start-Sleep -Milliseconds 300
        }
        $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($status.state -ne 'stopped') { throw 'The previous workbench did not finish shutting down.' }
    }
}

$action = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $engineer
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
if (Test-Path -LiteralPath $statusPath) { Remove-Item -LiteralPath $statusPath }
Start-ScheduledTask -TaskName $taskName

$deadline = [DateTime]::UtcNow.AddSeconds(200)
while ([DateTime]::UtcNow -lt $deadline) {
    if (Test-Path -LiteralPath $statusPath) {
        $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($status.state -eq 'failed') { throw $status.error }
        if ($status.state -eq 'ready') {
            Write-Output "Workbench: $($status.web)"
            Write-Output "Agent: $($status.agent)/health"
            Write-Output ("Configured models: " + ($status.models -join ', '))
            return
        }
    }
    Start-Sleep -Milliseconds 500
}
throw "The workbench did not become ready. See $statusPath and the workbench logs in the same directory."
