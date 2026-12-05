# Pasang protocol handler editgw:// untuk user saat ini (tanpa admin).
# Jalankan sekali:  powershell -ExecutionPolicy Bypass -File install-editgw.ps1 -WorkArea '\\NAS\WORK-AREA'
param(
    [Parameter(Mandatory = $true)]
    [string]$WorkArea
)

$ErrorActionPreference = "Stop"

$WorkArea = $WorkArea.Trim().TrimEnd("\")
if ($WorkArea -notmatch '^(\\\\[^\\]+\\[^\\]+|[A-Za-z]:)$') {
    throw "WorkArea harus UNC share (\\NAS\WORK-AREA) atau drive (W:)."
}

$target = Join-Path $env:LOCALAPPDATA "EditGateway"
New-Item -ItemType Directory -Force -Path $target | Out-Null

Copy-Item -LiteralPath (Join-Path $PSScriptRoot "open-editgw.ps1") `
    -Destination (Join-Path $target "open-editgw.ps1") -Force
# ASCII aman untuk path UNC; script pembuka membacanya sebagai teks biasa.
Set-Content -LiteralPath (Join-Path $target "allowed.txt") -Value $WorkArea -Encoding ASCII

$script = Join-Path $target "open-editgw.ps1"
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
if (-not (Test-Path -LiteralPath $powershell)) { $powershell = "powershell.exe" }
$command = '"' + $powershell + '" -NoProfile -NoLogo -ExecutionPolicy Bypass -WindowStyle Hidden -File "' +
    $script + '" "%1"'

New-Item -Path "HKCU:\Software\Classes\editgw" -Force | Out-Null
Set-Item -Path "HKCU:\Software\Classes\editgw" -Value "EditGateway"
New-ItemProperty -Path "HKCU:\Software\Classes\editgw" -Name "URL Protocol" `
    -Value "" -PropertyType String -Force | Out-Null
New-Item -Path "HKCU:\Software\Classes\editgw\DefaultIcon" -Force | Out-Null
Set-Item -Path "HKCU:\Software\Classes\editgw\DefaultIcon" -Value "imageres.dll,3"
New-Item -Path "HKCU:\Software\Classes\editgw\shell\open\command" -Force | Out-Null
Set-Item -Path "HKCU:\Software\Classes\editgw\shell\open\command" -Value $command

# Verifikasi: pastikan registry benar-benar terbaca lagi dan script ada.
$registered = (Get-ItemProperty -Path "HKCU:\Software\Classes\editgw\shell\open\command").'(default)'
if (-not $registered -or -not (Test-Path -LiteralPath $script)) {
    throw "Registrasi editgw:// gagal ditulis ke HKCU. Jalankan installer tanpa 'Run as administrator'."
}

Write-Host ""
Write-Host "editgw:// terpasang untuk $env:USERNAME."
Write-Host "Work area : $WorkArea"
Write-Host "Script    : $script"
Write-Host "Registry  : $registered"
Write-Host "Log       : $(Join-Path $target 'open-editgw.log')"
Write-Host ""
