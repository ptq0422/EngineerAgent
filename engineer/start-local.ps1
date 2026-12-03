param(
    [string]$Node = 'node',
    [ValidateRange(1024, 65535)][int]$WebPort = 3047,
    [ValidateRange(1024, 65535)][int]$AgentPort = 3048
)

$ErrorActionPreference = 'Stop'
$nodeExe = (Get-Command -Name $Node -CommandType Application | Select-Object -First 1).Source
$python = Join-Path $PSScriptRoot '../agent-core/.venv/Scripts/python.exe'
$next = Join-Path $PSScriptRoot 'node_modules/next/dist/bin/next'
if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $next)) {
    throw 'Install the agent-core and engineer dependencies first.'
}
if ($WebPort -eq $AgentPort) { throw 'Use different web and agent ports.' }
foreach ($port in $WebPort, $AgentPort) {
    $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
    try { $probe.Start() } finally { $probe.Stop() }
}

$data = Join-Path $PSScriptRoot '.data'
New-Item -ItemType Directory -Path $data -Force | Out-Null
if (-not $env:WPS_SHARE_LOCAL_ROOT) {
    $env:WPS_SHARE_LOCAL_ROOT = Join-Path $data 'wps-shared'
}
if (-not $env:WPS_TEMPLATE_ROOT) {
    $env:WPS_TEMPLATE_ROOT = Join-Path $env:WPS_SHARE_LOCAL_ROOT 'templates'
}
if (-not $env:CAD_COMPONENT_ROOT) {
    $env:CAD_COMPONENT_ROOT = Join-Path $data 'cad-components'
}
if (-not $env:CAD_TEMPLATE_ROOT) {
    $env:CAD_TEMPLATE_ROOT = Join-Path $data 'cad-templates'
}
if (-not $env:ENGINEER_STANDARDS_ROOT) {
    $env:ENGINEER_STANDARDS_ROOT = Join-Path $data 'standards'
}
$cadStandards = Join-Path $env:ENGINEER_STANDARDS_ROOT 'cad'
$seedCadStandards = -not (Test-Path -LiteralPath $cadStandards)
$wpsStandards = Join-Path $env:ENGINEER_STANDARDS_ROOT 'wps'
New-Item -ItemType Directory -Force -Path $env:CAD_COMPONENT_ROOT, $env:CAD_TEMPLATE_ROOT, $env:WPS_TEMPLATE_ROOT, $cadStandards, $wpsStandards | Out-Null
if ($seedCadStandards) {
Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'standards-seed/cad') -File | ForEach-Object {
    $destination = Join-Path $cadStandards $_.Name
    if (-not (Test-Path -LiteralPath $destination)) {
        Copy-Item -LiteralPath $_.FullName -Destination $destination
    }
}
}
$env:ENGINEER_AGENT_URL = "http://127.0.0.1:$AgentPort/chat"
$env:AGENT_API_KEY = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$env:PYTHONUTF8 = '1'
$env:NEXT_TELEMETRY_DISABLED = '1'
if (-not $env:PROTOTYPE_NEXT_DIR) { $env:PROTOTYPE_NEXT_DIR = '.next-local-dev' }

$agent = Start-Process -FilePath $python -ArgumentList '-m','uvicorn','agent_backend:app','--host','127.0.0.1','--port',"$AgentPort" `
    -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $data "agent-$AgentPort.stdout.log") -RedirectStandardError (Join-Path $data "agent-$AgentPort.stderr.log")
try {
    $web = Start-Process -FilePath $nodeExe -ArgumentList 'node_modules/next/dist/bin/next','dev','--hostname','127.0.0.1','--port',"$WebPort" `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $data "web-$WebPort.stdout.log") -RedirectStandardError (Join-Path $data "web-$WebPort.stderr.log")
} catch {
    Stop-Process -InputObject $agent -ErrorAction SilentlyContinue
    throw
}

Write-Output "Web: http://127.0.0.1:$WebPort (PID $($web.Id))"
Write-Output "Agent: http://127.0.0.1:$AgentPort/health (PID $($agent.Id))"
