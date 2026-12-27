$ErrorActionPreference = 'Stop'
$envDir = Join-Path $PSScriptRoot '.data/mineru-env'
$python = Join-Path $envDir 'Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) {
    uv venv --python 3.12 $envDir
    if ($LASTEXITCODE) { throw 'Could not create the MinerU environment' }
}
uv pip install --python $python 'mineru==4.5.6'
if ($LASTEXITCODE) { throw 'MinerU installation failed' }
& (Join-Path $envDir 'Scripts/mineru-models-download.exe') --tier basic --small-backend onnx --source modelscope
if ($LASTEXITCODE) { throw 'MinerU model download failed' }
