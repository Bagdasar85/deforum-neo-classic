<#
.SYNOPSIS
  Автопроверки инструментов Deploy/Restore на ВРЕМЕННОЙ структуре каталогов (реальная установка не затрагивается).
  Исходники: git clone --local указанного репозитория.
#>
[CmdletBinding()]
param([string]$SourceRepo, [string]$Sandbox = (Join-Path $env:TEMP ("deforum-deploy-test-" + (Get-Date).ToString('yyyyMMdd-HHmmss'))), [switch]$Keep)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DeploymentCommon.ps1')
Initialize-Console
if (-not $SourceRepo) { $SourceRepo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent }
$deploy = Join-Path $PSScriptRoot 'Deploy-Deforum.ps1'
$restore = Join-Path $PSScriptRoot 'Restore-Deforum.ps1'
$results = New-Object System.Collections.ArrayList
function Check([string]$Name, [bool]$Cond, [string]$Detail = '') {
    [void]$results.Add([pscustomobject]@{ Name = $Name; Pass = $Cond; Detail = $Detail })
    $c = if ($Cond) { 'Green' } else { 'Red' }
    Write-Host ("  [{0}] {1} {2}" -f $(if ($Cond) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $c
}
function Run-Tool([string]$Script, [string[]]$ToolArgs, [string]$StdIn = $null) {
    $ErrorActionPreference = 'Continue'
    if ($StdIn) { $o = $StdIn | & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Script @ToolArgs 2>&1 }
    else { $o = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Script @ToolArgs 2>&1 }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = (($o | ForEach-Object { "$_" }) -join "`n") }
}
function New-Sandbox {
    param([string]$Name)
    $root = Join-Path $Sandbox $Name
    $forge = Join-Path $root 'Forge'; $ext = Join-Path $forge 'webui\extensions\sd-forge-deforum'
    New-Item -ItemType Directory -Force -Path (Join-Path $forge 'webui\extensions'), $ext, (Join-Path $ext 'scripts'), (Join-Path $ext '.git'), (Join-Path $ext '__pycache__'), (Join-Path $ext 'deforum\ui') | Out-Null
    Set-Content (Join-Path $forge 'webui\launch.py') '# fake' 
    Set-Content (Join-Path $ext 'scripts\old_removed_file.py') 'stale'
    Set-Content (Join-Path $ext 'scripts\deforum.py') 'old version'
    Set-Content (Join-Path $ext '.git\HEAD') 'ref: refs/heads/old'
    Set-Content (Join-Path $ext 'deforum\ui\note.txt') 'local runtime note'
    Set-Content (Join-Path $ext '__pycache__\x.pyc') 'cache'
    $orig = Join-Path $root 'Original Backup'
    New-Item -ItemType Directory -Force -Path $orig | Out-Null
    Set-Content (Join-Path $orig 'a.txt') 'original'
    $repo = Join-Path $root 'repo'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    & git clone --no-hardlinks --quiet $SourceRepo $repo 2>&1 | Out-Null
    $ErrorActionPreference = $old
    return [pscustomobject]@{ Root = $root; Forge = $forge; Ext = $ext; Repo = $repo; Orig = $orig; Data = (Join-Path $root 'Data') }
}
function Base-Args($s) { return @('-SourceRepo', $s.Repo, '-ForgeRoot', $s.Forge, '-DataRoot', $s.Data, '-ProtectedPath', $s.Orig) }
function Base-Restore($s) { return @('-ForgeRoot', $s.Forge, '-DataRoot', $s.Data, '-ProtectedPath', $s.Orig) }
function Snap($p) { Get-DirManifest $p -ExcludeCache }
function Same($a, $b) { (Compare-Manifest $a $b).Ok }

New-Item -ItemType Directory -Force -Path $Sandbox | Out-Null
Write-Banner "Проверки на временной структуре: $Sandbox"

# 1. успешный Deploy + устаревшие файлы + ничего лишнего + окончания строк
Write-Host "`n[1] Deploy / Restore / устаревшие файлы"
$s = New-Sandbox 't1'; $origSnap = Snap $s.Orig; $before = Snap $s.Ext
$r = Run-Tool $deploy (Base-Args $s)
Check 'Deploy: код 0' ($r.Code -eq 0) "code=$($r.Code)"
$sha = @(Invoke-Git $s.Repo @('rev-parse', 'HEAD'))[0]
Check 'Устаревший файл удалён' (-not (Test-Path (Join-Path $s.Ext 'scripts\old_removed_file.py')))
Check 'Старый .git/deforum/__pycache__ удалены' (-not (Test-Path (Join-Path $s.Ext '.git')) -and -not (Test-Path (Join-Path $s.Ext 'deforum')) -and -not (Test-Path (Join-Path $s.Ext '__pycache__')))
Check 'Исключены tests/.github/.vscode/tools/.git' (-not (Test-Path (Join-Path $s.Ext 'tests')) -and -not (Test-Path (Join-Path $s.Ext '.github')) -and -not (Test-Path (Join-Path $s.Ext '.vscode')) -and -not (Test-Path (Join-Path $s.Ext 'tools')) -and -not (Test-Path (Join-Path $s.Ext '.git')))
$ji = Get-Content (Join-Path $s.Ext '.deforum-deploy.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Check 'SHA записан в .deforum-deploy.json' ($ji.sha -eq $sha) $sha
$okBlobs = $true
foreach ($f in @('install.py', 'scripts/deforum.py', 'style.css', 'README.md')) {
    $h = @(& git -C $s.Repo -c core.autocrlf=false hash-object --no-filters (Join-Path $s.Ext $f))[0]
    $b = @(& git -C $s.Repo rev-parse "HEAD:$f")[0]
    if ($h -ne $b) { $okBlobs = $false }
}
Check 'Файлы побайтово = Git blob (при autocrlf=true в clone)' $okBlobs
$bytes = [IO.File]::ReadAllBytes((Join-Path $s.Ext 'scripts\deforum.py'))
Check 'scripts/deforum.py без CR (как в индексе Git; в clone рабочая копия CRLF)' ([Array]::IndexOf($bytes, [byte]13) -lt 0)
Check 'Лог операции записан' ((Get-Content (Join-Path $s.Data 'deploy-log.jsonl') -Raw -Encoding UTF8) -match '"result":\s*"success"')
$afterFirst = Snap $s.Ext
Check 'Каталог extensions без лишних папок' (@(Get-ChildItem (Join-Path $s.Forge 'webui\extensions') -Directory).Count -eq 1)
$r2 = Run-Tool $deploy (Base-Args $s)
Check 'Повторный Deploy (повторяемость): код 0' ($r2.Code -eq 0) "code=$($r2.Code)"
Check 'Две резервные копии' (@(Get-ChildItem (Join-Path $s.Data 'backups') -Directory).Count -eq 2)
# restore: подтверждение 'n' -> отказ
$afterDeploy = Snap $s.Ext
$rn = Run-Tool $restore (Base-Restore $s) 'n'
Check 'Restore: отказ при ответе "n"' ($rn.Code -eq 1 -and (Same $afterDeploy (Snap $s.Ext)))
# restore последней копии (второй Deploy): состояние = результат первого Deploy
$rr = Run-Tool $restore ((Base-Restore $s) + '-AssumeYes')
Check 'Restore: код 0' ($rr.Code -eq 0) "code=$($rr.Code)"
Check 'Restore: состояние = состояние после 1-го Deploy (до 2-го)' (Same $afterFirst (Snap $s.Ext))
# восстановить первую копию вручную: удалить вторую -> Restore вернёт исходное
$bk = Get-ChildItem (Join-Path $s.Data 'backups') -Directory | Sort-Object Name -Descending | Select-Object -First 1
Remove-Item $bk.FullName -Recurse -Force
$rr2 = Run-Tool $restore ((Base-Restore $s) + '-AssumeYes')
Check 'Restore исходной установки: состояние = до первого Deploy (без кэшей)' ($rr2.Code -eq 0 -and (Same $before (Snap $s.Ext))) "code=$($rr2.Code)"
Check 'Защищённая копия не изменена' (Same $origSnap (Snap $s.Orig))

# 2. неправильные пути
Write-Host "`n[2] Отказ при неправильных путях"
$s = New-Sandbox 't2'; $before = Snap $s.Ext
$a = @('-SourceRepo', $s.Repo, '-ForgeRoot', (Join-Path $s.Root 'NoSuchForge'), '-DataRoot', $s.Data)
Check 'Несуществующий Forge' ((Run-Tool $deploy $a).Code -eq 1)
$a = @('-SourceRepo', (Join-Path $s.Root 'NoSuchRepo'), '-ForgeRoot', $s.Forge, '-DataRoot', $s.Data)
Check 'Несуществующий репозиторий' ((Run-Tool $deploy $a).Code -eq 1)
$a = @('-SourceRepo', $s.Repo, '-ForgeRoot', $s.Forge, '-DataRoot', (Join-Path $s.Forge 'webui\extensions\data'))
Check 'DataRoot внутри webui\extensions' ((Run-Tool $deploy $a).Code -eq 1 -and -not (Test-Path (Join-Path $s.Forge 'webui\extensions\data')))
$a = @('-SourceRepo', $s.Repo, '-ForgeRoot', $s.Forge, '-DataRoot', (Join-Path $s.Orig 'data'), '-ProtectedPath', $s.Orig)
Check 'DataRoot внутри защищённой папки' ((Run-Tool $deploy $a).Code -eq 1 -and -not (Test-Path (Join-Path $s.Orig 'data')))
$a = @('-SourceRepo', $s.Repo, '-ForgeRoot', $s.Orig, '-DataRoot', $s.Data)
Check 'Папка не похожа на Forge' ((Run-Tool $deploy $a).Code -eq 1)
Check 'Restore: нет резервных копий -> код 2, установка цела' (((Run-Tool $restore ((Base-Restore $s) + '-AssumeYes')).Code -eq 2) -and (Same $before (Snap $s.Ext)))
Check 'Установка не тронута' (Same $before (Snap $s.Ext))

# 3. незакоммиченные изменения
Write-Host "`n[3] Отказ при незакоммиченных изменениях"
$s = New-Sandbox 't3'; $before = Snap $s.Ext
Set-Content (Join-Path $s.Repo 'untracked_new.txt') 'x'
Check 'Untracked-файл -> отказ' ((Run-Tool $deploy (Base-Args $s)).Code -eq 1 -and (Same $before (Snap $s.Ext)))
Remove-Item (Join-Path $s.Repo 'untracked_new.txt')
Add-Content (Join-Path $s.Repo 'LICENSE') 'edit'
Check 'Изменённый tracked-файл -> отказ' ((Run-Tool $deploy (Base-Args $s)).Code -eq 1 -and (Same $before (Snap $s.Ext)))

# 4. работающий Forge
Write-Host "`n[4] Отказ при работающем Forge"
$s = New-Sandbox 't4'; $before = Snap $s.Ext
$fakePy = Join-Path $s.Forge 'system\python'
New-Item -ItemType Directory -Force -Path $fakePy | Out-Null
Copy-Item (Join-Path $env:SystemRoot 'System32\ping.exe') (Join-Path $fakePy 'python.exe')
$proc = Start-Process -FilePath (Join-Path $fakePy 'python.exe') -ArgumentList '-n', '120', '127.0.0.1' -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 2
try {
    $rd = Run-Tool $deploy (Base-Args $s)
    Check 'Deploy при работающем Forge -> отказ' ($rd.Code -eq 1 -and (Same $before (Snap $s.Ext)))
    Check 'Restore при работающем Forge -> отказ' ((Run-Tool $restore ((Base-Restore $s) + '-AssumeYes')).Code -eq 1)
} finally { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 500 }
Check 'После остановки процесса Deploy проходит' ((Run-Tool $deploy (Base-Args $s)).Code -eq 0)

# 5. искусственные ошибки замены
Write-Host "`n[5] Откат при ошибке замены"
foreach ($step in @('AfterMoveOld', 'AfterMoveNew', 'Verify')) {
    $s = New-Sandbox "t5_$step"; $before = Snap $s.Ext
    $rf = Run-Tool $deploy ((Base-Args $s) + @('-FailAtStep', $step))
    Check "FailAtStep=$step : код 2 (откат)" ($rf.Code -eq 2) "code=$($rf.Code)"
    Check "FailAtStep=$step : прежняя версия восстановлена побайтово" (Same $before (Snap $s.Ext))
    Check "FailAtStep=$step : нет мусора в extensions" (@(Get-ChildItem (Join-Path $s.Forge 'webui\extensions') -Directory).Count -eq 1)
}
# ошибка Restore
$s = New-Sandbox 't5r'; [void](Run-Tool $deploy (Base-Args $s)); $dep = Snap $s.Ext
$rf = Run-Tool $restore ((Base-Restore $s) + @('-AssumeYes', '-FailAtStep', 'AfterMoveNew'))
Check 'Restore с ошибкой: откат к состоянию до Restore' ($rf.Code -eq 2 -and (Same $dep (Snap $s.Ext)))
# повреждённая резервная копия
$bk = Get-ChildItem (Join-Path $s.Data 'backups') -Directory | Select-Object -First 1
Add-Content (Join-Path $bk.FullName 'extension\scripts\deforum.py') 'corrupt'
$rc = Run-Tool $restore ((Base-Restore $s) + '-AssumeYes')
Check 'Restore: повреждённая копия отвергнута' ($rc.Code -eq 2 -and (Same $dep (Snap $s.Ext)))

Write-Host ''
$fail = @($results | Where-Object { -not $_.Pass })
Write-Banner ("ИТОГ: {0} проверок, успешно {1}, провалено {2}" -f $results.Count, ($results.Count - $fail.Count), $fail.Count)
if (-not $Keep) { try { Remove-Tree $Sandbox } catch { Write-Warn "Не удалось удалить $Sandbox" } }
if ($fail.Count) { exit 1 } else { exit 0 }
