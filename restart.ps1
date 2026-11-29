[CmdletBinding()]
param(
    [switch]$Build,
    [switch]$NoWindow,
    [int]$Port = 18765,
    [int]$Width = 920,
    [int]$Height = 720
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$BackendPattern = [regex]::Escape($BackendDir)

Write-Host "[重启] 正在停止旧的 TacTrans 后台引擎与窗口..." -ForegroundColor Yellow

$allProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)

$portConns = @()
try {
    $portConns = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
} catch {
    $portConns = @()
}

foreach ($conn in $portConns) {
    if ($conn.OwningProcess -le 0) { continue }
    $procInfo = $allProcs | Where-Object { $_.ProcessId -eq $conn.OwningProcess } | Select-Object -First 1
    if ($procInfo -and (
        ($procInfo.CommandLine -like "*app.desktop*") -or
        ($procInfo.CommandLine -like "*app.main:app*") -or
        ($procInfo.CommandLine -match $BackendPattern)
    )) {
        Stop-Process -Id $procInfo.ProcessId -Force -ErrorAction SilentlyContinue
        if ($procInfo.ParentProcessId -gt 0) {
            $parentInfo = $allProcs | Where-Object { $_.ProcessId -eq $procInfo.ParentProcessId } | Select-Object -First 1
            if ($parentInfo -and $parentInfo.Name -eq "uv.exe" -and (
                ($parentInfo.CommandLine -like "*app.desktop*") -or
                ($parentInfo.CommandLine -like "*app.main:app*") -or
                ($parentInfo.CommandLine -match $BackendPattern)
            )) {
                Stop-Process -Id $parentInfo.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

$allProcs |
    Where-Object {
        $_.ProcessId -ne $PID -and
        ($_.Name -eq "python.exe" -or $_.Name -eq "uv.exe") -and (
            ($_.CommandLine -like "*app.desktop*" -and ($_.CommandLine -match $BackendPattern -or $_.CommandLine -like "*--port $Port*")) -or
            ($_.CommandLine -like "*app.main:app*" -and $_.CommandLine -like "*$Port*")
        )
    } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }

$busy = $null
for ($i = 0; $i -lt 20; $i++) {
    try {
        $busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    } catch {
        $busy = $null
    }
    if (-not $busy) { break }
    Start-Sleep -Milliseconds 150
}

if ($busy) {
    $proc = Get-Process -Id $busy.OwningProcess -ErrorAction SilentlyContinue
    $pname = if ($proc) { "$($proc.ProcessName) (PID $($busy.OwningProcess))" } else { "PID $($busy.OwningProcess)" }
    Write-Host "[错误] 端口 $Port 仍被其他程序占用: $pname。请手动释放或使用 -Port 参数。" -ForegroundColor Red
    exit 1
}

if ($Build) {
    Write-Host "[重启] 正在重新构建前端..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    try {
        if (Get-Command pnpm -ErrorAction SilentlyContinue) {
            if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                pnpm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            pnpm build
        } else {
            if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                npm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            npm run build
        }
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally {
        Pop-Location
    }
}

if ($NoWindow) {
    Write-Host "[重启] 仅启动后端引擎 (http://127.0.0.1:$Port)..." -ForegroundColor Green
    Set-Location $BackendDir
    uv run uvicorn app.main:app --host 127.0.0.1 --port $Port
    exit $LASTEXITCODE
} else {
    Write-Host "[重启] 正在重新启动 TacTrans..." -ForegroundColor Green
    & (Join-Path $Root "start.ps1") -Port $Port -Width $Width -Height $Height
    exit $LASTEXITCODE
}
