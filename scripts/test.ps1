param([string]$PythonPath = 'D:\conda_envs\langchain1.2\python.exe')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Conda Python not found: $PythonPath"
}
$env:PYTHONUTF8 = '1'
& $PythonPath -X utf8 -m pytest -q --tb=short @args
exit $LASTEXITCODE
