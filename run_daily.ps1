# Daily run: check the Kite login, fetch the candles, upload them and start the Databricks job.
# Windows Task Scheduler runs this file after market close.

Set-Location $PSScriptRoot
$Python = ".\.venv\Scripts\python.exe"

function Stop-Run($Message) {
    Write-Host "`nSTOPPED: $Message" -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

# Kite CLI has no status command, so ask for a few candles of one share (RELIANCE) and see if it works
function Get-KiteStatus {
    $from = (Get-Date).AddDays(-7).ToString("yyyy-MM-dd")
    $to = (Get-Date).ToString("yyyy-MM-dd")
    $output = kite --json historical candles --instrument-token 738561 --interval day `
        --from "$from 00:00:00" --to "$to 23:59:59" 2>&1
    if ($LASTEXITCODE -eq 0) { return "ok" }
    $text = ($output | ForEach-Object { "$_" }) -join " "
    if ($text -like "*kite auth login*") { return "login needed" }
    return "error: $text"
}

$status = Get-KiteStatus
if ($status -eq "login needed") {
    Write-Host "Kite login has expired. Please log in below."
    kite auth login
    $status = Get-KiteStatus
}
if ($status -ne "ok") { Stop-Run "Kite is not ready ($status)." }
Write-Host "Kite login is fine."

# --years 10 keeps the full history, because every upload replaces the whole file
& $Python fetch_data.py --source kite --years 10
if ($LASTEXITCODE -ne 0) { Stop-Run "The fetch failed, so nothing was uploaded." }

& $Python upload_data.py
if ($LASTEXITCODE -ne 0) { Stop-Run "The upload or the job start failed. See the message above." }
