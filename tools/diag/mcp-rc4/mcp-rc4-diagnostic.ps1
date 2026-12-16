<#
.SYNOPSIS
  Offline MCP diagnostic for Micro Agent 1.0.0-rc.4 Windows x64 portable (WO-MA-R10-MCP-P0-DIAG-01).

.DESCRIPTION
  Finds the first layer where the reference-mcp stdio MCP server (bundled Node.js + MCPilot0001) fails.
  Diagnosis only: it does not change the bundle, the product, settings, security policy or the network.
  No downloads, no installs, no external API calls. Works on Windows PowerShell 5.1.

  Tests
    D00 environment and path traits     D01 bundle inventory (hashes, path length)
    D02 bundled node.exe --version      D03 effective MCP config (overrides, profile)
    D04 loader path/content checks as Node sees them
    D05-D09 one stdio session: launch -> initialize -> tools/list -> tools/call (18% of 1250 = 225) -> cleanup
    D10/D11 the running desktop app's own MCP state and re-probe (only if MicroAgent.exe is running)
    D12 the real frozen backend (micro-agent.exe) started by this script with fresh data, its MCP probe and stderr
    D13 same with a COPY of the existing data folder (the original is never touched)
    D14 path parity: the whole bundle copied to a plain local folder, D01/D04/D05-D09/D12 again
    D15 host tool call through a model provider: NOT-RUN (no model call is made)

.USAGE
  1. Put mcp-rc4-diagnostic.ps1 and mcp-rc4-diagnostic-helper.mjs in the MicroAgent folder (next to MicroAgent.exe),
     the same folder that fails. Quit Micro Agent first, or leave it running to include D10/D11.
  2. Open PowerShell in that folder and run:
       powershell -NoProfile -File .\mcp-rc4-diagnostic.ps1
     If scripts are not allowed on this PC, do not change the policy. Report it. The Node-only fallback is:
       .\sidecar\micro-agent\_internal\runtime\node\node.exe .\mcp-rc4-diagnostic-helper.mjs all --bundle . --out helper-all.json
  3. Submit MCP_RC4_DIAGNOSTIC_EVIDENCE.json and SUMMARY.txt from the output folder after reading them.
     Paths, user and computer names are masked there. The local-only folder keeps unmasked raw files: do not submit it.

.PARAMETER BundleRoot     Folder holding MicroAgent.exe. Default: this script's folder, its parent, or .\MicroAgent.
.PARAMETER OutDir         Output folder. Default: .\mcp-diag-<time> next to this script (or %LOCALAPPDATA% if not writable).
.PARAMETER DataDir        Existing data folder to test a copy of (D13). Default: <bundle>\data, else %APPDATA%\com.cdepilot.microagent.
.PARAMETER LocalCopyRoot  Plain local folder for copies (D12-D14). Default: %LOCALAPPDATA%\MicroAgentMcpDiag.
.PARAMETER SkipHost       Skip D10-D13.   .PARAMETER SkipPathParity  Skip D14.   .PARAMETER KeepCopies  Keep D13/D14 copies.
#>
[CmdletBinding()]
param(
  [string]$BundleRoot = '',
  [string]$OutDir = '',
  [string]$DataDir = '',
  [string]$LocalCopyRoot = '',
  [switch]$SkipHost,
  [switch]$SkipPathParity,
  [switch]$KeepCopies,
  [int]$TimeoutSec = 20,
  [int]$HostWaitSec = 120
)
$ErrorActionPreference = 'Continue'
$ToolVersion = '1.0.0'
$Here = $PSScriptRoot
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Started = Get-Date
$OurPids = @()
$LivePids = @()   # an already running Micro Agent backend and its parent: never stopped

function Now { (Get-Date).ToString('o') }
function Say($m) { Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m) }

# ---------------------------------------------------------------- locate bundle and output
function Test-Bundle($p) {
  if (-not $p) { return $false }
  return (Test-Path -LiteralPath (Join-Path $p 'MicroAgent.exe')) -and (Test-Path -LiteralPath (Join-Path $p 'sidecar\micro-agent'))
}
if (-not $BundleRoot) {
  foreach ($c in @($Here, (Split-Path -Parent $Here), (Join-Path $Here 'MicroAgent'))) { if (Test-Bundle $c) { $BundleRoot = $c; break } }
}
if (-not (Test-Bundle $BundleRoot)) {
  Write-Host 'MicroAgent folder not found. Put this script next to MicroAgent.exe or pass -BundleRoot <folder>.'
  exit 2
}
$BundleRoot = (Get-Item -LiteralPath $BundleRoot).FullName.TrimEnd('\')
$Resources = Join-Path $BundleRoot 'sidecar\micro-agent\_internal'
$Sidecar = Join-Path $BundleRoot 'sidecar\micro-agent\micro-agent.exe'
$NodeExe = Join-Path $Resources 'runtime\node\node.exe'
$MainJs = Join-Path $Resources 'runtime\mcpilot\apps\server\dist\main.js'
$Helper = Join-Path $Here 'mcp-rc4-diagnostic-helper.mjs'
if (-not (Test-Path -LiteralPath $Helper)) { $Helper = Join-Path $BundleRoot 'mcp-rc4-diagnostic-helper.mjs' }
if (-not $LocalCopyRoot) { $LocalCopyRoot = Join-Path $env:LOCALAPPDATA 'MicroAgentMcpDiag' }

if (-not $OutDir) { $OutDir = Join-Path $Here ("mcp-diag-" + $Stamp) }
$ok = $true
try { New-Item -ItemType Directory -Force -Path $OutDir -ErrorAction Stop | Out-Null } catch { $ok = $false }
if (-not $ok) { $OutDir = Join-Path $LocalCopyRoot ("out-" + $Stamp); New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }
$LocalOnly = Join-Path $OutDir 'local-only'
New-Item -ItemType Directory -Force -Path $LocalOnly | Out-Null
New-Item -ItemType Directory -Force -Path $LocalCopyRoot | Out-Null
$Transcript = Join-Path $LocalOnly 'console.txt'

# ---------------------------------------------------------------- masking (submission files only)
$MaskPairs = @()
function Add-Mask($value, $token) {
  if (-not $value) { return }
  $v = "$value".TrimEnd('\')
  if ($v.Length -lt 3) { return }
  $script:MaskPairs += , @($v, $token)
}
function Mask-Text([string]$s) {
  if (-not $s) { return $s }
  $pairs = $script:MaskPairs | Sort-Object { - $_[0].Length }
  foreach ($p in $pairs) {
    $v = $p[0]; $t = $p[1]
    foreach ($form in @($v, $v.Replace('\', '\\'), $v.Replace('\', '/'))) {
      $s = $s -ireplace [regex]::Escape($form), $t
    }
  }
  # any remaining UNC server\share
  $s = $s -replace '\\\\\\\\[^\\"/]+\\\\[^\\"/]+', '<UNC>' -replace '\\\\[A-Za-z0-9._-]+\\[^\\"/\s]+', '<UNC>'
  return $s
}

# ---------------------------------------------------------------- evidence
$E = [ordered]@{
  schema = 'mcp-rc4-diagnostic/1'; tool_version = $ToolVersion; work_order = 'WO-MA-R10-MCP-P0-DIAG-01 Rev.00'
  started = Now; finished = $null
  candidate = [ordered]@{ version = '1.0.0-rc.4'; zip = 'MicroAgent-1.0.0-rc.4-windows-x64-portable.zip'
    zip_sha256 = '0e579dbd4b9bae3317aab20a63192ff8f2f9c37d9739fe8759085444edc18113'
    build_commit = 'bb58c09ee24a06ddd31c4853d26030d0b354b7237a7af9cffcf6abba41285345' }
  environment = [ordered]@{}; tests = [ordered]@{}; verdict = [ordered]@{}
}
function Set-Test($id, $status, $detail) {
  $o = [ordered]@{ status = $status; at = Now }
  if ($detail) { foreach ($k in $detail.Keys) { $o[$k] = $detail[$k] } }
  $script:E.tests[$id] = $o
  Say ("{0} {1}" -f $id, $status)
}
function Save-Evidence {
  $script:E.finished = Now
  $raw = $script:E | ConvertTo-Json -Depth 10
  Set-Content -LiteralPath (Join-Path $script:LocalOnly 'evidence-unmasked.json') -Value $raw -Encoding UTF8
  Set-Content -LiteralPath (Join-Path $script:OutDir 'MCP_RC4_DIAGNOSTIC_EVIDENCE.json') -Value (Mask-Text $raw) -Encoding UTF8
}

Add-Mask $BundleRoot '<BUNDLE>'
Add-Mask $LocalCopyRoot '<LOCALCOPY>'
Add-Mask $OutDir '<OUT>'
Add-Mask $env:USERPROFILE '<USERPROFILE>'
Add-Mask $env:LOCALAPPDATA '<LOCALAPPDATA>'
Add-Mask $env:APPDATA '<APPDATA>'
Add-Mask $env:TEMP '<TEMP>'
Add-Mask $env:OneDrive '<ONEDRIVE>'
Add-Mask $env:USERNAME '<USER>'
Add-Mask $env:COMPUTERNAME '<HOST>'
Add-Mask $env:USERDOMAIN '<DOMAIN>'

Say "Micro Agent MCP diagnostic $ToolVersion"
Say "bundle: $BundleRoot"
Say "output: $OutDir"

# ---------------------------------------------------------------- helpers
function Read-Text($path) {
  # Plain string only: Get-Content adds PSPath/PSProvider notes that make ConvertTo-Json (PS 5.1) walk huge object graphs.
  if (-not (Test-Path -LiteralPath $path)) { return $null }
  $t = Get-Content -LiteralPath $path -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
  if ($null -eq $t) { return '' }
  return "$t"
}
function Read-Json($path) {
  if (-not (Test-Path -LiteralPath $path)) { return $null }
  try { return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}
function Run-Exe($file, $argList, $timeoutSec, $tag) {
  # Start-Process with redirected output: works in Constrained Language Mode too.
  $o = Join-Path $script:LocalOnly "$tag.stdout.txt"; $e = Join-Path $script:LocalOnly "$tag.stderr.txt"
  $r = [ordered]@{ started = Now; exit_code = $null; timed_out = $false; error = $null; duration_ms = $null }
  $t0 = Get-Date
  try {
    $p = Start-Process -FilePath $file -ArgumentList $argList -RedirectStandardOutput $o -RedirectStandardError $e -NoNewWindow -PassThru -ErrorAction Stop
    $null = $p.Handle
    $script:OurPids += $p.Id
    Wait-Process -Id $p.Id -Timeout $timeoutSec -ErrorAction SilentlyContinue
    if (Get-Process -Id $p.Id -ErrorAction SilentlyContinue) { $r.timed_out = $true; Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    $r.exit_code = $p.ExitCode
  } catch { $r.error = $_.Exception.Message }
  $r.duration_ms = [int]((Get-Date) - $t0).TotalMilliseconds
  $r.stdout = Read-Text $o
  $r.stderr = Read-Text $e
  if ($r.stdout -and $r.stdout.Length -gt 4000) { $r.stdout = $r.stdout.Substring(0, 4000) }
  if ($r.stderr -and $r.stderr.Length -gt 4000) { $r.stderr = $r.stderr.Substring(0, 4000) }
  return $r
}
function Quote($s) { if ($s -match '[\s"]') { return '"' + $s.Replace('"', '\"') + '"' } else { return $s } }
function Run-Helper($nodePath, $argList, $tag) {
  $out = Join-Path $script:LocalOnly "$tag.json"
  $all = @((Quote $script:Helper)) + $argList + @('--out', (Quote $out))
  $r = Run-Exe $nodePath $all ($script:TimeoutSec * 4 + 30) $tag
  $j = Read-Json $out
  return @{ run = $r; result = $j }
}
function Get-Attr($p) {
  try { return "$((Get-Item -LiteralPath $p -Force -ErrorAction Stop).Attributes)" } catch { return $null }
}
function Zone-Id($p) {
  try {
    $z = Get-Content -LiteralPath $p -Stream Zone.Identifier -ErrorAction Stop
    $line = $z | Where-Object { $_ -match '^ZoneId=' } | Select-Object -First 1
    if ($line) { return [int]($line -replace 'ZoneId=', '') } else { return $null }
  } catch { return $null }
}
function Http($method, $url, $timeout) {
  $r = [ordered]@{ method = $method; url = $url; status = $null; body = $null; error = $null; via = $null }
  $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
  if ($curl) {
    $r.via = 'curl.exe --noproxy *'
    $tmp = Join-Path $script:LocalOnly ("http-" + (Get-Random -Minimum 100000 -Maximum 999999) + '.txt')
    $code = & $curl.Source -s -S --noproxy '*' -m $timeout -X $method -o $tmp -w '%{http_code}' $url 2>&1
    $r.status = "$code"
    if (Test-Path -LiteralPath $tmp) { $r.body = Read-Text $tmp; Remove-Item -LiteralPath $tmp -Force }
  } else {
    $r.via = 'Invoke-WebRequest'
    try { $w = Invoke-WebRequest -UseBasicParsing -Method $method -Uri $url -TimeoutSec $timeout; $r.status = "$($w.StatusCode)"; $r.body = $w.Content }
    catch { $r.error = $_.Exception.Message }
  }
  return $r
}
function Mcp-Summary($body) {
  # Keep only what the diagnosis needs from /v1/mcp (no keys are in it; paths are masked later).
  $s = [ordered]@{ parsed = $false }
  if (-not $body) { return $s }
  try { $j = $body | ConvertFrom-Json } catch { $s.parse_error = $_.Exception.Message; return $s }
  $s.parsed = $true
  $reg = $j.registry.mcpilot
  if ($reg) { $s.registry = [ordered]@{ transport = $reg.transport; command = $reg.command; args = $reg.args; cwd = $reg.cwd; env_keys = $reg.env_keys } }
  $s.effective = $j.effective
  $st = $j.status.mcpilot
  if ($st) { $s.status = [ordered]@{ connected = $st.connected; error = $st.error; tools = @($st.tools).Count } }
  $pr = $j.probe
  if ($pr) {
    $s.probe_state = $pr.state
    $ps = $pr.servers.mcpilot
    if ($ps) { $s.probe = [ordered]@{ connected = $ps.connected; error = $ps.error; tools = @($ps.tools).Count; server_info = $ps.server_info; protocol_version = $ps.protocol_version; duration_ms = $ps.duration_ms } }
  }
  return $s
}
function Free-Port {
  for ($i = 0; $i -lt 50; $i++) {
    $p = Get-Random -Minimum 18100 -Maximum 18999
    $busy = $false
    try { $busy = [bool](Get-NetTCPConnection -LocalPort $p -ErrorAction Stop) } catch { $busy = [bool](netstat -ano | Select-String (":$p\s")) }
    if (-not $busy) { return $p }
  }
  return 18765
}
function Children-Of($procId) {
  try { return @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$procId" -ErrorAction Stop) } catch { return @() }
}
function Sweep($root, $since) {
  # Stop processes started after $since from files under $root (our own runs only), return what was stopped.
  $found = @()
  try {
    $found = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.ExecutablePath -and $_.CreationDate -and ($_.CreationDate -gt $since) -and ($_.ProcessId -ne $PID) -and
        ($script:LivePids -notcontains $_.ProcessId) -and ($script:LivePids -notcontains $_.ParentProcessId) -and
        $_.ExecutablePath.ToLower().StartsWith($root.ToLower()) })
  } catch { }
  foreach ($p in $found) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
  return @($found | ForEach-Object { "$($_.Name) (parent $($_.ParentProcessId))" })
}
function Fatal-Lines($text) {
  if (-not $text) { return @() }
  return @(($text -split "`n") | Where-Object { $_ -match 'Fatal:|MCP probe failed|initial MCP probe failed|not usable|McpError|Connection closed|Traceback|Error' } | Select-Object -First 25 | ForEach-Object { $_.Trim() })
}

# ---------------------------------------------------------------- D00 environment
$os = $null; try { $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop } catch { }
$lp = $null; try { $lp = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -ErrorAction Stop).LongPathsEnabled } catch { }
$acp = $null; try { $acp = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Nls\CodePage' -ErrorAction Stop).ACP } catch { }
$E.environment = [ordered]@{
  os_caption = if ($os) { $os.Caption } else { $null }; os_version = if ($os) { $os.Version } else { $null }
  os_arch = if ($os) { $os.OSArchitecture } else { $env:PROCESSOR_ARCHITECTURE }
  powershell = "$($PSVersionTable.PSVersion)"; language_mode = "$($ExecutionContext.SessionState.LanguageMode)"
  execution_policy = $(try { @(Get-ExecutionPolicy -List -ErrorAction Stop | ForEach-Object { "$($_.Scope)=$($_.ExecutionPolicy)" }) } catch { @('unavailable') })
  long_paths_enabled = $lp; ansi_codepage = $acp
}
function Path-Traits($p) {
  $t = [ordered]@{ length = $p.Length; unc = $p.StartsWith('\\'); has_space = ($p -match ' '); non_ascii = ($p -match '[^\x00-\x7F]')
    short_name_segment = ($p -match '~\d'); explorer_zip_temp = ($p -match '\\Temp\d*_[^\\]+\.zip\\')
    under_temp = ($env:TEMP -and $p.ToLower().StartsWith($env:TEMP.ToLower()))
    under_onedrive = ($env:OneDrive -and $p.ToLower().StartsWith($env:OneDrive.ToLower())) }
  if ($p -match '^[A-Za-z]:') {
    $d = $p.Substring(0, 2).ToUpper(); $t.drive = $d
    try {
      $ld = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$d'" -ErrorAction Stop
      $t.drive_type = switch ([int]$ld.DriveType) { 2 { 'removable' } 3 { 'local' } 4 { 'network' } 5 { 'cdrom' } 6 { 'ramdisk' } default { "$($ld.DriveType)" } }
      $t.file_system = $ld.FileSystem; $t.network_provider = $ld.ProviderName
    } catch { }
    $subst = @(subst 2>$null) | Where-Object { $_ -like "$d\*" }
    $t.subst = [bool]$subst
  }
  $reparse = @(); $cur = $p
  while ($cur -and (Split-Path -Parent $cur)) {
    $a = Get-Attr $cur
    if ($a -and $a -match 'ReparsePoint') { $reparse += $cur }
    $cur = Split-Path -Parent $cur
  }
  $t.reparse_points_in_path = $reparse
  return $t
}
$E.environment.bundle_path = Path-Traits $BundleRoot
$E.environment.script_launch_cwd_is_bundle = ((Get-Location).Path.TrimEnd('\') -ieq $BundleRoot)
$E.environment.zone_id = [ordered]@{ MicroAgent_exe = (Zone-Id (Join-Path $BundleRoot 'MicroAgent.exe')); node_exe = (Zone-Id $NodeExe); main_js = (Zone-Id $MainJs) }
Set-Test 'D00' 'INFO' @{ note = 'environment recorded in .environment' }

# ---------------------------------------------------------------- D01 bundle inventory (PowerShell view)
$expected = $null
try {
  $hl = Get-Content -LiteralPath $Helper -Raw -ErrorAction Stop
  $m = [regex]::Match($hl, 'const EXPECTED = (\{.*?\});\r?\n')
  if ($m.Success) { $expected = $m.Groups[1].Value | ConvertFrom-Json }
} catch { }
function Inventory($res) {
  $rows = @(); $missing = 0; $bad = 0; $maxLen = 0; $nohash = 0; $problems = @()
  foreach ($f in $script:expected.files) {
    $full = Join-Path $res ($f.path.Replace('/', '\'))
    $row = [ordered]@{ path = $f.path; full_length = $full.Length; exists = (Test-Path -LiteralPath $full) }
    if ($full.Length -gt $maxLen) { $maxLen = $full.Length }
    if ($row.exists) {
      $row.attributes = Get-Attr $full
      try { $row.sha256 = (Get-FileHash -LiteralPath $full -Algorithm SHA256 -ErrorAction Stop).Hash.ToLower() } catch { $row.hash_error = $_.Exception.Message }
      if ($row.sha256) {
        $row.match = ($row.sha256 -eq $f.sha256)
        if (-not $row.match) { $bad++; $problems += "changed: $($f.path)" }
      } else { $row.match = $null; $nohash++ }
    } else { $missing++; $problems += "missing: $($f.path)" }
    $rows += $row
  }
  $extra = @()
  $mods = Join-Path $res 'runtime\mcpilot\apps\server\dist\platform-assets\modules'
  if (Test-Path -LiteralPath $mods) { $extra = @(Get-ChildItem -LiteralPath $mods -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName.Length }) }
  return [ordered]@{ missing = $missing; mismatched = $bad; hash_unavailable = $nohash; problems = $problems; max_full_path_length = $maxLen
    module_paths_seen = $extra.Count; files = $rows }
}
if (-not $expected) {
  Set-Test 'D01' 'NOT-RUN' @{ reason = 'helper file mcp-rc4-diagnostic-helper.mjs not found next to the script' }
} else {
  $inv = Inventory $Resources
  $d01 = if ($inv.missing -gt 0 -or $inv.mismatched -gt 0) { 'FAIL' } elseif ($inv.hash_unavailable -gt 0) { 'WARN' } else { 'PASS' }
  $hint = $null
  if ($inv.missing -gt 0 -and $inv.max_full_path_length -ge 260 -and "$lp" -ne '1') { $hint = 'files missing and full paths reach 260+ characters with LongPathsEnabled off: extraction most likely skipped them (path too long)' }
  if ($d01 -eq 'WARN') { $hint = 'Get-FileHash is not available in this PowerShell; file contents are compared with Node in D04 instead' }
  Set-Test 'D01' $d01 @{ inventory = $inv; hint = $hint }
}

# ---------------------------------------------------------------- D02 node --version
$d02 = Run-Exe $NodeExe @('--version') 15 'd02-node-version'
$sig = $null; try { $s = Get-AuthenticodeSignature -LiteralPath $NodeExe -ErrorAction Stop; $sig = [ordered]@{ status = "$($s.Status)"; signer = if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { $null } } } catch { }
$ver = if ($d02.stdout) { $d02.stdout.Trim() } else { '' }
$d02ok = ($ver -eq 'v22.24.0' -and $d02.exit_code -eq 0 -and -not $d02.error)
Set-Test 'D02' $(if ($d02ok) { 'PASS' } else { 'FAIL' }) @{ run = $d02; version = $ver; signature = $sig }

# ---------------------------------------------------------------- D03 effective config (overrides, profile, data)
function Env-Val($name) {
  $o = [ordered]@{}
  $pv = (Get-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue).Value
  if ($pv) { $o.process = $pv }
  try { $uv = (Get-ItemProperty 'HKCU:\Environment' -Name $name -ErrorAction Stop).$name; if ($uv) { $o.user = $uv } } catch { }
  try { $mv = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment' -Name $name -ErrorAction Stop).$name; if ($mv) { $o.machine = $mv } } catch { }
  return $o
}
$overrides = [ordered]@{}
foreach ($n in @('MICRO_NODE', 'MCPILOT_HOME', 'MCPILOT_CATALOG', 'MCPILOT_COMPOSITION', 'MICRO_PROFILE', 'MICRO_PROFILE_DIR', 'MICRO_RESOURCES', 'CHAI_SIDECAR_BIN')) {
  $v = Env-Val $n; if ($v.Count -gt 0) { $overrides[$n] = $v }
}
$nodeOpts = Env-Val 'NODE_OPTIONS'
if (-not $DataDir) {
  if (Test-Path -LiteralPath (Join-Path $BundleRoot 'portable.flag')) { $DataDir = Join-Path $BundleRoot 'data' } else { $DataDir = Join-Path $env:APPDATA 'com.cdepilot.microagent' }
}
Add-Mask $DataDir '<DATA>'
$data = [ordered]@{ portable_flag = (Test-Path -LiteralPath (Join-Path $BundleRoot 'portable.flag')); exists = (Test-Path -LiteralPath $DataDir) }
if ($data.exists) {
  $data.file_count = @(Get-ChildItem -LiteralPath $DataDir -Recurse -Force -File -ErrorAction SilentlyContinue).Count
  $ap = Join-Path $DataDir 'active-profile'
  $data.active_profile = if (Test-Path -LiteralPath $ap) { (Read-Text $ap).Trim() } else { $null }
  $data.user_profiles = @(Get-ChildItem -LiteralPath (Join-Path $DataDir 'profiles') -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.Name })
  foreach ($f in @('settings.json', '.env')) {
    $p = Join-Path $DataDir $f
    if (Test-Path -LiteralPath $p) {
      $txt = Read-Text $p
      foreach ($k in @('MICRO_NODE', 'MCPILOT_HOME', 'MCPILOT_CATALOG', 'MCPILOT_COMPOSITION')) {
        $mm = [regex]::Match("$txt", '(?m)"?' + $k + '"?\s*[:=]\s*"?([^"\r\n,}]+)')
        if ($mm.Success) { $overrides["$k ($f)"] = @{ data_file = $mm.Groups[1].Value.Trim() } }
      }
    }
  }
}
# value checks the way app.py _runtime_value_ok does, plus what the backend does not check
$ovCheck = [ordered]@{}
foreach ($k in $overrides.Keys) {
  foreach ($scope in @($overrides[$k].Keys)) {
    $val = "$($overrides[$k][$scope])"
    $c = [ordered]@{ scope = $scope; value = $val }
    if ($k -like 'MCPILOT_HOME*') {
      $mj = Join-Path $val 'apps\server\dist\main.js'
      $c.main_js_exists = (Test-Path -LiteralPath $mj)
      $c.catalog_exists = (Test-Path -LiteralPath (Join-Path $val 'apps\server\dist\platform-assets\catalog.json'))
      $bi = Read-Json (Join-Path $val 'BUILD_INFO.json'); if ($bi) { $c.build_commit = $bi.source_commit_sha }
      $c.is_bundled = ($val.TrimEnd('\') -ieq (Join-Path $Resources 'runtime\mcpilot'))
      $c.backend_would_use_it = $c.main_js_exists
    }
    if ($k -like 'MICRO_NODE*') {
      $c.exists = (Test-Path -LiteralPath $val)
      if ($c.exists) { $vr = Run-Exe $val @('--version') 15 ('d03-override-node-' + $scope); $c.version = if ($vr.stdout) { $vr.stdout.Trim() } else { $vr.error } }
      $c.backend_would_use_it = $c.exists
    }
    $ovCheck["$k/$scope"] = $c
  }
}
$prof = Join-Path $Resources 'profiles\reference-mcp\profile.yaml'
$profText = "$(Read-Text $prof)"
$predicted = [ordered]@{ command = $NodeExe; main = $MainJs; source = 'bundled runtime' }
foreach ($c in $ovCheck.Values) {
  if ($c.backend_would_use_it -and -not $c.is_bundled) { $predicted.source = 'override (see overrides_checked)'; $predicted.override = $c }
}
Set-Test 'D03' $(if ($predicted.source -eq 'bundled runtime') { 'PASS' } else { 'WARN' }) @{
  overrides = $overrides; overrides_checked = $ovCheck; node_options_set = ($nodeOpts.Count -gt 0)
  profile_has_stdio_mcpilot = ($profText -match 'command:\s*\$\{MICRO_NODE\}') -and ($profText -match 'MCPILOT_HOME\}/apps/server/dist/main.js')
  data = $data; predicted_effective = $predicted
  note = 'Live effective command/args from the running app are in D10 when the app is running.'
}

# ---------------------------------------------------------------- D04 + D05-D09 (helper, bundled Node)
$canon = $null
function Helper-Suite($res, $node, $cwd, $tag) {
  $o = [ordered]@{}
  $inv = Run-Helper $node @('inventory', '--resources', (Quote $res)) "$tag-inventory"
  $o.inventory_run = $inv.run; $o.inventory = $inv.result
  $c = $null; if ($inv.result -and $inv.result.canonical -and $inv.result.canonical.node) { $c = $inv.result.canonical }
  $n2 = if ($c) { $c.node } else { $node }; $m2 = if ($c) { $c.main } else { Join-Path $res 'runtime\mcpilot\apps\server\dist\main.js' }
  $sdk = Run-Helper $node @('session', '--node', (Quote $n2), '--main', (Quote $m2), '--cwd', (Quote $cwd), '--env', 'sdk', '--timeout', ($script:TimeoutSec * 1000)) "$tag-session-sdk"
  $o.session_sdk_run = $sdk.run; $o.session_sdk = $sdk.result
  $full = Run-Helper $node @('session', '--node', (Quote $n2), '--main', (Quote $m2), '--cwd', (Quote $cwd), '--env', 'full', '--timeout', ($script:TimeoutSec * 1000)) "$tag-session-full"
  $o.session_full_env_run = $full.run; $o.session_full_env = $full.result
  return $o
}
if (-not $d02ok -and -not $d02.stdout) {
  foreach ($id in @('D04', 'D05', 'D06', 'D07', 'D08', 'D09')) { Set-Test $id 'NOT-RUN' @{ reason = 'bundled node.exe did not run (D02)' } }
  $suite = $null
} else {
  $suite = Helper-Suite $Resources $NodeExe $BundleRoot 'main'
  $inv = $suite.inventory
  if ($inv -and $inv.canonical -and $inv.canonical.node) {
    # A subst/mapped/short-name path resolves to another real path; mask it too.
    $realRoot = "$($inv.canonical.node)" -ireplace '\\sidecar\\micro-agent\\_internal\\runtime\\node\\node\.exe$', ''
    if ($realRoot -ine $BundleRoot) { Add-Mask $realRoot '<BUNDLE_REAL>' }
  }
  if (-not $inv) { Set-Test 'D04' 'FAIL' @{ reason = 'helper did not produce a result'; run = $suite.inventory_run } }
  else {
    $nodeView = @{}
    foreach ($f in $inv.files) { $nodeView[$f.path] = $f }
    $diff = @()
    if ($E.tests.D01.inventory) {
      foreach ($r in $E.tests.D01.inventory.files) {
        $nv = $nodeView[$r.path]
        if ($r.exists -and $nv -and $nv.sha256_node -and $r.sha256 -and ($nv.sha256_node -ne $r.sha256)) { $diff += $r.path }
      }
    }
    $nodeProblems = @($inv.files | Where-Object { -not $_.match } | ForEach-Object { if ($_.exists -eq $false -or $_.error) { "missing or unreadable: $($_.path)" } else { "changed: $($_.path)" } })
    $d04 = if ($inv.d04.first_failure -or $diff.Count -or $nodeProblems.Count) { 'FAIL' } else { 'PASS' }
    Set-Test 'D04' $d04 @{ loader_checks = $inv.d04; node = $inv.node; canonical = $inv.canonical; files_as_node_reads_them = $nodeProblems
      content_differs_between_powershell_and_node = $diff
      hint = if ($diff.Count) { 'the same file reads differently in PowerShell and in Node: a content filter (DRM/encryption/AV) is likely changing what node.exe reads' } else { $null } }
  }
  $s = $suite.session_sdk
  if (-not $s) {
    foreach ($id in @('D05', 'D06', 'D07', 'D08', 'D09')) { Set-Test $id 'FAIL' @{ reason = 'helper session produced no result'; run = $suite.session_sdk_run } }
  } else {
    foreach ($id in @('D05', 'D06', 'D07', 'D08', 'D09')) {
      $st = $s.stages.$id
      $status = if ($null -eq $st) { 'NOT-RUN' } elseif ($st.ok) { 'PASS' } else { 'FAIL' }
      $detail = @{ stage = $st }
      if ($id -eq 'D05') { $detail.command = $s.command; $detail.args = $s.args; $detail.cwd = $s.cwd; $detail.env_keys = $s.env_keys; $detail.exit = $s.exit; $detail.fatal_code = $s.fatal_code; $detail.stderr = $s.stderr; $detail.stdout_non_json = $s.stdout_non_json; $detail.classification = $s.classification }
      Set-Test $id $status $detail
    }
    $f = $suite.session_full_env
    $E.tests['D05-full-env'] = [ordered]@{ status = if ($f -and -not $f.first_failure) { 'PASS' } elseif ($f) { 'FAIL' } else { 'NOT-RUN' }; first_failure = $f.first_failure; fatal_code = $f.fatal_code; classification = $f.classification
      note = 'same session with the full environment of this shell; a different result from D05-D09 means an environment variable matters' }
  }
  # an override that the backend would use gets its own session (H01/H02)
  if ($predicted.source -ne 'bundled runtime') {
    $ovNode = $NodeExe; $ovMain = $MainJs
    foreach ($c in $ovCheck.Keys) {
      if ($c -like 'MICRO_NODE*' -and $ovCheck[$c].backend_would_use_it) { $ovNode = $ovCheck[$c].value }
      if ($c -like 'MCPILOT_HOME*' -and $ovCheck[$c].backend_would_use_it -and -not $ovCheck[$c].is_bundled) { $ovMain = Join-Path $ovCheck[$c].value 'apps\server\dist\main.js' }
    }
    $ov = Run-Helper $NodeExe @('session', '--node', (Quote $ovNode), '--main', (Quote $ovMain), '--cwd', (Quote $BundleRoot), '--env', 'sdk', '--timeout', ($TimeoutSec * 1000)) 'override-session'
    $E.tests['D03-override-session'] = [ordered]@{ status = if ($ov.result -and -not $ov.result.first_failure) { 'PASS' } else { 'FAIL' }; command = $ovNode; main = $ovMain
      first_failure = $ov.result.first_failure; fatal_code = $ov.result.fatal_code; classification = $ov.result.classification; stderr = $ov.result.stderr }
  }
}

# ---------------------------------------------------------------- D10/D11 running desktop app
function Find-LiveBackend {
  $list = @()
  try { $list = @(Get-CimInstance Win32_Process -Filter "Name='micro-agent.exe'" -ErrorAction Stop) } catch { }
  foreach ($p in $list) {
    $parent = $null; try { $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)" -ErrorAction Stop } catch { }
    $port = $null
    try { $port = (Get-NetTCPConnection -State Listen -OwningProcess $p.ProcessId -ErrorAction Stop | Where-Object { $_.LocalAddress -eq '127.0.0.1' } | Select-Object -First 1).LocalPort } catch {
      $line = netstat -ano | Select-String ("LISTENING\s+" + $p.ProcessId + '$') | Select-Object -First 1
      if ($line -and ("$line" -match '127\.0\.0\.1:(\d+)')) { $port = [int]$Matches[1] }
    }
    $script:LivePids += $p.ProcessId; $script:LivePids += $p.ParentProcessId
    return [ordered]@{ pid = $p.ProcessId; path = $p.ExecutablePath; parent = if ($parent) { $parent.Name } else { $null }; parent_path = if ($parent) { $parent.ExecutablePath } else { $null }; port = $port
      same_bundle = ($p.ExecutablePath -and $p.ExecutablePath.ToLower().StartsWith($BundleRoot.ToLower()))
      children = @(Children-Of $p.ProcessId | ForEach-Object { $_.Name }) }
  }
  return $null
}
if ($SkipHost) {
  foreach ($id in @('D10', 'D11', 'D12', 'D13')) { Set-Test $id 'NOT-RUN' @{ reason = '-SkipHost' } }
} else {
  $live = Find-LiveBackend
  if (-not $live -or -not $live.port) {
    Set-Test 'D10' 'NOT-RUN' @{ reason = 'Micro Agent is not running (start MicroAgent.exe with reference-mcp and re-run to include D10/D11); D12 covers the same backend path'; live = $live }
    Set-Test 'D11' 'NOT-RUN' @{ reason = 'see D10' }
  } else {
    $base = "http://127.0.0.1:$($live.port)"
    $g = Http 'GET' "$base/v1/mcp" 30
    $sum = Mcp-Summary $g.body
    $okLive = ($sum.status -and $sum.status.connected -and $sum.status.tools -eq 6) -or ($sum.probe -and $sum.probe.connected -and $sum.probe.tools -eq 6)
    Set-Test 'D10' $(if ($okLive) { 'PASS' } elseif ($sum.parsed) { 'FAIL' } else { 'NOT-RUN' }) @{ live = $live; http_status = $g.status; via = $g.via; mcp = $sum; error = $g.error }
    $pr = Http 'POST' "$base/v1/mcp/probe" 60
    $sum2 = Mcp-Summary $pr.body
    Set-Test 'D11' $(if ($sum2.probe -and $sum2.probe.connected -and $sum2.probe.tools -eq 6) { 'PASS' } elseif ($sum2.parsed) { 'FAIL' } else { 'NOT-RUN' }) @{ http_status = $pr.status; mcp = $sum2; error = $pr.error }
  }
}

# ---------------------------------------------------------------- D12/D13 frozen backend replay
function Backend-Replay($sidecarExe, $dataDir, $profileArg, $tag) {
  $r = [ordered]@{ data_dir = $dataDir; profile_arg = $profileArg }
  $port = Free-Port; $r.port = $port
  $argList = @('serve', '--data-dir', (Quote $dataDir), '--no-web', '--host', '127.0.0.1', '--port', "$port", '--log-level', 'info')
  if ($profileArg) { $argList += @('--profile', $profileArg) }
  $o = Join-Path $script:LocalOnly "$tag.stdout.txt"; $e = Join-Path $script:LocalOnly "$tag.stderr.txt"
  try {
    $p = Start-Process -FilePath $sidecarExe -ArgumentList $argList -RedirectStandardOutput $o -RedirectStandardError $e -NoNewWindow -PassThru -ErrorAction Stop
    $null = $p.Handle; $script:OurPids += $p.Id; $r.pid = $p.Id
  } catch { $r.start_error = $_.Exception.Message; return $r }
  $deadline = (Get-Date).AddSeconds($script:HostWaitSec); $up = $false
  while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Id $p.Id -ErrorAction SilentlyContinue)) { break }
    $h = Http 'GET' "http://127.0.0.1:$port/healthz" 5
    if ($h.status -eq '200') { $up = $true; break }
    Start-Sleep -Milliseconds 700
  }
  $r.healthz_up = $up
  if ($up) {
    Start-Sleep -Seconds 3
    $g = Http 'GET' "http://127.0.0.1:$port/v1/mcp" 30; $r.mcp_initial = Mcp-Summary $g.body
    $pr = Http 'POST' "http://127.0.0.1:$port/v1/mcp/probe" 60; $r.mcp_probe = Mcp-Summary $pr.body
    $r.node_children_during = @(Children-Of $p.Id | ForEach-Object { $_.Name })
  }
  $kids = @(Children-Of $p.Id)
  Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
  foreach ($k in $kids) { Stop-Process -Id $k.ProcessId -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Seconds 2
  $left = @(); if (Get-Process -Id $p.Id -ErrorAction SilentlyContinue) { $left += $p.Id }
  foreach ($k in $kids) { if (Get-Process -Id $k.ProcessId -ErrorAction SilentlyContinue) { $left += $k.ProcessId } }
  $bundleOfSidecar = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $sidecarExe))
  $r.stray_stopped = Sweep $bundleOfSidecar $script:Started
  $r.left_running = $left
  $errText = "$(Read-Text $e)"
  $outText = "$(Read-Text $o)"
  $r.backend_log_lines = Fatal-Lines ("$errText`n$outText")
  $fm = [regex]::Match("$errText`n$outText", 'Fatal:\s*([A-Z_]+)'); $r.mcpilot_fatal_code = if ($fm.Success) { $fm.Groups[1].Value } else { $null }
  $pb = $r.mcp_probe.probe
  $r.connected = [bool]($pb -and $pb.connected -and $pb.tools -eq 6)
  $r.error = if ($pb) { $pb.error } elseif ($r.mcp_initial.status) { $r.mcp_initial.status.error } else { $null }
  return $r
}
if (-not $SkipHost) {
  $fresh = Join-Path $LocalCopyRoot ("data-new-" + $Stamp)
  New-Item -ItemType Directory -Force -Path $fresh | Out-Null
  $d12 = Backend-Replay $Sidecar $fresh 'reference-mcp' 'd12-backend'
  Set-Test 'D12' $(if ($d12.connected) { 'PASS' } elseif ($d12.healthz_up) { 'FAIL' } else { 'FAIL' }) @{ replay = $d12
    standalone_result = if ($suite -and $suite.session_sdk) { if ($suite.session_sdk.first_failure) { 'FAIL at ' + $suite.session_sdk.first_failure } else { 'PASS' } } else { 'NOT-RUN' }
    note = 'the real micro-agent.exe started by this script (same spawn code as the desktop app; only the Tauri parent differs). MCPilot stderr goes to the backend stderr and is captured here.' }
  if (-not $KeepCopies) { Remove-Item -LiteralPath $fresh -Recurse -Force -ErrorAction SilentlyContinue }

  if ($data.exists) {
    $copy = Join-Path $LocalCopyRoot ("data-copy-" + $Stamp)
    $rc = & robocopy $DataDir $copy /E /R:0 /W:0 /NFL /NDL /NJH /NJS /NP 2>&1
    $d13a = Backend-Replay $Sidecar $copy 'reference-mcp' 'd13-existing-data-reference-mcp'
    $d13b = Backend-Replay $Sidecar $copy $null 'd13-existing-data-active-profile'
    Set-Test 'D13' $(if ($d13a.connected) { 'PASS' } else { 'FAIL' }) @{ existing_data_reference_mcp = $d13a; existing_data_active_profile = $d13b; new_data_result = if ($d12.connected) { 'PASS' } else { 'FAIL' }
      note = 'run on a copy of the data folder; the original was not opened for writing. The copy is deleted afterwards unless -KeepCopies.' }
    if (-not $KeepCopies) { Remove-Item -LiteralPath $copy -Recurse -Force -ErrorAction SilentlyContinue }
  } else {
    Set-Test 'D13' 'NOT-RUN' @{ reason = 'no existing data folder' }
  }
}

# ---------------------------------------------------------------- D14 path parity
if ($SkipPathParity) { Set-Test 'D14' 'NOT-RUN' @{ reason = '-SkipPathParity' } }
else {
  $pb = Join-Path $LocalCopyRoot ("b" + $Stamp.Substring(9))
  $dst = Join-Path $pb 'MicroAgent'
  $rc = & robocopy $BundleRoot $dst /E /R:0 /W:0 /NFL /NDL /NJH /NJS /NP /XD data local-only 2>&1
  $res2 = Join-Path $dst 'sidecar\micro-agent\_internal'
  $node2 = Join-Path $res2 'runtime\node\node.exe'
  $o14 = [ordered]@{ copy_root = $dst; copy_path = Path-Traits $dst; robocopy_exit = $LASTEXITCODE }
  if ($expected) { $o14.inventory = Inventory $res2 }
  if (Test-Path -LiteralPath $node2) {
    $s14 = Helper-Suite $res2 $node2 $dst 'd14'
    $o14.d04_first_failure = $s14.inventory.d04.first_failure
    $o14.session_first_failure = if ($s14.session_sdk) { $s14.session_sdk.first_failure } else { 'no result' }
    $o14.session_fatal_code = $s14.session_sdk.fatal_code
    if (-not $SkipHost) {
      $fresh2 = Join-Path $LocalCopyRoot ("data-new2-" + $Stamp); New-Item -ItemType Directory -Force -Path $fresh2 | Out-Null
      $o14.backend = Backend-Replay (Join-Path $dst 'sidecar\micro-agent\micro-agent.exe') $fresh2 'reference-mcp' 'd14-backend'
      Remove-Item -LiteralPath $fresh2 -Recurse -Force -ErrorAction SilentlyContinue
    }
  } else { $o14.error = 'copy failed: node.exe missing in the copy' }
  $copyOk = ($o14.session_first_failure -eq $null) -and (-not $o14.backend -or $o14.backend.connected)
  $origOk = ($suite -and $suite.session_sdk -and -not $suite.session_sdk.first_failure) -and (-not $d12 -or $d12.connected)
  $o14.original_path_result = if ($origOk) { 'PASS' } else { 'FAIL' }
  $o14.local_copy_result = if ($copyOk) { 'PASS' } else { 'FAIL' }
  $o14.path_dependent = ($copyOk -and -not $origOk)
  Set-Test 'D14' $(if ($copyOk) { 'PASS' } else { 'FAIL' }) $o14
  if (-not $KeepCopies) { Remove-Item -LiteralPath $pb -Recurse -Force -ErrorAction SilentlyContinue }
}
Set-Test 'D15' 'NOT-RUN' @{ reason = 'no model provider call is made by this tool; MCP tool execution itself is D08' }

# ---------------------------------------------------------------- cleanup check and verdict
Start-Sleep -Seconds 1
$left = @($OurPids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
foreach ($p in $left) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
# Processes this run started indirectly (node.exe under a backend we stopped): created after this script started,
# from this bundle or from our local copies. A Micro Agent that was already running before the script is never touched.
$stray = @()
try {
  $stray = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
      $_.ExecutablePath -and $_.CreationDate -and ($_.CreationDate -gt $Started) -and ($_.ProcessId -ne $PID) -and
      ($LivePids -notcontains $_.ProcessId) -and ($LivePids -notcontains $_.ParentProcessId) -and
      ($_.ExecutablePath.ToLower().StartsWith($LocalCopyRoot.ToLower()) -or $_.ExecutablePath.ToLower().StartsWith($BundleRoot.ToLower())) })
} catch { }
foreach ($p in $stray) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
$E.cleanup = [ordered]@{ processes_started = $OurPids.Count; left_running_before_final_stop = $left
  indirect_left_running = @($stray | ForEach-Object { [ordered]@{ name = $_.Name; path = $_.ExecutablePath; parent_pid = $_.ParentProcessId } }) }

$order = @('D01', 'D02', 'D04', 'D05', 'D06', 'D07', 'D08', 'D09', 'D10', 'D11', 'D12', 'D13', 'D14')
$first = $null; foreach ($id in $order) { if ($E.tests[$id] -and $E.tests[$id].status -eq 'FAIL') { $first = $id; break } }
$cls = switch ($first) {
  'D01' { 'bundle integrity / extraction (files missing or changed on disk)' }
  'D02' { 'Runtime execution / OS policy / binary integrity' }
  'D04' { 'path security or content as Node reads it (loader would reject)' }
  'D05' { 'MCPilot startup / catalog / module / config' }
  'D06' { 'stdio framing / handshake / stdout / pipe' }
  'D07' { 'discovery / module registry / protocol' }
  'D08' { 'dispatch / tool schema / execution' }
  'D09' { 'process lifecycle (server did not exit after stdin close)' }
  'D10' { 'standalone OK, desktop app fails: host spawn / frozen environment / stdio lifecycle / effective config' }
  'D11' { 'standalone OK, desktop app re-probe fails: host spawn / frozen environment / effective config' }
  'D12' { 'standalone OK, frozen backend fails: host spawn / frozen environment / stdio lifecycle / effective config' }
  'D13' { 'new data OK, existing data fails: persisted profile / override / migration' }
  'D14' { 'path-dependent (fails at the original path too, see D14)' }
  default { 'no failure observed on this run' }
}
if ($first -eq 'D14' -and $E.tests.D14.path_dependent) { $cls = 'path-dependent startup failure: works from a plain local folder, fails at the original path' }
$codes = @()
if ($E.tests.D05 -and $E.tests.D05.fatal_code) { $codes += "standalone: $($E.tests.D05.fatal_code)" }
if ($d12 -and $d12.mcpilot_fatal_code) { $codes += "frozen backend: $($d12.mcpilot_fatal_code)" }
$E.verdict = [ordered]@{
  first_failure = $first; classification = $cls; mcpilot_fatal_codes = $codes
  host_error_text = if ($d12) { $d12.error } else { $null }
  statement = 'This is the result on this PC. RCA CONFIRMED needs the first failing code path, direct evidence and a control test to agree; see the diagnostic report.'
}
Save-Evidence

$sum = @()
$sum += "Micro Agent MCP diagnostic $ToolVersion  ($(Now))"
$sum += "candidate 1.0.0-rc.4 windows-x64 portable, build bb58c09"
$sum += "language mode: $($E.environment.language_mode); long paths enabled: $lp; bundle path length: $($BundleRoot.Length)"
foreach ($id in $E.tests.Keys) { $t = $E.tests[$id]; $sum += ("{0,-22} {1}" -f $id, $t.status) }
$sum += ''
$sum += "first failure : $first"
$sum += "classification: $cls"
if ($codes.Count) { $sum += "MCPilot code  : $($codes -join '; ')" }
if ($d12 -and $d12.error) { $sum += "host error    : $($d12.error)" }
$sum += ''
$sum += 'Submit MCP_RC4_DIAGNOSTIC_EVIDENCE.json and SUMMARY.txt. Do not submit the local-only folder.'
Set-Content -LiteralPath (Join-Path $OutDir 'SUMMARY.txt') -Value (Mask-Text ($sum -join "`r`n")) -Encoding UTF8
$map = @(); foreach ($p in $MaskPairs) { $map += "$($p[1]) = $($p[0])" }
Set-Content -LiteralPath (Join-Path $LocalOnly 'mask-map.txt') -Value ($map -join "`r`n") -Encoding UTF8
Write-Host ''
Write-Host (Mask-Text ($sum -join "`n"))
Write-Host ''
Write-Host "Output: $OutDir"
exit 0
