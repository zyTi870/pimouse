param(
    [string]$PiIp = "192.168.1.104",
    [string]$PiUser = "pi",
    [string]$PiPassword = "raspberry",
    [string]$PiHostKey = "ssh-ed25519 255 SHA256:TvOIFUnv5CsE+fvTGa9pYyTTkdEm+3dRqqobExy7/mw"
)

Set-StrictMode -Version Latest

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

function Ensure-Putty {
    param([string]$Path, [string]$Url)
    if (Test-Path $Path) {
        return
    }
    & curl.exe -L -o $Path $Url | Out-Null
}

Ensure-Putty -Path ".\plink.exe" -Url "https://the.earth.li/~sgtatham/putty/0.83/w64/plink.exe"
Ensure-Putty -Path ".\pscp.exe" -Url "https://the.earth.li/~sgtatham/putty/0.83/w64/pscp.exe"

& .\plink.exe -V | Out-Null
& .\pscp.exe -V | Out-Null

Get-ChildItem -Path ".\pimouse_core",".\pi",".\pc" -Directory -Recurse -ErrorAction SilentlyContinue `
| Where-Object { $_.Name -eq "__pycache__" } `
| ForEach-Object { Remove-Item -Recurse -Force $_.FullName }

$remoteBase = "/home/$PiUser/pimouse"

& .\plink.exe -ssh -pw $PiPassword -batch -hostkey $PiHostKey "$PiUser@$PiIp" "mkdir -p $remoteBase/pimouse_core $remoteBase/pi $remoteBase/pc"

function Copy-File {
    param([string]$LocalPath, [string]$RemotePath)
    if (-not (Test-Path $LocalPath)) {
        throw "Missing local file: $LocalPath"
    }
    & .\pscp.exe -pw $PiPassword -batch -hostkey $PiHostKey $LocalPath "$PiUser@$PiIp`:$RemotePath" | Out-Null
}

$copyMap = @(
    @{ LocalPath = ".\pimouse_core\__init__.py";      RemotePath = "$remoteBase/pimouse_core/__init__.py" },
    @{ LocalPath = ".\pimouse_core\flow_odometry.py"; RemotePath = "$remoteBase/pimouse_core/flow_odometry.py" },
    @{ LocalPath = ".\pimouse_core\pose.py";          RemotePath = "$remoteBase/pimouse_core/pose.py" },
    @{ LocalPath = ".\pimouse_core\scale.py";         RemotePath = "$remoteBase/pimouse_core/scale.py" },
    @{ LocalPath = ".\pi\pose_server.py";             RemotePath = "$remoteBase/pi/pose_server.py" },
    @{ LocalPath = ".\pimouse.service";               RemotePath = "/home/$PiUser/pimouse.service" }
)

foreach ($item in $copyMap) {
    Copy-File -LocalPath $item.LocalPath -RemotePath $item.RemotePath
}

$cmd = @"
python3 -m pip install --user --upgrade pip setuptools wheel
python3 -m pip install --user --upgrade numpy opencv-python-headless --prefer-binary
python3 -m pip install --user --upgrade Adafruit_DHT --prefer-binary
python3 -m pip install --user --upgrade adafruit-blinka adafruit-circuitpython-dht --prefer-binary
python3 -m pip install --user --upgrade smbus2 --prefer-binary
python3 -c 'import cv2, numpy; print("cv2", cv2.__version__, "numpy", numpy.__version__)'
sudo mv /home/$PiUser/pimouse.service /etc/systemd/system/pimouse.service
sudo systemctl daemon-reload
sudo systemctl enable pimouse.service
sudo systemctl restart pimouse.service
systemctl is-active pimouse.service
"@

$cmd = ($cmd -split "`r?`n" | Where-Object { $_.Trim() -ne "" }) -join " ; "
& .\plink.exe -ssh -pw $PiPassword -batch -hostkey $PiHostKey "$PiUser@$PiIp" $cmd
