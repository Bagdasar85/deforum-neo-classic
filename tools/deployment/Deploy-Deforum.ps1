<#
.SYNOPSIS
  Разворачивает закоммиченную версию Deforum Neo Classic из Git-репозитория в установку Forge Neo.
.DESCRIPTION
  Подготовка во временной папке -> проверка -> резервная копия -> замена папкой -> проверка -> запись SHA.
  При ошибке после начала замены прежняя версия восстанавливается автоматически.
  Forge не запускается и не останавливается.
.PARAMETER SourceRepo  Git-репозиторий исходников (по умолчанию — репозиторий, в котором лежит этот скрипт).
.PARAMETER ForgeRoot   Корень установки Forge Neo (где run.bat и папка webui).
.PARAMETER DataRoot    Рабочая папка (резервные копии, staging, журнал). Вне webui\extensions, на том же диске, что Forge.
.PARAMETER ProtectedPath  Папки, в которые инструмент ни при каких условиях не пишет (например, оригинальная резервная копия).
.PARAMETER FailAtStep  ТОЛЬКО ДЛЯ ТЕСТОВ: искусственная ошибка (AfterMoveOld | AfterMoveNew | Verify).
#>
[CmdletBinding()]
param(
    [string]$SourceRepo,
    [Parameter(Mandatory = $true)][string]$ForgeRoot,
    [Parameter(Mandatory = $true)][string]$DataRoot,
    [string[]]$ProtectedPath = @(),
    [string]$ExtensionName = 'sd-forge-deforum',
    [ValidateSet('', 'AfterMoveOld', 'AfterMoveNew', 'Verify')][string]$FailAtStep = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')
Initialize-Console
if (-not $SourceRepo) { $SourceRepo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent }

$exitCode = 1; $lock = $null; $ctx = $null; $sha = ''; $backupDir = ''; $replaceStarted = $false
$id = (Get-Date).ToString('yyyyMMdd-HHmmss')
try {
    Write-Banner 'Deploy: Deforum Neo Classic -> Forge'

    Write-Step '1/9' 'Проверка исходной и целевой папок'
    $src = Get-FullPath $SourceRepo
    if (-not (Test-Path -LiteralPath (Join-Path $src '.git'))) { throw "Исходная папка не является Git-репозиторием: $src" }
    foreach ($req in @('install.py', 'preload.py', 'scripts\deforum.py')) {
        if (-not (Test-Path -LiteralPath (Join-Path $src $req))) { throw "В исходниках нет обязательного файла: $req" }
    }
    $ctx = Get-DeployContext $ForgeRoot $DataRoot $ProtectedPath $ExtensionName
    if ((Test-IsInside $ctx.DataRoot $src) -or (Test-IsInside $src $ctx.DataRoot)) { throw 'DataRoot и репозиторий исходников не должны вложены друг в друга.' }
    Write-Info "Исходники:  $src"
    Write-Info "Установка:  $($ctx.Target)"
    Write-Info "Рабочая папка: $($ctx.DataRoot)"
    $lock = Enter-Lock $ctx.LockFile

    Write-Step '2/9' 'Проверка, что Forge остановлен'
    Assert-ForgeStopped $ctx.ForgeRoot
    Write-Ok 'Процессы этой установки Forge не найдены'

    Write-Step '3/9' 'Проверка Git (версия и чистота дерева)'
    $branch = @(Invoke-Git $src @('rev-parse', '--abbrev-ref', 'HEAD'))[0]
    $sha = @(Invoke-Git $src @('rev-parse', 'HEAD'))[0]
    $dirty = @(Invoke-Git $src @('status', '--porcelain', '--untracked-files=all'))
    Write-Info "Ветка: $branch"
    Write-Info "SHA:   $sha"
    if ($dirty.Count -gt 0) { throw "В рабочем дереве есть незакоммиченные изменения ($($dirty.Count) шт., напр. '$($dirty[0])'). Развёртывается только закоммиченная версия." }
    Write-Ok 'Рабочее дерево чистое'
    $installedBefore = Get-InstalledVersion $ctx.Target
    Write-Info "Сейчас установлено: $installedBefore"

    Write-Step '4/9' 'Подготовка новой версии (staging)'
    New-Item -ItemType Directory -Path $ctx.DataRoot -Force | Out-Null
    if (Test-Path -LiteralPath $ctx.StagingDir) { Remove-Tree $ctx.StagingDir }
    if ((Test-Path -LiteralPath $ctx.SwapDir) -and (Get-ChildItem -LiteralPath $ctx.SwapDir -Force | Select-Object -First 1)) {
        throw "В $($ctx.SwapDir) остались данные от прерванной операции — там может лежать единственная копия прежней версии. Проверьте вручную."
    }
    $stage = Join-Path $ctx.StagingDir $id
    $stageExt = Join-Path $stage 'ext'
    New-Item -ItemType Directory -Path $stageExt -Force | Out-Null
    $tar = Join-Path $stage 'src.tar'
    Invoke-Git $src @('-c', 'core.autocrlf=false', 'archive', '--format=tar', '-o', $tar, 'HEAD') | Out-Null
    $tarExe = Join-Path $env:SystemRoot 'System32\tar.exe'
    if (-not (Test-Path $tarExe)) { $tarExe = 'tar' }
    & $tarExe -xf $tar -C $stageExt
    if ($LASTEXITCODE -ne 0) { throw "tar завершился с кодом $LASTEXITCODE" }
    Remove-Item -LiteralPath $tar -Force
    Write-Info 'Файлы взяты из Git-коммита (git archive, без autocrlf): байты = содержимое Git, окончания строк не зависят от настроек Windows.'

    Write-Step '5/9' 'Исключение dev-материалов и проверка полноты'
    $removed = 0
    Get-ChildItem -LiteralPath $stageExt -Recurse -Force -File | ForEach-Object {
        $rel = $_.FullName.Substring($stageExt.Length + 1)
        if (Test-Excluded $rel) { Remove-Item -LiteralPath $_.FullName -Force; $removed++ }
    }
    Get-ChildItem -LiteralPath $stageExt -Recurse -Force -Directory | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object {
        if (-not (Get-ChildItem -LiteralPath $_.FullName -Force | Select-Object -First 1)) { Remove-Item -LiteralPath $_.FullName -Force }
    }
    $expected = @{}
    $tree = (& git -C $src -c core.quotepath=false ls-tree -r -z HEAD) -join ''
    foreach ($e in ($tree -split "`0")) {
        if (-not $e) { continue }
        $tab = $e.IndexOf("`t"); $blobId = $e.Substring(0, $tab).Split(' ')[2]; $f = $e.Substring($tab + 1)
        if (-not (Test-Excluded $f)) { $expected[$f.ToLowerInvariant()] = $blobId }
    }
    $stageManifest = Get-DirManifest $stageExt
    $missing = @($expected.Keys | Where-Object { -not $stageManifest.ContainsKey($_) })
    $extra = @($stageManifest.Keys | Where-Object { -not $expected.ContainsKey($_.ToLowerInvariant()) })
    if ($missing.Count -or $extra.Count) { throw "Staging неполный: отсутствует $($missing.Count), лишних $($extra.Count)" }
    # побайтовое соответствие каждого файла blob-объекту Git
    $names = @($stageManifest.Keys | Sort-Object)
    $got = @()
    for ($o = 0; $o -lt $names.Count; $o += 40) {
        $batch = @($names[$o..([Math]::Min($o + 39, $names.Count - 1))])
        $got += @(Invoke-Git $stageExt (@('hash-object', '--no-filters', '--') + $batch))
    }
    if ($got.Count -ne $names.Count) { throw "hash-object вернул $($got.Count) значений для $($names.Count) файлов" }
    for ($i = 0; $i -lt $names.Count; $i++) {
        if ($got[$i] -ne $expected[$names[$i].ToLowerInvariant()]) { throw "Файл не совпадает с Git-blob: $($names[$i])" }
    }
    foreach ($req in @('install.py', 'preload.py', 'style.css', 'requirements.txt', 'scripts/deforum.py', 'scripts/deforum_helpers/forge_memory_compat.py')) {
        if (-not $stageManifest.ContainsKey($req)) { throw "В подготовленной версии нет обязательного файла: $req" }
    }
    if (-not ($stageManifest.Keys | Where-Object { $_ -like 'javascript/*' })) { throw 'В подготовленной версии нет javascript/*' }
    $info = [ordered]@{ sha = $sha; branch = $branch; deployedAt = (Get-Date).ToString('s'); tool = 'tools/deployment/Deploy-Deforum.ps1' }
    Write-Utf8File (Join-Path $stageExt '.deforum-deploy.json') ($info | ConvertTo-Json)
    $stageManifest = Get-DirManifest $stageExt
    Write-Ok "Подготовлено файлов: $($stageManifest.Count), исключено dev-файлов: $removed"

    Write-Step '6/9' 'Резервная копия текущего расширения'
    $short = $sha.Substring(0, 7)
    $backupDir = Join-Path $ctx.BackupsDir "${id}_pre-deploy_$short"
    $backupExt = Join-Path $backupDir 'extension'
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
    $preManifest = Get-DirManifest $ctx.Target -ExcludeCache
    Copy-Tree $ctx.Target $backupExt -ExcludeCache
    $bm = Get-DirManifest $backupExt
    $cmp = Compare-Manifest $preManifest $bm
    if (-not $cmp.Ok) { throw "Резервная копия не совпадает с установленной версией: $($cmp.Summary)" }
    Write-Utf8File (Join-Path $backupDir 'manifest.json') (ConvertTo-ManifestJson $bm)
    $meta = [ordered]@{ kind = 'pre-deploy'; createdAt = (Get-Date).ToString('s'); previousVersion = $installedBefore
                        deployingSha = $sha; fileCount = $bm.Count; complete = $true }
    Write-Utf8File (Join-Path $backupDir 'backup.json') ($meta | ConvertTo-Json)
    Write-Ok "Резервная копия проверена ($($bm.Count) файлов, кэши __pycache__ не копируются)"
    Write-Info "Папка резервной копии: $backupDir"

    Write-Step '7/9' 'Замена установленной версии'
    $replaceStarted = $true
    $swap = Join-Path $ctx.SwapDir $id
    $r = Invoke-SafeReplace -Target $ctx.Target -NewDir $stageExt -SwapDir $swap -ExpectedManifest $stageManifest `
            -PreManifest $preManifest -BackupExt $backupExt -FailAtStep $FailAtStep
    if (-not $r.Success) {
        if ($r.Critical) { $exitCode = 3; throw "КРИТИЧНО: $($r.Error)" }
        if ($r.RolledBack) { $exitCode = 2; throw "Замена не удалась, прежняя версия восстановлена и проверена. Причина: $($r.Error)" }
        throw "Замена не выполнена, установка не тронута. Причина: $($r.Error)"
    }

    Write-Step '8/9' 'Проверка установленных файлов'
    Write-Ok "Все $($stageManifest.Count) файлов установленной версии совпадают с подготовленными (SHA-256), лишних файлов нет"

    Write-Step '9/9' 'Запись результата'
    Remove-Tree $ctx.StagingDir
    Write-OpLog $ctx.DataRoot @{ operation = 'deploy'; result = 'success'; sha = $sha; branch = $branch; backup = $backupDir; files = $stageManifest.Count }
    Write-Banner 'ГОТОВО: развёртывание выполнено'
    Write-Info "Установлена версия: $sha ($branch)"
    Write-Info "Резервная копия:    $backupDir"
    Write-Info 'Запустите Forge вручную.'
    $exitCode = 0
} catch {
    $msg = $_.Exception.Message
    if ($exitCode -eq 1 -and $replaceStarted) { }
    Write-Host ''
    Write-Err $msg
    if ($exitCode -eq 1) { Write-Info 'Установленное расширение не изменено.' }
    if ($exitCode -eq 3) { Write-Host '    Требуется ручное вмешательство!' -ForegroundColor Red }
    if ($backupDir) { Write-Info "Резервная копия (если создана): $backupDir" }
    $dr = ''; if ($ctx) { $dr = $ctx.DataRoot }   # без проверенного контекста журнал не пишем (DataRoot может быть недопустимой)
    Write-OpLog $dr @{ operation = 'deploy'; result = $(if ($exitCode -eq 2) { 'failed-rolled-back' } elseif ($exitCode -eq 3) { 'CRITICAL' } else { 'refused-or-failed' }); sha = $sha; error = $msg; backup = $backupDir }
} finally {
    if ($lock -and $ctx) { Exit-Lock $lock $ctx.LockFile }
}
exit $exitCode
