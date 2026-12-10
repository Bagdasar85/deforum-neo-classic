<#
.SYNOPSIS
  Start / stop / inspect a headless Forge Neo (portable Windows install) for Deforum generation benchmarks.

.DESCRIPTION
  Reproduces the verified manual procedure: cd ForgeRoot -> environment.bat passive -> cd webui ->
  COMMANDLINE_ARGS -> webui.bat, started through PowerShell Start-Process with redirected stdout/stderr.
  A temporary CRLF BAT is generated per launch (nothing is hard-coded to one machine).
  The launcher never edits config.json, models or Forge Core, and only stops the process tree it started.

  Start :  .\launch_forge.ps1 -ForgeRoot "<forge root>" -Port 7869
  Status:  .\launch_forge.ps1 -Action Status -Port 7869
  Stop  :  .\launch_forge.ps1 -Action Stop -Port 7869

  Exit codes: 0 ok, 1 failure/timeout, 2 preflight problem or conflict, 3 already running (owned, not started again).
  Stop is a forced process-tree kill (taskkill /T /F), not a graceful cancellation.
#>
[CmdletBinding()]
param(
    [ValidateSet('Start', 'Stop', 'Status')][string]$Action = 'Start',
    [string]$ForgeRoot,
    [ValidateRange(1, 65535)][int]$Port = 7869,
    [int]$TimeoutSec = 180,
    # Where PID record, generated BAT and logs live. Default: per-user, outside the repository.
    [string]$StateDir
)

$ErrorActionPreference = 'Stop'
if (-not $StateDir) { $StateDir = Join-Path $env:LOCALAPPDATA 'deforum-neo-classic-forge-launcher' }
$StateDir = [System.IO.Path]::GetFullPath($StateDir)
$Tag = "port$Port"
$RecordPath = Join-Path $StateDir "$Tag.json"
$BatPath = Join-Path $StateDir "$Tag.launch.bat"
$OutLog = Join-Path $StateDir "$Tag.out.log"
$ErrLog = Join-Path $StateDir "$Tag.err.log"
$Base = "http://127.0.0.1:$Port"
$Flags = "--cuda-malloc --cuda-stream --fast-fp16 --api --deforum-api --api-server-stop --nowebui --server-name 127.0.0.1 --port $Port --skip-install"

function Fail([string]$msg, [int]$code = 1) { Write-Host "ERROR: $msg"; exit $code }

function Get-OwnedProcess($rec) {
    # Returns the live process only if PID *and* start time match the record (guards against PID reuse).
    $p = Get-Process -Id $rec.Pid -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    try { $t = $p.StartTime.ToUniversalTime().Ticks } catch { return $null }
    if ($t -ne [int64]$rec.StartTicks) { return $null }
    return $p
}

function Get-Descendants([int]$rootPid) {
    $all = Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId
    $found = New-Object System.Collections.Generic.List[int]
    $queue = New-Object System.Collections.Generic.Queue[int]
    $queue.Enqueue($rootPid)
    while ($queue.Count) {
        $cur = $queue.Dequeue()
        foreach ($c in ($all | Where-Object { $_.ParentProcessId -eq $cur })) {
            if (-not $found.Contains([int]$c.ProcessId)) { $found.Add([int]$c.ProcessId); $queue.Enqueue([int]$c.ProcessId) }
        }
    }
    return , $found.ToArray()
}

function Test-PortListening([int]$p) {
    $l = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    return [bool]($l | Where-Object { $_.Port -eq $p })
}

function Get-Http([string]$path) {
    try { return [int](Invoke-WebRequest -Uri "$Base$path" -UseBasicParsing -TimeoutSec 5).StatusCode } catch {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode } else { return 0 }
    }
}

function Read-Record { if (Test-Path $RecordPath) { return Get-Content $RecordPath -Raw | ConvertFrom-Json } else { return $null } }

function Stop-Owned($rec) {
    $p = Get-OwnedProcess $rec
    if (-not $p) {
        Write-Host "Recorded process (PID $($rec.Pid)) is not running or the PID was reused; nothing killed."
        $kids = @()
    } else {
        $kids = Get-Descendants $p.Id
        & taskkill.exe /PID $p.Id /T /F | Out-Null
        $deadline = (Get-Date).AddSeconds(20)
        while ((Get-Date) -lt $deadline -and ((Get-Process -Id $p.Id -ErrorAction SilentlyContinue) -or ($kids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue }))) { Start-Sleep -Milliseconds 300 }
    }
    $left = @($kids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    # Port release may lag a moment after the process dies.
    $deadline = (Get-Date).AddSeconds(15)
    while ((Test-PortListening $rec.Port) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 300 }
    $portFree = -not (Test-PortListening $rec.Port)
    Remove-Item $RecordPath -ErrorAction SilentlyContinue
    Remove-Item $BatPath -ErrorAction SilentlyContinue
    Write-Host ("Stopped owned tree. Descendants still alive: {0}. Port {1} free: {2}." -f $left.Count, $rec.Port, $portFree)
    return ($left.Count -eq 0 -and $portFree)
}

# ---------------------------------------------------------------- Status / Stop
if ($Action -eq 'Status') {
    $rec = Read-Record
    if (-not $rec) { Write-Host "No launcher record for port $Port."; exit 1 }
    $p = Get-OwnedProcess $rec
    Write-Host ("PID {0} alive: {1}; port listening: {2}; jobs={3} sd-models={4}" -f $rec.Pid, [bool]$p, (Test-PortListening $Port), (Get-Http '/deforum_api/jobs'), (Get-Http '/sdapi/v1/sd-models'))
    Write-Host "Logs: $($rec.OutLog) | $($rec.ErrLog)"
    if ($p) { exit 0 } else { exit 1 }
}

if ($Action -eq 'Stop') {
    $rec = Read-Record
    if (-not $rec) { Fail "No launcher record for port $Port; nothing to stop (foreign processes are never killed)." 1 }
    if (Stop-Owned $rec) { Write-Host 'STOPPED'; exit 0 } else { Fail 'Stop incomplete (see above).' 1 }
}

# ---------------------------------------------------------------- Start: preflight
if (-not $ForgeRoot) { Fail 'Start requires -ForgeRoot <path to portable Forge root>.' 2 }
$ForgeRoot = [System.IO.Path]::GetFullPath($ForgeRoot).TrimEnd('\')
$envBat = Join-Path $ForgeRoot 'environment.bat'
$webuiDir = Join-Path $ForgeRoot 'webui'
$webuiBat = Join-Path $webuiDir 'webui.bat'
$pyExe = Join-Path $ForgeRoot 'system\python\python.exe'
if (-not (Test-Path -LiteralPath $ForgeRoot -PathType Container)) { Fail "ForgeRoot not found: $ForgeRoot" 2 }
foreach ($f in @($envBat, $webuiBat, $pyExe)) { if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Fail "Required file missing: $f" 2 } }
if ($ForgeRoot -match '[%!&^|<>"]') { Fail 'ForgeRoot contains characters unsafe for a BAT file.' 2 }

New-Item -ItemType Directory -Force -Path $StateDir | Out-Null

$rec = Read-Record
if ($rec) {
    if (Get-OwnedProcess $rec) {
        Write-Host "Already running: owned Forge on port $($rec.Port), PID $($rec.Pid). Not starting another."
        Write-Host "Base URL: http://127.0.0.1:$($rec.Port)  Logs: $($rec.OutLog) | $($rec.ErrLog)"
        exit 3
    }
    Remove-Item $RecordPath -ErrorAction SilentlyContinue   # stale record (process gone)
}

# Another instance of THIS installation (its bundled python) -> conflict; never killed here.
$mine = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $pyExe) })
if ($mine.Count) { Fail ("This Forge installation already has running python process(es) (PID {0}) not owned by this launcher. Stop them yourself; nothing was killed." -f (($mine | ForEach-Object ProcessId) -join ',')) 2 }
if (Test-PortListening $Port) { Fail "Port $Port is already in use. Choose another -Port or free it; nothing was killed." 2 }

# ---------------------------------------------------------------- Start: launch
$bat = @(
    '@echo off',
    "cd /d `"$ForgeRoot`"",
    "call `"$envBat`" passive",
    'if errorlevel 1 exit /b 1',
    "cd /d `"$webuiDir`"",
    "set COMMANDLINE_ARGS=$Flags",
    "call `"$webuiBat`""
) -join "`r`n"
[System.IO.File]::WriteAllText($BatPath, $bat + "`r`n", (New-Object System.Text.ASCIIEncoding))

Remove-Item $OutLog, $ErrLog -ErrorAction SilentlyContinue
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$proc = Start-Process -FilePath $BatPath -WindowStyle Hidden -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
$rec = [pscustomobject]@{
    Pid = $proc.Id; StartTicks = $proc.StartTime.ToUniversalTime().Ticks; ForgeRoot = $ForgeRoot
    Port = $Port; OutLog = $OutLog; ErrLog = $ErrLog; Bat = $BatPath
}
$rec | ConvertTo-Json | Set-Content -Path $RecordPath -Encoding ASCII
Write-Host "Launched PID $($proc.Id); waiting up to $TimeoutSec s for readiness..."

$reason = $null
while ($true) {
    if ($proc.HasExited) { $reason = "Launcher process exited early (exit code $($proc.ExitCode))."; break }
    $a = Get-Http '/deforum_api/jobs'
    $b = if ($a -eq 200) { Get-Http '/sdapi/v1/sd-models' } else { 0 }
    if ($a -eq 200 -and $b -eq 200) { break }
    if ($sw.Elapsed.TotalSeconds -ge $TimeoutSec) { $reason = "Timeout after $TimeoutSec s (jobs=$a, sd-models=$b)."; break }
    Start-Sleep -Seconds 2
}

if ($reason) {
    Write-Host "NOT READY: $reason"
    Write-Host "Logs kept: $OutLog | $ErrLog"
    [void](Stop-Owned $rec)
    exit 1
}

Write-Host 'READY'
Write-Host "Base URL: $Base"
Write-Host "PID: $($proc.Id)"
Write-Host "Logs: $OutLog | $ErrLog"
Write-Host ("Startup time: {0:N1} s" -f $sw.Elapsed.TotalSeconds)
exit 0
