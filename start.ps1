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

function Ensure-FrontendDeps {
    if (Get-Command pnpm -ErrorAction SilentlyContinue) {
        if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            Push-Location $FrontendDir
            try {
                Write-Host "[前端] 首次运行，正在安装前端依赖 (pnpm install --frozen-lockfile)..." -ForegroundColor Yellow
                pnpm install --frozen-lockfile
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            } finally {
                Pop-Location
            }
        }
        return "pnpm"
    } elseif (Get-Command npm -ErrorAction SilentlyContinue) {
        if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            Push-Location $FrontendDir
            try {
                Write-Host "[前端] 首次运行，正在安装前端依赖 (npm install)..." -ForegroundColor Yellow
                npm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            } finally {
                Pop-Location
            }
        }
        return "npm"
    } else {
        Write-Host "[错误] 未检测到 pnpm 或 npm，请先安装 Node.js (https://nodejs.org/)" -ForegroundColor Red
        exit 1
    }
}

function Invoke-FrontendBuild {
    $pkgMgr = Ensure-FrontendDeps
    Push-Location $FrontendDir
    try {
        if ($pkgMgr -eq "pnpm") {
            Write-Host "[前端] 正在构建控制台界面 (pnpm build)..." -ForegroundColor Yellow
            pnpm build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        } else {
            Write-Host "[前端] 正在构建控制台界面 (npm run build)..." -ForegroundColor Yellow
            npm run build
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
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
                if ($LASTEXITCODE -eq 0) {
                    $venvUvicorn = Join-Path $venvDir "Scripts\uvicorn.exe"
                    if (-not (Test-Path $venvUvicorn)) {
                        $ok = $true
                    } else {
                        # 同步校验入口 trampoline，防止目录改名后旧绝对路径残留导致 uv trampoline 报错。
                        & $venvUvicorn --version *> $null
                        if ($LASTEXITCODE -eq 0) { $ok = $true }
                    }
                }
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

. (Join-Path $Root "scripts\process-cleanup.ps1")

Ensure-HealthyVenv

if ($Dev) {
    Stop-TacTransInstances -BackendDir $BackendDir -TargetPort $Port
    $pkgMgr = Ensure-FrontendDeps
    Write-Host "[DEV] 正在启动前端热更新服务 (http://127.0.0.1:5173 -> 后端 $Port)..." -ForegroundColor Yellow
    $devCmd = if ($pkgMgr -eq "pnpm") { "pnpm dev" } else { "npm run dev" }
    $psShell = if (Get-Command pwsh -ErrorAction SilentlyContinue) { "pwsh" } else { "powershell" }
    Start-Process $psShell -WorkingDirectory $FrontendDir -ArgumentList "-NoExit", "-Command", "`$env:TACTRANS_BACKEND_PORT='$Port'; $devCmd"
    Write-Host "[DEV] 正在启动 Python 本地引擎 (http://127.0.0.1:$Port)..." -ForegroundColor Yellow
    # 开发后端才允许免鉴权；启动失败或中断时同样恢复调用方环境。
    $previousAuth = $env:TACTRANS_DISABLE_AUTH
    Push-Location $BackendDir
    try {
        $env:TACTRANS_DISABLE_AUTH = "1"
        uv run --project $BackendDir python -m uvicorn app.main:app --host 127.0.0.1 --port $Port --reload
        exit $LASTEXITCODE
    } finally {
        if ($null -eq $previousAuth) {
            Remove-Item Env:TACTRANS_DISABLE_AUTH -ErrorAction SilentlyContinue
        } else {
            $env:TACTRANS_DISABLE_AUTH = $previousAuth
        }
        Pop-Location
    }
}

Stop-TacTransInstances -BackendDir $BackendDir -TargetPort $Port

if (-not (Test-Path (Join-Path $DistDir "index.html"))) {
    Invoke-FrontendBuild
}

Write-Host "[启动] 正在启动 TacTrans 原生无边框桌面客户端 (端口 $Port)..." -ForegroundColor Green
Set-Location $BackendDir
# 即使调用方遗留了开发变量，桌面模式也必须启用鉴权。
Remove-Item Env:TACTRANS_DISABLE_AUTH -ErrorAction SilentlyContinue
uv run --project $BackendDir python -m app.desktop --port $Port --width $Width --height $Height
exit $LASTEXITCODE
