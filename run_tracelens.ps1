param(
  [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"

# Stop any stale TraceLens server already bound to this port
$existing = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique
foreach ($procId in $existing) {
  if ($procId -and $procId -ne $PID) {
    Write-Host "Stopping previous server on port $Port (PID $procId)..." -ForegroundColor Yellow
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
  }
}

Write-Host "Starting TraceLens on http://127.0.0.1:$Port (auto-reload enabled) ..." -ForegroundColor Cyan
Set-Location (Join-Path $Root "backend")
& $Py -m uvicorn app.main:app --host 127.0.0.1 --port $Port --reload --reload-dir app
