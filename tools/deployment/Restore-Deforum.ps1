<#
.SYNOPSIS
  Восстанавливает расширение Deforum из последней корректной резервной копии, созданной Deploy.
.PARAMETER AssumeYes  Не спрашивать подтверждение (для автоматических проверок).
.PARAMETER FailAtStep ТОЛЬКО ДЛЯ ТЕСТОВ.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ForgeRoot,
    [Parameter(Mandatory = $true)][string]$DataRoot,
    [string[]]$ProtectedPath = @(),
    [string]$ExtensionName = 'sd-forge-deforum',
    [switch]$AssumeYes,
    [ValidateSet('', 'AfterMoveOld', 'AfterMoveNew', 'Verify')][string]$FailAtStep = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')
Initialize-Console

$exitCode = 1; $lock = $null; $ctx = $null; $chosen = $null
$id = (Get-Date).ToString('yyyyMMdd-HHmmss')
try {
    Write-Banner 'Restore: восстановление предыдущей версии Deforum'

    Write-Step '1/6' 'Проверка путей'
    $ctx = Get-DeployContext $ForgeRoot $DataRoot $ProtectedPath $ExtensionName
    Write-Info "Установка:     $($ctx.Target)"
    Write-Info "Рабочая папка: $($ctx.DataRoot)"
    if (-not (Test-Path -LiteralPath $ctx.DataRoot)) { New-Item -ItemType Directory -Path $ctx.DataRoot -Force | Out-Null }
    $lock = Enter-Lock $ctx.LockFile

    Write-Step '2/6' 'Проверка, что Forge остановлен'
    Assert-ForgeStopped $ctx.ForgeRoot
    Write-Ok 'Процессы этой установки Forge не найдены'

    Write-Step '3/6' 'Поиск и проверка резервной копии'
    $cands = @(Get-BackupInfos $ctx.BackupsDir | Where-Object { $_.Meta.kind -eq 'pre-deploy' -and $_.Meta.complete })
    if ($cands.Count -eq 0) {
        $exitCode = 2
        throw 'Резервных копий Deploy не найдено — восстанавливать нечего. Установка не изменена. (Оригинальная резервная копия проекта этим инструментом не используется.)'
    }
    foreach ($c in $cands) {
        Write-Info "Проверка целостности: $($c.Name)"
        $chk = Test-BackupIntegrity $c.Dir
        if ($chk.Ok) { $chosen = $c; break }
        Write-Warn "повреждена, пропускаю: $($chk.Summary)"
    }
    if (-not $chosen) { $exitCode = 2; throw 'Все найденные резервные копии повреждены. Установка не изменена.' }
    Write-Ok "Выбрана резервная копия: $($chosen.Name)"
    Write-Info "Создана:                  $($chosen.Meta.createdAt)"
    Write-Info "Версия в копии:           $($chosen.Meta.previousVersion)"
    Write-Info "Сейчас установлено:       $(Get-InstalledVersion $ctx.Target)"

    Write-Step '4/6' 'Подтверждение'
    if (-not $AssumeYes) {
        $ans = Read-Host '    Заменить установленное расширение версией из копии? Введите YES (или ДА) для продолжения'
        if ($ans.Trim() -notin @('YES', 'yes', 'Yes', 'y', 'Y', 'ДА', 'да', 'Да', 'д', 'Д')) { throw 'Восстановление отменено пользователем. Установка не изменена.' }
    } else { Write-Info 'Подтверждение пропущено (-AssumeYes).' }

    Write-Step '5/6' 'Восстановление'
    if (Test-Path -LiteralPath $ctx.StagingDir) { Remove-Tree $ctx.StagingDir }
    if ((Test-Path -LiteralPath $ctx.SwapDir) -and (Get-ChildItem -LiteralPath $ctx.SwapDir -Force | Select-Object -First 1)) {
        throw "В $($ctx.SwapDir) остались данные от прерванной операции. Проверьте вручную."
    }
    $expected = ConvertFrom-ManifestJson (Get-Content -LiteralPath (Join-Path $chosen.Dir 'manifest.json') -Raw -Encoding UTF8)
    $stageExt = Join-Path (Join-Path $ctx.StagingDir "restore-$id") 'ext'
    Copy-Tree (Join-Path $chosen.Dir 'extension') $stageExt
    $cmp = Compare-Manifest $expected (Get-DirManifest $stageExt)
    if (-not $cmp.Ok) { throw "Подготовленная копия не совпала с манифестом: $($cmp.Summary)" }
    $preManifest = Get-DirManifest $ctx.Target -ExcludeCache
    $r = Invoke-SafeReplace -Target $ctx.Target -NewDir $stageExt -SwapDir (Join-Path $ctx.SwapDir $id) -ExpectedManifest $expected `
            -PreManifest $preManifest -BackupExt '' -FailAtStep $FailAtStep
    if (-not $r.Success) {
        if ($r.Critical) { $exitCode = 3; throw "КРИТИЧНО: $($r.Error)" }
        if ($r.RolledBack) { $exitCode = 2; throw "Восстановление не удалось, состояние до операции возвращено. Причина: $($r.Error)" }
        throw "Восстановление не выполнено, установка не тронута. Причина: $($r.Error)"
    }

    Write-Step '6/6' 'Проверка результата'
    Write-Ok "Установленные файлы ($($expected.Count)) совпадают с резервной копией (SHA-256)"
    Remove-Tree $ctx.StagingDir
    Write-OpLog $ctx.DataRoot @{ operation = 'restore'; result = 'success'; backup = $chosen.Dir; restoredVersion = "$($chosen.Meta.previousVersion)" }
    Write-Banner 'ГОТОВО: прежняя версия восстановлена'
    Write-Info "Источник: $($chosen.Dir)"
    Write-Info 'Запустите Forge вручную.'
    $exitCode = 0
} catch {
    $msg = $_.Exception.Message
    Write-Host ''
    Write-Err $msg
    if ($exitCode -eq 1) { Write-Info 'Установленное расширение не изменено.' }
    if ($exitCode -eq 3) { Write-Host '    Требуется ручное вмешательство!' -ForegroundColor Red }
    $dr = ''; if ($ctx) { $dr = $ctx.DataRoot }
    Write-OpLog $dr @{ operation = 'restore'; result = $(if ($exitCode -eq 3) { 'CRITICAL' } else { 'refused-or-failed' }); error = $msg }
} finally {
    if ($lock -and $ctx) { Exit-Lock $lock $ctx.LockFile }
}
exit $exitCode
