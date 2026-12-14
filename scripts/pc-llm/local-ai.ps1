# Tray switch for the local AI server on the gaming PC. Docs: docs/runbooks/setup-operations/pc-local-ai.md
param(
  [string]$Root = 'C:\llm',
  [string]$LanIp = '192.168.1.39',
  [int]$Port = 18100,
  [int]$IdleSeconds = 600
)
$ErrorActionPreference = 'Stop'
$dir = Join-Path $Root 'server'
$exe = Join-Path $Root 'llama.cpp\llama-server.exe'
$log = Join-Path $dir 'server.log'
$stateFile = Join-Path $dir 'state.txt'
$keyFile = Join-Path $dir 'api-key.txt'
$model = Join-Path $Root 'models\gemma-4-26B-A4B\gemma-4-26B-A4B-it-UD-IQ4_XS.gguf'

$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\LocalAiTray', [ref]$created)
if (-not $created) { exit }

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Namespace Native -Name Icons -MemberDefinition '[DllImport("user32.dll")] public static extern bool DestroyIcon(System.IntPtr h);'

# Without these three, Windows keeps part of the model in slow shared memory.
$env:GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM = '1'
$env:GGML_VK_FORCE_MAX_ALLOCATION_SIZE = '134217728'
$env:GGML_VK_SUBALLOCATION_BLOCK_SIZE = '134217728'

$script:server = $null
$script:wanted = -not ((Test-Path $stateFile) -and ((Get-Content $stateFile -TotalCount 1) -eq 'off'))
$script:retryAt = [datetime]::MinValue
$script:fails = 0
$script:shown = ''

function Get-LeftoverServer {
  Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" |
    Where-Object { $_.ExecutablePath -eq $exe -and $_.CommandLine -match "--port $Port\b" }
}

function Start-Server {
  if (-not (Get-NetIPAddress -IPAddress $LanIp -ErrorAction SilentlyContinue)) { return }   # network not up yet
  if ((Test-Path $log) -and (Get-Item $log).Length -gt 5MB) { Move-Item $log "$log.old" -Force }
  $psi = New-Object System.Diagnostics.ProcessStartInfo $exe
  $psi.Arguments = "-m `"$model`" -a gemma-4 --host 127.0.0.1,$LanIp --port $Port --api-key-file `"$keyFile`" --no-ui " +
    "--device Vulkan0 -np 1 --jinja --reasoning off -c 32768 -ngl 99 --load-mode none --cache-ram 1024 --sleep-idle-seconds $IdleSeconds " +
    "--temp 1.0 --top-p 0.95 --top-k 64 --min-p 0 --log-file `"$log`""
  $psi.WorkingDirectory = $dir
  $psi.UseShellExecute = $false
  $psi.CreateNoWindow = $true
  $script:server = [System.Diagnostics.Process]::Start($psi)
}

function Stop-Server {
  if ($script:server -and -not $script:server.HasExited) {
    $script:server.Kill()
    [void]$script:server.WaitForExit(10000)
  }
  $script:server = $null
}

function Get-ServerState {
  if (-not $script:wanted) { return 'off' }
  if (-not $script:server -or $script:server.HasExited) { return 'down' }
  try {
    $r = [Net.WebRequest]::Create("http://127.0.0.1:$Port/props")
    $r.Timeout = 1500
    $r.Headers.Add('Authorization', "Bearer $((Get-Content $keyFile -TotalCount 1).Trim())")
    $resp = $r.GetResponse()
    $text = (New-Object System.IO.StreamReader($resp.GetResponseStream())).ReadToEnd()
    $resp.Close()
    if ($text -match '"is_sleeping"\s*:\s*true') { return 'idle' }
    return 'ready'
  } catch { return 'loading' }
}

function Set-TrayIcon([string]$state) {
  if ($state -eq $script:shown) { return }
  $script:shown = $state
  $look = @{
    off     = @([System.Drawing.Color]::Gray, 'off')
    down    = @([System.Drawing.Color]::Firebrick, 'not running, see the log')
    loading = @([System.Drawing.Color]::Orange, 'loading')
    ready   = @([System.Drawing.Color]::LimeGreen, 'on, model loaded')
    idle    = @([System.Drawing.Color]::SeaGreen, 'on, graphics memory free')
  }[$state]
  $bmp = New-Object System.Drawing.Bitmap 32, 32
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.SmoothingMode = 'AntiAlias'
  $brush = New-Object System.Drawing.SolidBrush $look[0]
  $g.FillEllipse($brush, 1, 1, 30, 30)
  $font = New-Object System.Drawing.Font('Segoe UI', 12, [System.Drawing.FontStyle]::Bold)
  $g.DrawString('AI', $font, [System.Drawing.Brushes]::White, 3, 4)
  $g.Dispose(); $brush.Dispose(); $font.Dispose()
  $handle = $bmp.GetHicon()
  $old = $tray.Icon
  $tray.Icon = [System.Drawing.Icon]::FromHandle($handle)
  if ($old) { [void][Native.Icons]::DestroyIcon($old.Handle) }
  $bmp.Dispose()
  $tray.Text = "Local AI: $($look[1])"
  $status.Text = "Local AI: $($look[1])"
  $toggle.Text = if ($script:wanted) { 'Turn off' } else { 'Turn on' }
}

function Switch-Server {
  $script:wanted = -not $script:wanted
  Set-Content $stateFile $(if ($script:wanted) { 'on' } else { 'off' }) -Encoding ascii
  $script:fails = 0
  $script:retryAt = [datetime]::MinValue
  if (-not $script:wanted) { Stop-Server }
  Update-Tray
}

function Update-Tray {
  if ($script:wanted -and (-not $script:server -or $script:server.HasExited) -and (Get-Date) -ge $script:retryAt) {
    if ($script:server) { $script:fails++ }
    Start-Server
    $script:retryAt = (Get-Date).AddSeconds([math]::Min(300, 10 * [math]::Pow(2, $script:fails)))
  }
  $s = Get-ServerState
  if ($s -in 'ready', 'idle') { $script:fails = 0 }
  Set-TrayIcon $s
}

$tray = New-Object System.Windows.Forms.NotifyIcon
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$status = $menu.Items.Add('Local AI')
$status.Enabled = $false
$toggle = $menu.Items.Add('Turn off')
$toggle.add_Click({ Switch-Server })
$menu.Items.Add('Open chat').add_Click({ Start-Process 'https://chat.example.com' })
$menu.Items.Add('Open log').add_Click({ if (Test-Path $log) { Start-Process notepad.exe "`"$log`"" } })
[void]$menu.Items.Add('-')
$menu.Items.Add('Exit (stops the server)').add_Click({ [System.Windows.Forms.Application]::Exit() })
$tray.ContextMenuStrip = $menu
$tray.add_MouseClick({ if ($_.Button -eq 'Left') { Switch-Server } })
$tray.Visible = $true

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 3000
$timer.add_Tick({ try { Update-Tray } catch { Add-Content (Join-Path $dir 'tray-errors.log') "$(Get-Date -Format s) $_" } })

try {
  Get-LeftoverServer | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  try { Update-Tray } catch { Add-Content (Join-Path $dir 'tray-errors.log') "$(Get-Date -Format s) $_" }
  $timer.Start()
  [System.Windows.Forms.Application]::Run()
} finally {
  $timer.Stop()
  Stop-Server
  $tray.Visible = $false
  $tray.Dispose()
  $mutex.ReleaseMutex()
}
