<#
 Windows portable desktop smoke (process level, not a GUI check):
  1. start "Micro Agent.exe" from the unpacked portable folder (portable.flag present)
  2. the shell starts sidecar\micro-agent\micro-agent.exe; wait for /healthz and /v1/capabilities on 127.0.0.1
  3. GET / serves the web UI; data\ is created next to the exe (portable mode)
  4. stop the shell; the sidecar must exit by itself (stdin closed) and data\ must remain
 Writes a JSON result to -Out. Exit code 0 only when every check passed.
#>
param([Parameter(Mandatory)] [string] $Dir, [Parameter(Mandatory)] [string] $Out)
$ErrorActionPreference = "Stop"
$r = [ordered]@{ checks = [ordered]@{}; started = (Get-Date).ToString("o") }
function Mark($k, $ok, $detail) { $r.checks[$k] = [ordered]@{ pass = [bool]$ok; detail = "$detail" } }
$exe = Get-ChildItem -LiteralPath $Dir -Filter "*.exe" -File | Where-Object { $_.Name -ne "micro-agent.exe" } | Select-Object -First 1
Mark "portable_layout" ($exe -and (Test-Path "$Dir\portable.flag") -and (Test-Path "$Dir\sidecar\micro-agent\micro-agent.exe") -and (Test-Path "$Dir\web\index.html")) $exe.Name
$shell = Start-Process -FilePath $exe.FullName -WorkingDirectory $Dir -PassThru
$port = $null
for ($i = 0; $i -lt 90 -and -not $port; $i++) {
  Start-Sleep -Seconds 1
  foreach ($p in 8787..8790) {
    try { $h = Invoke-RestMethod -TimeoutSec 2 "http://127.0.0.1:$p/healthz"; if ($h.status) { $port = $p } } catch {}
  }
}
Mark "sidecar_health" ($null -ne $port) "port=$port"
if ($port) {
  $caps = Invoke-RestMethod "http://127.0.0.1:$port/v1/capabilities"
  Mark "capabilities" ($caps.product_version -and $caps.engine.name -eq "CHAI") "$($caps.product_version) profile=$($caps.active_profile)"
  $index = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/"
  Mark "web_ui_served" ($index.Content -match "<title>Micro Agent</title>") "bytes=$($index.Content.Length)"
}
Mark "portable_data_dir" (Test-Path "$Dir\data") "$Dir\data"
$side = Get-Process -Name "micro-agent" -ErrorAction SilentlyContinue
Mark "sidecar_process" ($null -ne $side) "pids=$($side.Id -join ',')"
Stop-Process -Id $shell.Id -Force
$gone = $false
for ($i = 0; $i -lt 20 -and -not $gone; $i++) { Start-Sleep -Seconds 1; $gone = -not (Get-Process -Name "micro-agent" -ErrorAction SilentlyContinue) }
Mark "sidecar_stops_with_shell" $gone "after shell kill"
Mark "data_kept" ((Get-ChildItem -Recurse "$Dir\data" -File -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0) "files kept"
if (-not $gone) { Get-Process -Name "micro-agent" -ErrorAction SilentlyContinue | Stop-Process -Force }
$r.passed = -not ($r.checks.Values | Where-Object { -not $_.pass })
$r | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 $Out
Get-Content $Out
if (-not $r.passed) { exit 1 }
