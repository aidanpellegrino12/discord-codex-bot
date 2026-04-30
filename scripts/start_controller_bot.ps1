$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$controllerScript = Join-Path $repoRoot "controller_bot.py"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python launcher not found at $python"
}

if (-not (Test-Path -LiteralPath $controllerScript)) {
    throw "Controller bot script not found at $controllerScript"
}

& $python $controllerScript
