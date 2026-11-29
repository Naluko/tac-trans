[CmdletBinding()]
param(
    [switch]$Dev,
    [int]$Port = 18765,
    [int]$Width = 920,
    [int]$Height = 720
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$DistDir = Join-Path $FrontendDir "dist"

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  TacTrans — 游戏实时战术翻译控制台" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[错误] 未检测到 uv，请先安装: https://docs.astral.sh/uv/getting-started/installation/" -ForegroundColor Red
    exit 1
}

function Invoke-FrontendBuild {
    Push-Location $FrontendDir
    try {
        if (Get-Command pnpm -ErrorAction SilentlyContinue) {
            if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                Write-Host "[前端] 首次运行，正在安装前端依赖 (pnpm install)..." -ForegroundColor Yellow
                pnpm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            Write-Host "[前端] 正在构建控制台界面 (pnpm build)..." -ForegroundColor Yellow
            pnpm build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        } elseif (Get-Command npm -ErrorAction SilentlyContinue) {
            if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                Write-Host "[前端] 首次运行，正在安装前端依赖 (npm install)..." -ForegroundColor Yellow
                npm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            Write-Host "[前端] 正在构建控制台界面 (npm run build)..." -ForegroundColor Yellow
            npm run build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        } else {
            Write-Host "[错误] 未检测到 pnpm 或 npm，请先安装 Node.js (https://nodejs.org/)" -ForegroundColor Red
            exit 1
        }
    } finally {
        Pop-Location
    }
}

function Ensure-HealthyVenv {
    $venvDir = Join-Path $BackendDir ".venv"
    $venvPy = Join-Path $venvDir "Scripts\python.exe"
    if (Test-Path $venvDir) {
        $ok = $false
        if (Test-Path $venvPy) {
            Push-Location $BackendDir
            try {
                & $venvPy -c "import pathlib, app; assert pathlib.Path(app.__file__).resolve().is_relative_to(pathlib.Path.cwd().resolve())" 2>$null
                if ($LASTEXITCODE -eq 0) { $ok = $true }
            } catch {
                $ok = $false
            } finally {
                Pop-Location
            }
        }
        if (-not $ok) {
            Write-Host "[环境] 检测到项目目录已移动/改名，正在自动重建 Python 虚拟环境..." -ForegroundColor Yellow
            Remove-Item -Recurse -Force $venvDir -ErrorAction SilentlyContinue
            Push-Location $BackendDir
            try {
                uv sync
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            } finally {
                Pop-Location
            }
        }
    }
}

function Stop-TacTransInstances {
    param([int]$TargetPort)
    $ProjectPattern = [regex]::Escape($BackendDir)
    $allProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)

    $portConns = @()
    try {
        $portConns = @(Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue)
    } catch {
        $portConns = @()
    }

    foreach ($conn in $portConns) {
        if ($conn.OwningProcess -le 0) { continue }
        $procInfo = $allProcs | Where-Object { $_.ProcessId -eq $conn.OwningProcess } | Select-Object -First 1
        if ($procInfo -and (
            ($procInfo.CommandLine -like "*app.desktop*") -or
            ($procInfo.CommandLine -like "*app.main:app*") -or
            ($procInfo.CommandLine -match $ProjectPattern)
        )) {
            Stop-Process -Id $procInfo.ProcessId -Force -ErrorAction SilentlyContinue
            if ($procInfo.ParentProcessId -gt 0) {
                $parentInfo = $allProcs | Where-Object { $_.ProcessId -eq $procInfo.ParentProcessId } | Select-Object -First 1
                if ($parentInfo -and $parentInfo.Name -eq "uv.exe" -and (
                    ($parentInfo.CommandLine -like "*app.desktop*") -or
                    ($parentInfo.CommandLine -like "*app.main:app*") -or
                    ($parentInfo.CommandLine -match $ProjectPattern)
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
                ($_.CommandLine -like "*app.desktop*" -and ($_.CommandLine -match $ProjectPattern -or $_.CommandLine -like "*--port $TargetPort*")) -or
                ($_.CommandLine -like "*app.main:app*" -and $_.CommandLine -like "*$TargetPort*")
            )
        } |
        ForEach-Object {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }

    $busy = $null
    for ($i = 0; $i -lt 20; $i++) {
        try {
            $busy = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        } catch {
            $busy = $null
        }
        if (-not $busy) { break }
        Start-Sleep -Milliseconds 150
    }

    if ($busy) {
        $proc = Get-Process -Id $busy.OwningProcess -ErrorAction SilentlyContinue
        $pname = if ($proc) { "$($proc.ProcessName) (PID $($busy.OwningProcess))" } else { "PID $($busy.OwningProcess)" }
        Write-Host "[错误] 端口 $TargetPort 已被其他程序占用: $pname。请先释放端口或使用 -Port 参数指定其他端口。" -ForegroundColor Red
        exit 1
    }
}

Ensure-HealthyVenv

if ($Dev) {
    Write-Host "[DEV] 正在启动前端热更新服务 (http://127.0.0.1:5173)..." -ForegroundColor Yellow
    $devCmd = if (Get-Command pnpm -ErrorAction SilentlyContinue) { "pnpm dev" } else { "npm run dev" }
    $psShell = if (Get-Command pwsh -ErrorAction SilentlyContinue) { "pwsh" } else { "powershell" }
    Start-Process $psShell -WorkingDirectory $FrontendDir -ArgumentList "-NoExit", "-Command", $devCmd
    Write-Host "[DEV] 正在启动 Python 本地引擎 (http://127.0.0.1:$Port)..." -ForegroundColor Yellow
    $env:TACTRANS_DISABLE_AUTH = "1"
    Set-Location $BackendDir
    uv run uvicorn app.main:app --host 127.0.0.1 --port $Port --reload
    exit $LASTEXITCODE
}

Stop-TacTransInstances -TargetPort $Port

if (-not (Test-Path (Join-Path $DistDir "index.html"))) {
    Invoke-FrontendBuild
}

Write-Host "[启动] 正在启动 TacTrans 原生无边框桌面客户端 (端口 $Port)..." -ForegroundColor Green
Set-Location $BackendDir
uv run python -m app.desktop --port $Port --width $Width --height $Height
exit $LASTEXITCODE
