# Общие функции для Deploy-Deforum.ps1 / Restore-Deforum.ps1 / Test-Deployment.ps1.
# Не содержит абсолютных путей: все пути приходят через параметры.
Set-StrictMode -Version 2

function Initialize-Console {
    try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
}

function Write-Banner([string]$Text) {
    Write-Host ''
    Write-Host ('=' * 70) -ForegroundColor Cyan
    Write-Host "  $Text" -ForegroundColor Cyan
    Write-Host ('=' * 70) -ForegroundColor Cyan
}
function Write-Step([string]$Num, [string]$Text) { Write-Host ''; Write-Host "[$Num] $Text" -ForegroundColor Cyan }
function Write-Info([string]$Text) { Write-Host "    $Text" }
function Write-Ok([string]$Text)   { Write-Host "    OK: $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "    ВНИМАНИЕ: $Text" -ForegroundColor Yellow }
function Write-Err([string]$Text)  { Write-Host "    ОШИБКА: $Text" -ForegroundColor Red }

function Get-FullPath([string]$Path) {
    $p = [IO.Path]::GetFullPath($Path)
    if ($p.Length -gt 3) { $p = $p.TrimEnd('\') }
    return $p
}

function Test-IsInside([string]$Child, [string]$Parent) {
    $c = (Get-FullPath $Child).TrimEnd('\') + '\'
    $p = (Get-FullPath $Parent).TrimEnd('\') + '\'
    return $c.StartsWith($p, [StringComparison]::OrdinalIgnoreCase)
}

function Invoke-Git([string]$Repo, [string[]]$GitArgs) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & git -C $Repo @GitArgs 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $old }
    if ($code -ne 0) { throw ("git {0} завершился с кодом {1}: {2}" -f ($GitArgs -join ' '), $code, ($out -join ' ')) }
    return @($out | Where-Object { $_ -ne $null -and $_ -ne '' })
}

# Пути, которые НЕ попадают в установленное расширение (dev-инструменты, тесты, Git-метаданные, кэши).
$script:ExcludeTop = @('.git', '.github', '.vscode', 'tests', 'tools', '.gitignore', '.gitattributes',
                       'pytest.ini', 'requirements-dev.txt', 'CONTRIBUTING.md')
function Test-Excluded([string]$Rel) {
    $r = $Rel.Replace('\', '/')
    $segs = $r.Split('/')
    if ($script:ExcludeTop -contains $segs[0]) { return $true }
    if ($segs -contains '__pycache__') { return $true }
    if ($r -match '\.(pyc|pyo|pyi)$') { return $true }
    return $false
}

function Test-IsCache([string]$Rel) {
    $r = $Rel.Replace('\', '/')
    return (($r.Split('/') -contains '__pycache__') -or ($r -match '\.(pyc|pyo)$'))
}

function Get-FileSha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $fs = [IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite')
    try { return ([BitConverter]::ToString($sha.ComputeHash($fs))).Replace('-', '').ToLowerInvariant() }
    finally { $fs.Dispose(); $sha.Dispose() }
}

# Манифест каталога: относительный путь (с '/') -> SHA-256. Пустые каталоги не учитываются.
function Get-DirManifest([string]$Root, [switch]$ExcludeCache) {
    $rootFull = Get-FullPath $Root
    $m = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
    Get-ChildItem -LiteralPath $rootFull -Recurse -Force -File | ForEach-Object {
        $rel = $_.FullName.Substring($rootFull.Length + 1).Replace('\', '/')
        if ($ExcludeCache -and (Test-IsCache $rel)) { return }
        $m[$rel] = Get-FileSha256 $_.FullName
    }
    return $m
}

function Compare-Manifest($Expected, $Actual) {
    $missing = @(); $extra = @(); $diff = @()
    foreach ($k in $Expected.Keys) {
        if (-not $Actual.ContainsKey($k)) { $missing += $k }
        elseif ($Actual[$k] -ne $Expected[$k]) { $diff += $k }
    }
    foreach ($k in $Actual.Keys) { if (-not $Expected.ContainsKey($k)) { $extra += $k } }
    $ok = ($missing.Count -eq 0 -and $extra.Count -eq 0 -and $diff.Count -eq 0)
    $parts = @()
    if ($missing.Count) { $parts += ("отсутствуют: {0} (напр. {1})" -f $missing.Count, $missing[0]) }
    if ($extra.Count)   { $parts += ("лишние: {0} (напр. {1})" -f $extra.Count, $extra[0]) }
    if ($diff.Count)    { $parts += ("отличаются: {0} (напр. {1})" -f $diff.Count, $diff[0]) }
    return [pscustomobject]@{ Ok = $ok; Missing = $missing; Extra = $extra; Different = $diff; Summary = ($parts -join '; ') }
}

function ConvertTo-ManifestJson($Manifest) {
    $o = [ordered]@{}
    foreach ($k in ($Manifest.Keys | Sort-Object)) { $o[$k] = $Manifest[$k] }
    return ($o | ConvertTo-Json -Depth 3)
}
function ConvertFrom-ManifestJson([string]$Json) {
    $m = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
    $obj = $Json | ConvertFrom-Json
    foreach ($p in $obj.PSObject.Properties) { $m[$p.Name] = [string]$p.Value }
    return $m
}

function Write-Utf8File([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding $false))
}

function Copy-Tree([string]$Src, [string]$Dst, [switch]$ExcludeCache) {
    $rc = @($Src, $Dst, '/E', '/COPY:DAT', '/DCOPY:DAT', '/R:2', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
    if ($ExcludeCache) { $rc += @('/XD', '__pycache__', '/XF', '*.pyc', '*.pyo') }
    & robocopy @rc | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy завершился с кодом $LASTEXITCODE" }
    $global:LASTEXITCODE = 0
}

function Remove-Tree([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    try { Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop }
    catch {
        & cmd.exe /c "attrib -r -s -h `"$Path\*`" /s /d >nul 2>&1"
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
    }
}

# --- Определение запущенного Forge именно этой установки -------------------------------
# running: найден процесс из папки этой установки (python.exe из system\python и т.п.) или
#          cmd/python, запущенный по пути внутри неё.
# unknown: список процессов недоступен, либо есть python без читаемого пути, похожий на webui.
function Get-ForgeProcessState([string]$ForgeRoot) {
    $root = Get-FullPath $ForgeRoot
    try { $all = @(Get-CimInstance Win32_Process -ErrorAction Stop) }
    catch { return [pscustomobject]@{ Status = 'unknown'; Detail = "не удалось получить список процессов: $($_.Exception.Message)"; Hits = @() } }
    $skip = @{}
    $cur = [int]$PID
    while ($cur -and -not $skip.ContainsKey($cur)) {
        $skip[$cur] = $true
        $pp = $all | Where-Object { $_.ProcessId -eq $cur } | Select-Object -First 1
        if ($pp) { $cur = [int]$pp.ParentProcessId } else { break }
    }
    $hits = @(); $amb = @()
    foreach ($p in $all) {
        if ($skip.ContainsKey([int]$p.ProcessId)) { continue }
        $exe = $p.ExecutablePath; $cmd = $p.CommandLine
        $isPy = ($p.Name -match '^pythonw?(\d.*)?\.exe$')
        $isRunner = ($p.Name -match '^(cmd|pwsh|powershell)\.exe$')
        if ($exe -and $exe.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
            $hits += ("{0} (PID {1})" -f $p.Name, $p.ProcessId)
        } elseif (($isPy -or $isRunner) -and $cmd -and $cmd.IndexOf($root, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $hits += ("{0} (PID {1})" -f $p.Name, $p.ProcessId)
        } elseif ($isPy -and -not $exe -and $cmd -and ($cmd -match 'launch\.py|webui\.py|webui-user')) {
            $amb += ("{0} (PID {1})" -f $p.Name, $p.ProcessId)
        }
    }
    if ($hits.Count) { return [pscustomobject]@{ Status = 'running'; Detail = ($hits -join ', '); Hits = $hits } }
    if ($amb.Count)  { return [pscustomobject]@{ Status = 'unknown'; Detail = ('неоднозначные процессы: ' + ($amb -join ', ')); Hits = $amb } }
    return [pscustomobject]@{ Status = 'stopped'; Detail = ''; Hits = @() }
}

function Assert-ForgeStopped([string]$ForgeRoot) {
    $s = Get-ForgeProcessState $ForgeRoot
    if ($s.Status -eq 'running') { throw "Forge этой установки запущен ($($s.Detail)). Закройте Forge и повторите." }
    if ($s.Status -eq 'unknown') { throw "Не удалось уверенно определить, что Forge остановлен ($($s.Detail)). Операция отменена." }
}

# --- Контекст путей ----------------------------------------------------------------------
function Get-DeployContext([string]$ForgeRoot, [string]$DataRoot, [string[]]$ProtectedPath, [string]$ExtensionName) {
    $forge = Get-FullPath $ForgeRoot
    if (-not (Test-Path -LiteralPath $forge -PathType Container)) { throw "Папка Forge не найдена: $forge" }
    if (-not (Test-Path -LiteralPath (Join-Path $forge 'webui\launch.py'))) { throw "Папка не похожа на Forge (нет webui\launch.py): $forge" }
    $extRoot = Join-Path $forge 'webui\extensions'
    if (-not (Test-Path -LiteralPath $extRoot -PathType Container)) { throw "Нет папки webui\extensions в $forge" }
    $target = Join-Path $extRoot $ExtensionName
    if (-not (Test-Path -LiteralPath $target -PathType Container)) { throw "Установленное расширение не найдено: $target" }
    $item = Get-Item -LiteralPath $target -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Целевая папка является ссылкой/junction — отказ: $target" }
    if (-not $DataRoot) { throw 'Не указана рабочая папка DataRoot.' }
    $data = Get-FullPath $DataRoot
    if (Test-IsInside $data $extRoot) { throw "DataRoot не может находиться внутри webui\extensions (Forge загрузил бы копии как расширения): $data" }
    if ([IO.Path]::GetPathRoot($data) -ne [IO.Path]::GetPathRoot($target)) { throw "DataRoot должна быть на том же диске, что и Forge (нужна атомарная замена папкой): $data" }
    foreach ($pp in @($ProtectedPath | Where-Object { $_ })) {
        if ((Test-IsInside $data $pp) -or (Test-IsInside $target $pp)) { throw "Рабочая папка/цель пересекается с защищённой папкой: $pp" }
    }
    return [pscustomobject]@{ ForgeRoot = $forge; ExtRoot = $extRoot; Target = $target; DataRoot = $data
        BackupsDir = (Join-Path $data 'backups'); StagingDir = (Join-Path $data 'staging'); SwapDir = (Join-Path $data 'swap')
        LogFile = (Join-Path $data 'deploy-log.jsonl'); LockFile = (Join-Path $data '.lock') }
}

function Write-OpLog([string]$DataRoot, [hashtable]$Entry) {
    try {
        if (-not $DataRoot) { return }
        New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null
        $Entry['time'] = (Get-Date).ToString('s')
        $line = ($Entry | ConvertTo-Json -Compress)
        [IO.File]::AppendAllText((Join-Path $DataRoot 'deploy-log.jsonl'), $line + "`r`n", (New-Object Text.UTF8Encoding $false))
    } catch {}
}

function Get-InstalledVersion([string]$Target) {
    $f = Join-Path $Target '.deforum-deploy.json'
    if (Test-Path -LiteralPath $f) {
        try { $j = Get-Content -LiteralPath $f -Raw -Encoding UTF8 | ConvertFrom-Json; return "$($j.sha) (развёрнуто $($j.deployedAt))" } catch {}
    }
    if (Test-Path -LiteralPath (Join-Path $Target '.git')) {
        try { $s = @(Invoke-Git $Target @('-c', 'safe.directory=*', 'rev-parse', 'HEAD'))[0]; return "$s (из .git установленного расширения)" } catch {}
    }
    return 'неизвестно'
}

# --- Безопасная замена папки с откатом -----------------------------------------------------
# Переименовывает Target в SwapDir\previous, переименовывает NewDir в Target, проверяет по манифесту.
# При любой ошибке — возвращает прежнее состояние (из previous, а при его утрате — из BackupExt).
function Invoke-SafeReplace {
    param([string]$Target, [string]$NewDir, [string]$SwapDir, $ExpectedManifest, $PreManifest,
          [string]$BackupExt, [string]$FailAtStep, [switch]$IgnoreCacheOnVerify)
    $prev = Join-Path $SwapDir 'previous'
    New-Item -ItemType Directory -Path $SwapDir -Force | Out-Null
    try {
        Move-Item -LiteralPath $Target -Destination $prev -ErrorAction Stop
        if ($FailAtStep -eq 'AfterMoveOld') { throw 'Тестовая ошибка после удаления старой версии (AfterMoveOld).' }
        Move-Item -LiteralPath $NewDir -Destination $Target -ErrorAction Stop
        if ($FailAtStep -eq 'AfterMoveNew') { throw 'Тестовая ошибка после установки новой версии (AfterMoveNew).' }
        if ($FailAtStep -eq 'Verify') {
            $victim = Get-ChildItem -LiteralPath $Target -Recurse -File -Force | Select-Object -First 1
            Remove-Item -LiteralPath $victim.FullName -Force
        }
        $cmp = Compare-Manifest $ExpectedManifest (Get-DirManifest $Target -ExcludeCache:$IgnoreCacheOnVerify)
        if (-not $cmp.Ok) { throw "Проверка установленных файлов не пройдена: $($cmp.Summary)" }
        try { Remove-Tree $SwapDir } catch { Write-Warn "Не удалось удалить временную папку замены: $SwapDir" }
        return [pscustomobject]@{ Success = $true; RolledBack = $false; Intact = $false; Error = ''; Critical = $false }
    } catch {
        $err = $_.Exception.Message
        if ((Test-Path -LiteralPath $Target) -and -not (Test-Path -LiteralPath $prev)) {
            return [pscustomobject]@{ Success = $false; RolledBack = $false; Intact = $true; Error = $err; Critical = $false }
        }
        try {
            if (Test-Path -LiteralPath $Target) { Remove-Tree $Target }
            if (Test-Path -LiteralPath $prev) { Move-Item -LiteralPath $prev -Destination $Target -ErrorAction Stop }
            elseif ($BackupExt -and (Test-Path -LiteralPath $BackupExt)) { Copy-Tree $BackupExt $Target }
            else { throw 'нет ни previous, ни резервной копии' }
            $cmp = Compare-Manifest $PreManifest (Get-DirManifest $Target -ExcludeCache)
            if (-not $cmp.Ok) { throw "после отката состояние отличается: $($cmp.Summary)" }
            try { Remove-Tree $SwapDir } catch {}
            return [pscustomobject]@{ Success = $false; RolledBack = $true; Intact = $false; Error = $err; Critical = $false }
        } catch {
            return [pscustomobject]@{ Success = $false; RolledBack = $false; Intact = $false; Error = "$err; ОТКАТ НЕ УДАЛСЯ: $($_.Exception.Message). Оригинал: $prev"; Critical = $true }
        }
    }
}

function Enter-Lock([string]$LockFile) {
    New-Item -ItemType Directory -Path (Split-Path $LockFile) -Force | Out-Null
    try { return [IO.File]::Open($LockFile, 'CreateNew', 'Write', 'None') }
    catch { throw "Найден файл блокировки ($LockFile): другая операция выполняется или предыдущая завершилась аварийно. Если это так — удалите файл вручную." }
}
function Exit-Lock($Handle, [string]$LockFile) {
    try { if ($Handle) { $Handle.Dispose() }; Remove-Item -LiteralPath $LockFile -Force -ErrorAction SilentlyContinue } catch {}
}

function Get-BackupInfos([string]$BackupsDir) {
    $res = @()
    if (-not (Test-Path -LiteralPath $BackupsDir)) { return $res }
    foreach ($d in (Get-ChildItem -LiteralPath $BackupsDir -Directory | Sort-Object Name -Descending)) {
        $meta = Join-Path $d.FullName 'backup.json'
        if (-not (Test-Path -LiteralPath $meta)) { continue }
        try { $j = Get-Content -LiteralPath $meta -Raw -Encoding UTF8 | ConvertFrom-Json } catch { continue }
        $res += [pscustomobject]@{ Dir = $d.FullName; Name = $d.Name; Meta = $j }
    }
    return $res
}

function Test-BackupIntegrity([string]$BackupDir) {
    $ext = Join-Path $BackupDir 'extension'
    $mf = Join-Path $BackupDir 'manifest.json'
    if (-not (Test-Path -LiteralPath $ext) -or -not (Test-Path -LiteralPath $mf)) { return [pscustomobject]@{ Ok = $false; Summary = 'нет extension или manifest.json' } }
    $exp = ConvertFrom-ManifestJson (Get-Content -LiteralPath $mf -Raw -Encoding UTF8)
    return (Compare-Manifest $exp (Get-DirManifest $ext))
}
