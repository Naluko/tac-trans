function Test-TacTransLauncher {
    param($ProcessInfo, [string]$BackendDir)
    if (-not $ProcessInfo -or $ProcessInfo.ProcessId -eq $PID -or
        $ProcessInfo.Name -notin @('python.exe', 'pythonw.exe', 'uvicorn.exe', 'uv.exe')) { return $false }

    $cmd = [string]$ProcessInfo.CommandLine
    if ($cmd -notmatch '(?:^|\s)"?(?:app\.desktop|app\.main:app)"?(?=\s|$)') { return $false }

    # 精确匹配本仓库虚拟环境的启动器，不能把 backend-old 或其他目录算作本仓库。
    $scriptsDir = Join-Path $BackendDir '.venv\Scripts'
    $exe = Join-Path $scriptsDir $ProcessInfo.Name
    if ($ProcessInfo.ExecutablePath -eq $exe) { return $true }
    $scriptsPattern = [regex]::Escape($scriptsDir)
    $program = '^\s*(?:"[^"]+"|\S+)\s+'
    # 路径必须位于程序名（或 Python 所执行的 uvicorn 启动器）位置，忽略普通参数中的路径。
    if ($cmd -match ('^\s*"?' + [regex]::Escape($exe) + '"?(?=\s|$)')) { return $true }
    if ($ProcessInfo.Name -eq 'python.exe' -and
        $cmd -match ($program + '"?' + $scriptsPattern + '\\uvicorn\.exe"?(?=\s|$)')) { return $true }

    # uv 常装在全局目录；只认 uv run 自己的 --project，不认传给子程序的同名参数。
    return $ProcessInfo.Name -eq 'uv.exe' -and
        $cmd -match ($program + 'run\s+--project\s+"?' + [regex]::Escape($BackendDir) + '"?(?=\s|$)')
}

function Stop-TacTransInstances {
    param([string]$BackendDir, [int]$TargetPort)
    $allProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $listeners = @(Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { $_.OwningProcess })
    $portPattern = '(?:^|\s)--port(?:\s+|=)"?' + $TargetPort + '"?(?=\s|$)'

    # 监听者、未就绪的启动器、父进程均需独立证明归属；缺少路径时宁可提示冲突。
    $ids = [System.Collections.Generic.HashSet[int]]::new()
    foreach ($procInfo in $allProcs) {
        if (-not (Test-TacTransLauncher $procInfo $BackendDir)) { continue }
        if ($procInfo.ProcessId -in $listeners) {
            $parentInfo = $allProcs | Where-Object { $_.ProcessId -eq $procInfo.ParentProcessId } | Select-Object -First 1
            if (Test-TacTransLauncher $parentInfo $BackendDir) { [void]$ids.Add($parentInfo.ProcessId) }
        } elseif ($procInfo.CommandLine -notmatch $portPattern) { continue }
        [void]$ids.Add($procInfo.ProcessId)
    }
    foreach ($procId in $ids) {
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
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
