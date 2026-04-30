$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$botScript = Join-Path $repoRoot "bot.py"
$logsDir = Join-Path $repoRoot "logs"
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$stdoutLog = Join-Path $logsDir "main-bot-$timestamp.stdout.log"
$stderrLog = Join-Path $logsDir "main-bot-$timestamp.stderr.log"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python launcher not found at $python"
}

if (-not (Test-Path -LiteralPath $botScript)) {
    throw "Bot script not found at $botScript"
}

if (-not (Test-Path -LiteralPath $logsDir)) {
    New-Item -ItemType Directory -Path $logsDir | Out-Null
}

Set-Location -LiteralPath $repoRoot

Write-Host "Starting main bot from: $repoRoot"
Write-Host "Stdout log: $stdoutLog"
Write-Host "Stderr log: $stderrLog"

try {
    $process = Start-Process `
        -FilePath $python `
        -ArgumentList "bot.py" `
        -WorkingDirectory $repoRoot `
        -RedirectStandardOutput $stdoutLog `
        -RedirectStandardError $stderrLog `
        -PassThru

    Write-Host "Launched Python PID: $($process.Id)"
    $process.WaitForExit()
    $exitMessage = "bot.py exited with code $($process.ExitCode)"
    if ($process.ExitCode -eq 0) {
        $exitMessage | Out-File -FilePath $stdoutLog -Encoding utf8 -Append
    }
    else {
        $exitMessage | Out-File -FilePath $stderrLog -Encoding utf8 -Append
    }
    Write-Host $exitMessage
    exit $process.ExitCode
}
catch {
    $message = "Failed to launch bot.py: $($_.Exception.Message)"
    $message | Out-File -FilePath $stderrLog -Encoding utf8 -Append
    Write-Error $message
    throw
}
