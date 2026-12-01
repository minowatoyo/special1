# Launch TradingView Desktop (Microsoft Store build) with the debug port on 127.0.0.1:9222 only.
# - The Store package cannot expose the debug port from WindowsApps, so it runs a local copy
#   in %LOCALAPPDATA%\tradingview-mcp\<package> (same workaround as tradingview-mcp tv_launch).
# - ELECTRON_RUN_AS_NODE (inherited from VS Code) makes TradingView.exe run as Node; it is removed.
# - Do not connect a broker account in this window.
$ErrorActionPreference = "Stop"
$pkg = Get-AppxPackage -Name "31178TradingViewInc.TradingView"
if (-not $pkg) { Write-Host "TradingView (Store) is not installed."; exit 1 }
$src = $pkg.InstallLocation
$cache = Join-Path $env:LOCALAPPDATA "tradingview-mcp"
$dst = Join-Path $cache (Split-Path $src -Leaf)
if (-not (Test-Path (Join-Path $dst "TradingView.exe"))) {
    if (Test-Path $cache) {
        Get-ChildItem $cache -Directory | Where-Object { $_.Name -like "31178TradingViewInc.TradingView_*" } | Remove-Item -Recurse -Force
    }
    New-Item -ItemType Directory -Force $dst | Out-Null
    Copy-Item (Join-Path $src "*") $dst -Recurse -Force
    Write-Host "Copied package to $dst"
}
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
Get-Process TradingView -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Start-Process (Join-Path $dst "TradingView.exe") -ArgumentList "--remote-debugging-port=9222"
for ($i = 0; $i -lt 20; $i++) {
    try {
        $v = Invoke-RestMethod "http://127.0.0.1:9222/json/version" -TimeoutSec 2
        Write-Host ("CDP ready: " + $v.Browser)
        Get-NetTCPConnection -State Listen -LocalPort 9222 | Select-Object LocalAddress, LocalPort | Format-Table
        exit 0
    } catch { Start-Sleep -Seconds 3 }
}
Write-Host "CDP did not become available."
exit 1
