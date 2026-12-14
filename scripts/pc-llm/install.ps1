# Installs the local AI tray switch on the gaming PC. Docs: docs/runbooks/setup-operations/pc-local-ai.md
# Run as the normal user; only the firewall step asks for elevation. Safe to run again.
param(
  [string]$Root = 'C:\llm',
  [string]$NasIp = '192.168.1.111',
  [int]$Port = 18100,
  [switch]$FirewallOnly
)
$ErrorActionPreference = 'Stop'
$ruleName = 'Local AI server (NAS only)'
$exe = Join-Path $Root 'llama.cpp\llama-server.exe'

if ($FirewallOnly) {
  # Every older rule for this program goes first: one broad allow would defeat the NAS-only scope.
  Get-NetFirewallApplicationFilter -Program $exe -ErrorAction SilentlyContinue | Get-NetFirewallRule | Remove-NetFirewallRule
  Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Profile Private -Program $exe `
    -Protocol TCP -LocalPort $Port -RemoteAddress $NasIp | Out-Null
  exit
}

$dir = Join-Path $Root 'server'
[void](New-Item -ItemType Directory -Force $dir)
Copy-Item (Join-Path $PSScriptRoot 'local-ai.ps1') $dir -Force

$keyFile = Join-Path $dir 'api-key.txt'
if (-not (Test-Path $keyFile)) {
  $bytes = New-Object byte[] 32
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  $rng.GetBytes($bytes); $rng.Dispose()
  [IO.File]::WriteAllText($keyFile, (-join ($bytes | ForEach-Object { $_.ToString('x2') })))
}
& icacls.exe $keyFile /inheritance:r /grant:r "${env:USERNAME}:(R,W)" 'SYSTEM:(F)' | Out-Null

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in [Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Startup')) {
  $lnk = $shell.CreateShortcut((Join-Path $folder 'Local AI.lnk'))
  $lnk.TargetPath = Join-Path $env:SystemRoot 'System32\conhost.exe'   # --headless: no console window flashes up
  $lnk.Arguments = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$dir\local-ai.ps1`""
  $lnk.WorkingDirectory = $dir
  $lnk.Save()
}

Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList @(
  '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-FirewallOnly', '-Root', "`"$Root`"", '-NasIp', $NasIp, '-Port', $Port)
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) { throw 'The firewall rule was not created. Run the script again and accept the prompt.' }
"Installed. Start it from the Start menu: Local AI"
