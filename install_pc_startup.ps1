Set-StrictMode -Version Latest

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$startupDir = [Environment]::GetFolderPath("Startup")
$cmdPath = Join-Path $startupDir "PiMousePoseViz.cmd"
$ps1Path = Join-Path $here "start_pc_viz.ps1"

New-Item -ItemType Directory -Path $startupDir -Force | Out-Null
if (-not (Test-Path $ps1Path)) {
    throw "start_pc_viz.ps1 not found: $ps1Path"
}

$content = "@echo off`r`n" +
    "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$ps1Path`"`r`n"

New-Item -ItemType File -Path $cmdPath -Force | Out-Null
Set-Content -Path $cmdPath -Value $content -Encoding ASCII
