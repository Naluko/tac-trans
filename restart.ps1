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
. (Join-Path $Root "scripts\process-cleanup.ps1")

Write-Host "[重启] 正在停止旧的 TacTrans 后台引擎与窗口..." -ForegroundColor Yellow

Stop-TacTransInstances -BackendDir $BackendDir -TargetPort $Port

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
    uv run --project $BackendDir python -m uvicorn app.main:app --host 127.0.0.1 --port $Port
    exit $LASTEXITCODE
} else {
    Write-Host "[重启] 正在重新启动 TacTrans..." -ForegroundColor Green
    & (Join-Path $Root "start.ps1") -Port $Port -Width $Width -Height $Height
    exit $LASTEXITCODE
}
