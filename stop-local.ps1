[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateRange(1024, 65535)][int]$WebPort = 32621,
    [ValidateRange(1024, 65535)][int]$AgentPort = 32624
)

$ErrorActionPreference = 'Stop'
if ($WebPort -eq $AgentPort) { throw 'Web and agent ports must be different.' }

$engineer = Join-Path $PSScriptRoot 'engineer'
$launcher = Join-Path $engineer 'workbench_launcher.py'
$statusPath = Join-Path $engineer '.data/workbench-startup.json'
$stopPath = Join-Path $engineer '.data/workbench-stop'
$taskName = 'EngineerAgent.Workbench'

$task = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($task.State -eq 'Running') {
    if ($task.Actions.Count -ne 1 -or -not $task.Actions[0].Arguments.StartsWith('"' + $launcher + '" ', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The running scheduled task belongs to another checkout or program.'
    }
    $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
    if ($status.state -ne 'ready' -or -not $status.supervisorPid) {
        throw 'The workbench has not finished starting. Check its status before stopping it.'
    }
    if ($PSCmdlet.ShouldProcess($taskName, 'Request workbench shutdown')) {
        Set-Content -LiteralPath $stopPath -Encoding ascii -Value $status.supervisorPid
        $deadline = [DateTime]::UtcNow.AddSeconds(20)
        while ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -eq 'Running') {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'The workbench did not stop within 20 seconds.' }
            Start-Sleep -Milliseconds 300
        }
        $status = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($status.state -ne 'stopped') { throw 'The workbench did not confirm shutdown.' }
        Write-Output 'Workbench stopped.'
    }
    return
}

# An older manual launch has no supervisor. Verify the listening process or its
# direct parent against the executable or CLI from this checkout before stopping it.
$nextCli = [regex]::Escape((Join-Path $engineer 'node_modules/next/dist/bin/next').Replace('/', '\'))
$agentPython = [regex]::Escape((Join-Path $PSScriptRoot 'agent-core/.venv/Scripts/python.exe').Replace('/', '\'))
$patterns = @{
    $WebPort = '(?:^|[\s"])' + $nextCli + '(?=[\s"]|$)\s*"?\s+(?:dev|start)\b.*\s--port\s+' + $WebPort + '(?=\s|$)'
    $AgentPort = '(?:^|[\s"])' + $agentPython + '"?\s+-m\s+uvicorn\s+agent_backend:app\b.*\s--port\s+' + $AgentPort + '(?=\s|$)'
}

$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
    Where-Object { $_.LocalAddress -eq '127.0.0.1' -and $_.LocalPort -in @($WebPort, $AgentPort) })
if (-not $listeners) {
    Write-Output 'No workbench is running on the specified ports.'
    return
}

$targets = foreach ($listener in $listeners) {
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    $parent = if ($owner.ParentProcessId) {
        Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.ParentProcessId)"
    }
    $pattern = $patterns[[int]$listener.LocalPort]
    # The Python backend can own a foreground SolidWorks session. Stop only
    # the verified uvicorn listener, never its desktop application children.
    if ($listener.LocalPort -eq $AgentPort -and $owner.Name -eq 'python.exe' -and
        ($owner.CommandLine -match $pattern -or ($parent -and $parent.CreationDate -le $owner.CreationDate -and $parent.CommandLine -match $pattern))) {
        $owner
        continue
    }
    if ($parent -and $parent.CreationDate -le $owner.CreationDate -and $parent.CommandLine -match $pattern) {
        $parent
    } elseif ($owner.CommandLine -match $pattern) {
        $owner
    } else {
        Write-Warning "Port $($listener.LocalPort) is in use, but its process could not be matched to this checkout."
    }
}

foreach ($target in ($targets | Sort-Object ProcessId -Unique)) {
    if ($PSCmdlet.ShouldProcess("$($target.Name) (PID $($target.ProcessId))", 'Stop workbench process tree')) {
        $current = Get-CimInstance Win32_Process -Filter "ProcessId=$($target.ProcessId)"
        if (-not $current -or $current.CreationDate -ne $target.CreationDate) { continue }
        if ($target.Name -eq 'python.exe') {
            Stop-Process -Id $target.ProcessId
            Write-Output "Stopped workbench agent (PID $($target.ProcessId))."
            continue
        }
        & taskkill.exe /PID $target.ProcessId /T /F | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Could not stop workbench process $($target.ProcessId)." }
        Write-Output "Stopped workbench process $($target.ProcessId)."
    }
}
