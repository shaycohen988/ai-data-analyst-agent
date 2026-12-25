# Starts the model and the app on Windows:   .\start.ps1        (4B, the default)
#                                            .\start.ps1 9b     (needs about 8 GB of free memory)
# Stops both:                                .\start.ps1 stop
param([ValidateSet('4b', '9b', 'stop')][string]$Model = '4b')
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# One number for the model server and the app, so that they cannot differ.
$contextTokens = 24576

# Only a server that was started from this folder's models is ever stopped.
$ours = Get-CimInstance Win32_Process -Filter "Name = 'llama-server.exe'" |
    Where-Object { $_.CommandLine -like '*data\models\Qwen3.5-*' }
$name = "qwen3.5-$Model"
$same = "*--alias $name * -c $contextTokens *"
if ($ours -and $ours.CommandLine -notlike $same) {
    $ours | ForEach-Object { Stop-Process -Id $_.ProcessId }
    $ours = $null
}
if ($Model -eq 'stop') { docker compose down; return }

if (-not (Test-Path .env)) { Copy-Item .env.example .env }
if (-not $ours) {
    $file = "data\models\Qwen3.5-$($Model.ToUpper())-Q4_K_M.gguf"
    if (-not (Test-Path $file)) { throw "$file is missing. The README says where to get it." }
    $server = (Get-Command llama-server -ErrorAction SilentlyContinue).Source
    if (-not $server) {
        $packages = "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\ggml.llamacpp*\llama-server.exe"
        $server = (Get-Item $packages -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
    }
    if (-not $server) { throw 'llama.cpp is missing. Run: winget install ggml.llamacpp' }
    $options = "-m $file --alias $name --port 8080 -np 1 -c $contextTokens -ngl all --reasoning off --no-mmproj"
    Start-Process $server $options -WindowStyle Minimized
}

Write-Host "Loading $name..."
$deadline = (Get-Date).AddMinutes(3)
while ($true) {
    try { Invoke-RestMethod http://127.0.0.1:8080/health -TimeoutSec 2 | Out-Null; break } catch {
        if ((Get-Date) -gt $deadline) { throw 'The model did not start within 3 minutes.' }
        Start-Sleep 1
    }
}
$env:MODEL_NAME = $name
$env:MODEL_CONTEXT_TOKENS = $contextTokens
# The services read the database files when they start, so they start again after new data.
docker compose up --detach --build --force-recreate --wait agent
if ($LASTEXITCODE) { throw 'The app did not start.' }
Write-Host 'Ready: http://localhost:8300'
