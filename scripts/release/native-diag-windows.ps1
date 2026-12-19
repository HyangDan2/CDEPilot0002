<#
 Native Windows diagnostic of a packaged Micro Agent portable bundle (WO-MA-R10-UAT-HF01 Phase 00 / HF gate).

 Runs the UNMODIFIED portable MicroAgent.exe from a folder whose path has spaces and Korean characters,
 attaches over CDP (enabled from outside through WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS) and records:
   - real IPC allow/deny for feature and recovery commands (Tauri ACL vs Rust origin guard),
   - MCP registry/status/catalogue before the first chat, per scenario (fresh, existing, upgrade, stale env),
   - a real "What is 18% of 1250?" run when a provider key is present (tool events from the backend stream),
   - recovery page IPC after the shell's own backend child is killed (by PID), restart and new origin,
   - product child processes left after a normal window close (by process tree of the shell PID only).

 Never kills processes by name. Never prints secrets (the key is passed only through the child env).
 Usage: pwsh -File native-diag-windows.ps1 -Zip <portable.zip> -Out <dir> [-UpgradeFromZip <older portable.zip>]
#>
param(
  [Parameter(Mandatory)] [string] $Zip,
  [Parameter(Mandatory)] [string] $Out,
  [string] $UpgradeFromZip = "",
  [string] $Root = "C:\diag\Micro 에이전트 테스트",
  [int] $Cdp = 9222
)
$ErrorActionPreference = "Stop"
$Probe = Join-Path $PSScriptRoot "native_probe.mjs"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$summary = [ordered]@{ zip = (Split-Path $Zip -Leaf); root = $Root; scenarios = [ordered]@{} }
# Keep the key out of the inherited environment; a scenario gets it only when it asks for it.
$Key = $env:NVIDIA_API_KEY
$env:NVIDIA_API_KEY = $null
$hasKey = [bool]$Key
$summary.provider_key_present = $hasKey
# Run 49538062792 showed the WebView2 browser process without the CDP flag: the environment variable is not
# applied to this shell. WebView2 also reads the per-exe AdditionalBrowserArguments policy (HKCU), which needs
# no change to the product. This runner is ephemeral; the key is removed again at the end.
$PolicyKey = "HKCU:\Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
New-Item -Force -Path $PolicyKey | Out-Null
New-ItemProperty -Force -Path $PolicyKey -Name "MicroAgent.exe" -Value "--remote-debugging-port=$Cdp --remote-allow-origins=*" | Out-Null
$summary.cdp_policy = $PolicyKey

function Expand-Bundle($zipPath, $dest) {
  if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
  New-Item -ItemType Directory -Force -Path $dest | Out-Null
  Expand-Archive -LiteralPath $zipPath -DestinationPath $dest -Force
  return (Join-Path $dest "MicroAgent")
}

function Get-Tree([int] $rootPid) {
  $all = Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, Name, ExecutablePath, CreationDate
  $out = @(); $queue = @($rootPid)
  while ($queue.Count) {
    $p = $queue[0]; $queue = @($queue | Select-Object -Skip 1)
    foreach ($c in ($all | Where-Object { $_.ParentProcessId -eq $p })) {
      $out += [ordered]@{ pid = $c.ProcessId; ppid = $c.ParentProcessId; name = $c.Name; path = "$($c.ExecutablePath)" }
      $queue += $c.ProcessId
    }
  }
  return $out
}

function Start-App($dir, [hashtable] $extraEnv) {
  $saved = @{}
  $vars = @{ WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=$Cdp --remote-allow-origins=*"; NVIDIA_API_KEY = $null; MCPILOT_HOME = $null; MICRO_NODE = $null }
  foreach ($k in $extraEnv.Keys) { $vars[$k] = $extraEnv[$k] }
  foreach ($k in $vars.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, $vars[$k]) }
  try { $p = Start-Process -FilePath (Join-Path $dir "MicroAgent.exe") -WorkingDirectory $dir -PassThru }
  finally { foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) } }
  return $p
}

function Invoke-Probe($mode, $name, [string[]] $more = @()) {
  $json = Join-Path $Out "$name-$mode.json"
  $png = Join-Path $Out "$name-$mode.png"
  # The probe scrubs the key from its output; give it the value only through its own env.
  $env:NVIDIA_API_KEY = $Key
  try { & node $Probe $mode --cdp $Cdp --out $json --shot $png @more | Out-Host } finally { $env:NVIDIA_API_KEY = $null }
  if (Test-Path $json) { return (Get-Content -Raw $json | ConvertFrom-Json) }
  return $null
}

function Get-Port($probe) {
  $id = $probe.steps | Where-Object { $_.name -eq "identity" } | Select-Object -First 1
  if ($id -and $id.value.href -match "127\.0\.0\.1:(\d+)") { return [int]$Matches[1] }
  return $null
}


function Native-Snapshot($proc, $name, [string] $message = "") {
  # Facts that need no CDP: is the shell alive, did it start its sidecar, which port, did WebView2 get the CDP flag.
  $r = [ordered]@{}
  $side = $null; $port = $null
  for ($i = 0; $i -lt 60 -and -not $port; $i++) {
    Start-Sleep -Seconds 1
    $side = Get-Tree $proc.Id | Where-Object { $_.name -eq "micro-agent.exe" -and $_.ppid -eq $proc.Id } | Select-Object -First 1
    if ($side) {
      $l = Get-NetTCPConnection -State Listen -OwningProcess $side.pid -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -eq "127.0.0.1" } | Select-Object -First 1
      if ($l) { $port = [int]$l.LocalPort }
    }
  }
  $proc.Refresh()
  $r.shell_alive = -not $proc.HasExited
  if ($proc.HasExited) { $r.shell_exit_code = $proc.ExitCode }
  $tree = @(Get-Tree $proc.Id)
  $r.tree = @($tree | ForEach-Object { "$($_.name)#$($_.pid)<$($_.ppid)" })
  $r.sidecar_pid = if ($side) { $side.pid } else { $null }
  $r.sidecar_port = $port
  $treeIds = @($tree | ForEach-Object { [int]$_.pid })
  $wv = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "msedgewebview2.exe" -and ($treeIds -contains [int]$_.ProcessId) })
  $browser = $wv | Where-Object { $_.CommandLine -notmatch "--type=" } | Select-Object -First 1
  $r.webview_processes = $wv.Count
  $r.webview_cdp_flag = if ($browser) { [bool]($browser.CommandLine -match "remote-debugging-port") } else { $null }
  $args0 = if ($browser) { [string]($browser.CommandLine -replace '^"[^"]*"\s*', '') } else { "" }
  $r.webview_browser_args = if ($args0.Length -gt 500) { $args0.Substring(0, 500) } else { $args0 }
  $cdpListen = Get-NetTCPConnection -State Listen -LocalPort $Cdp -ErrorAction SilentlyContinue | Select-Object -First 1
  $r.cdp_port_listening_pid = if ($cdpListen) { [int]$cdpListen.OwningProcess } else { $null }
  Write-Host ("[native $name] " + ($r | ConvertTo-Json -Compress -Depth 5))
  if ($port) {
    $more = @("--base", "http://127.0.0.1:$port")
    if ($message) { $more += @("--message", $message) }
    $json = Join-Path $Out "$name-direct.json"
    $env:NVIDIA_API_KEY = $Key
    try { & node $Probe direct --out $json @more | Out-Host } finally { $env:NVIDIA_API_KEY = $null }
  }
  $r.port = $port
  return $r
}

function Stop-App($proc, $name) {
  $tree = @(Get-Tree $proc.Id)
  $closed = $proc.CloseMainWindow()
  $exited = $proc.WaitForExit(20000)
  Start-Sleep -Seconds 8   # the shell gives its sidecar up to 6 s to close SQLite; MCP children follow the sidecar
  $left = @($tree | Where-Object { Get-Process -Id $_.pid -ErrorAction SilentlyContinue } | Where-Object { $_.name -notmatch "^msedgewebview2" })
  $leftWebview = @($tree | Where-Object { Get-Process -Id $_.pid -ErrorAction SilentlyContinue } | Where-Object { $_.name -match "^msedgewebview2" })
  $r = [ordered]@{ close_message_sent = $closed; shell_exited = $exited; tree_before_close = $tree;
                   product_children_left = $left; webview_children_left = $leftWebview.Count }
  # Clean up only what this script started (by PID), so the next scenario starts clean.
  if (-not $exited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
  foreach ($c in ($left + $leftWebview)) { Stop-Process -Id $c.pid -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Seconds 2
  return $r
}

function Run-Scenario($name, $dir, [hashtable] $envs, [scriptblock] $body, [string] $message = "") {
  Write-Host "=== scenario $name ==="
  $s = [ordered]@{ dir = $dir; env = @($envs.Keys) }
  $proc = Start-App $dir $envs
  try { $s.native = Native-Snapshot $proc $name $message; & $body $s $proc }
  catch { $s.error = "$_" }
  $s.exit = Stop-App $proc $name
  $summary.scenarios[$name] = $s
  $summary | ConvertTo-Json -Depth 12 | Set-Content -Encoding utf8 (Join-Path $Out "summary.json")
}

$keyEnv = if ($hasKey) { @{ NVIDIA_API_KEY = $Key } } else { @{} }
$dir = Expand-Bundle $Zip (Join-Path $Root "current")
$summary.bundle_dir = $dir
$summary.node_version = (Get-Content -Raw (Join-Path $dir "sidecar\micro-agent\_internal\runtime\node\VERSION")).Trim()

# S1 fresh data folder, default profile: IPC before any chat, settings sheet, then switch to reference-mcp.
Run-Scenario "s1-fresh" $dir @{} {
  param($s, $proc)
  $page = Invoke-Probe "page" "s1-fresh"
  $s.page_verdict = $page.verdict
  $null = Invoke-Probe "ui" "s1-fresh"
  $port = Get-Port $page
  if (-not $port) { $port = $s.native.port }
  $s.port = $port
  if ($port) {
    $sel = Invoke-RestMethod -Method Post -ContentType "application/json" -Body '{"id":"reference-mcp"}' "http://127.0.0.1:$port/v1/profile/select"
    $s.select_reference_mcp = $sel
  }
}

# S2 existing settings (reference-mcp now active), no chat, no key: MCP before the first chat.
Run-Scenario "s2-existing-nochat" $dir @{} {
  param($s, $proc)
  $page = Invoke-Probe "page" "s2-existing-nochat"
  $s.page_verdict = $page.verdict
  $null = Invoke-Probe "ui" "s2-existing-nochat"
}

# S3 existing settings + key: real MCP run, then recovery IPC after killing the shell's own sidecar (by PID).
if ($hasKey) {
  Run-Scenario "s3-existing-run-recovery" $dir $keyEnv {
    param($s, $proc)
    $null = Invoke-Probe "page" "s3-existing-run-recovery"
    $null = Invoke-Probe "run" "s3-existing-run-recovery" @("--message", "What is 18% of 1250?")
    $side = Get-Tree $proc.Id | Where-Object { $_.name -eq "micro-agent.exe" -and $_.ppid -eq $proc.Id } | Select-Object -First 1
    $s.sidecar_pid = $side.pid
    if ($side) {
      Stop-Process -Id $side.pid -Force
      $null = Invoke-Probe "recovery" "s3-existing-run-recovery"
      Start-Sleep -Seconds 5
      $proc.Refresh()
      $s.after_sidecar_kill = [ordered]@{ shell_alive = -not $proc.HasExited; tree = @(@(Get-Tree $proc.Id) | ForEach-Object { "$($_.name)#$($_.pid)<$($_.ppid)" }) }
      Write-Host ("[native after_sidecar_kill] " + ($s.after_sidecar_kill | ConvertTo-Json -Compress))
    }
  } -message "What is 18% of 1250?"
}

# S4 stale MCPILOT_HOME (user env left from rc.2 instructions) pointing at a folder without MCPilot.
$stale = Join-Path $Root "MCPilot 없음"
New-Item -ItemType Directory -Force -Path $stale | Out-Null
Run-Scenario "s4-stale-mcpilot-home" $dir (@{ MCPILOT_HOME = $stale } + $keyEnv) {
  param($s, $proc)
  $null = Invoke-Probe "page" "s4-stale-mcpilot-home"
  if ($hasKey) { $null = Invoke-Probe "run" "s4-stale-mcpilot-home" @("--message", "What is 18% of 1250?") }
} -message $(if ($hasKey) { "What is 18% of 1250?" } else { "" })

# S5 upgrade: data written by the older RC (key saved in Settings, reference-mcp selected), then this RC on it.
if ($UpgradeFromZip -and (Test-Path -LiteralPath $UpgradeFromZip)) {
  $old = Expand-Bundle $UpgradeFromZip (Join-Path $Root "previous")
  Run-Scenario "s5a-previous-rc-setup" $old @{} {
    param($s, $proc)
    $page = Invoke-Probe "page" "s5a-previous-rc-setup"
    $port = Get-Port $page
    if (-not $port) { $port = $s.native.port }
    if ($port) {
      if ($hasKey) {
        $body = @{ env = @{ NVIDIA_API_KEY = $Key } } | ConvertTo-Json -Compress
        $put = Invoke-RestMethod -Method Put -ContentType "application/json" -Body $body "http://127.0.0.1:$port/v1/settings"
        $s.key_saved_in_settings = $true
        $h = Invoke-RestMethod "http://127.0.0.1:$port/healthz"
        Write-Host ("[s5a after PUT] " + ([ordered]@{ put_keys = @($put.env.PSObject.Properties.Name); settings_file = $h.settings_file; nvidia_key = (@($h.providers | Where-Object { $_.name -eq "nvidia" })[0].api_key) } | ConvertTo-Json -Compress -Depth 4))
      }
      $s.select_reference_mcp = Invoke-RestMethod -Method Post -ContentType "application/json" -Body '{"id":"reference-mcp"}' "http://127.0.0.1:$port/v1/profile/select"
    }
  }
  $upDir = Expand-Bundle $Zip (Join-Path $Root "upgraded")
  Copy-Item -Recurse -Force (Join-Path $old "data") (Join-Path $upDir "data")
  Run-Scenario "s5b-upgraded" $upDir @{} {
    param($s, $proc)
    $null = Invoke-Probe "page" "s5b-upgraded"
    if ($hasKey) { $null = Invoke-Probe "run" "s5b-upgraded" @("--message", "What is 18% of 1250?") }
  } -message $(if ($hasKey) { "What is 18% of 1250?" } else { "" })
}

# S6 (rc.5, WO-MA-R10-MCP-P0-DIAG-01): a bundle that lost one MCPilot module file (deep extract path or antivirus
# quarantine). The app alone must show the cause on Settings > MCP: Fatal INVALID_ARTIFACT_HASH and the bundle warning.
$broken = Expand-Bundle $Zip (Join-Path $Root "broken")
Copy-Item -Recurse -Force (Join-Path $dir "data") (Join-Path $broken "data")
$mods = Join-Path $broken "sidecar\micro-agent\_internal\runtime\mcpilot\apps\server\dist\platform-assets\modules"
$victim = Get-ChildItem -LiteralPath $mods -Directory | Where-Object { $_.Name -like "calculator-*" } | Select-Object -First 1
Remove-Item -LiteralPath (Join-Path $victim.FullName "index.mjs") -Force
$summary.s6_removed = "modules\$($victim.Name)\index.mjs"
Run-Scenario "s6-broken-module" $broken @{} {
  param($s, $proc)
  $ui = Invoke-Probe "ui" "s6-broken-module"
  $sheet = ($ui.steps | Where-Object { $_.name -eq "settings_sheet" } | Select-Object -First 1).value
  $s.mcp_screen = $sheet.mcp
  Write-Host ("[mcp s6 screen] " + ($sheet.mcp | ConvertTo-Json -Compress -Depth 6))
  Write-Host ("[mcp s6 panel] " + $sheet.mcp_panel)
}

Remove-ItemProperty -Path $PolicyKey -Name "MicroAgent.exe" -ErrorAction SilentlyContinue
$summary.finished = (Get-Date).ToString("o")
$summary | ConvertTo-Json -Depth 12 | Set-Content -Encoding utf8 (Join-Path $Out "summary.json")
Write-Host "summary written"
# Artifacts may be unreadable for the reviewer; put the exit/cleanup facts in the log too (no secrets in summary).
foreach ($k in $summary.scenarios.Keys) {
  $e = $summary.scenarios[$k].exit
  Write-Host ("[exit $k] " + ([ordered]@{ shell_exited = $e.shell_exited; product_children_left = @($e.product_children_left | ForEach-Object { "$($_.name)#$($_.pid)" }); webview_children_left = $e.webview_children_left; error = $summary.scenarios[$k].error } | ConvertTo-Json -Compress))
}
