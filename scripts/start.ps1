param(
    [string]$PythonPath = 'D:\conda_envs\langchain1.2\python.exe',
    [int]$Port = 8000
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Conda Python not found: $PythonPath. Pass -PythonPath with the langchain1.2 interpreter."
}
$env:PYTHONUTF8 = '1'
& $PythonPath -X utf8 api_server.py --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
