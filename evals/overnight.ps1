# Compares the pipeline with the agent on half of the dev questions, unattended, on Windows:
#     .\evals\overnight.ps1
# Run it again after an interruption: questions that already have an answer are skipped.
# Do not commit while it runs, because evals.run does not mix two versions of the code in one file.
param(
    [int]$Every = 2,
    # Both systems finish a round before the next one starts, so that a night that ends early still
    # compares the same questions. With every second question, each round adds one database.
    [int[]]$Rounds = @(24, 50, 65, 80),
    [string[]]$Systems = @('pipeline', 'agent'),
    [string]$Name = 'dev-half-4b'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
Set-Location $root
$python = '.venv\Scripts\python.exe'
New-Item -ItemType Directory -Force runs | Out-Null
$log = "runs\$Name.log"

function Write-Log([string]$text) { "$(Get-Date -Format 'HH:mm:ss') $text" | Tee-Object $log -Append }

# Only for this process, so .env and the power settings of the computer stay as they are.
$env:DATASET = 'bird'
$env:MODEL_TIMEOUT_SECONDS = '900'  # The longest prompts need more than the usual 300 seconds.
$env:LLAMA_ARG_CACHE_RAM = '0'      # Old prompts would fill the memory and distort the times.
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONUTF8 = '1'
Add-Type -Namespace Win32 -Name Power -MemberDefinition `
    '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);'
$awake = [uint32]'0x80000001'       # Continuous, system required. The screen may still turn off.
[Win32.Power]::SetThreadExecutionState($awake) | Out-Null
if ([Win32.Power]::SetThreadExecutionState($awake) -ne $awake) { throw 'Cannot keep Windows awake.' }

Write-Log "Started: $($Systems -join ', '), every $Every, rounds $($Rounds -join ', ')"
$failed = @()
foreach ($round in $Rounds) {
    foreach ($system in $Systems) {
        foreach ($attempt in 1..3) {
            & $python -m evals.run dev --system $system --name "$Name-$system" --every $Every `
                --limit $round 2>&1 | Tee-Object $log -Append
            $ok = $LASTEXITCODE -eq 0
            if ($ok) { break }
            Write-Log "$system stopped in round $round, attempt $attempt. Starting the app again."
            try { & "$root\start.ps1" 2>&1 | Tee-Object $log -Append } catch { Write-Log "$_" }
            Start-Sleep 10
        }
        if (-not $ok) { $failed += "$system in round $round" }
    }
}

$graded = foreach ($system in $Systems) {
    if (Test-Path "runs\$Name-$system.jsonl") {
        & $python -m evals.grade "runs/$Name-$system.jsonl" | Out-Null
        if ($LASTEXITCODE -eq 0) { "runs/$Name-$system.graded.jsonl" }
    }
}
if ($graded) { & $python -m evals.report @graded | Tee-Object "runs\$Name.report.md" }
Write-Log $(if ($failed) { "Finished, but gave up on: $($failed -join '; ')" } else { 'Finished.' })
