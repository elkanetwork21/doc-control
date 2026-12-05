# Dibuka oleh protocol handler editgw:// (lihat install-editgw.ps1).
# Menerima URI: editgw://open?path=<base64url path UNC>
param([Parameter(Mandatory = $true)][string]$Uri)

$ErrorActionPreference = "Stop"
$logFile = Join-Path $PSScriptRoot "open-editgw.log"

function Write-Log([string]$text) {
    try {
        Add-Content -LiteralPath $logFile -Encoding UTF8 `
            -Value ("{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $text)
    } catch { }
}

function Stop-WithMessage([string]$message) {
    Write-Log ("GAGAL: " + $message)
    try {
        $shell = New-Object -ComObject WScript.Shell
        [void]$shell.Popup(
            $message + "`n`nDetail lengkap: " + $logFile,
            35,
            "EditGateway - file tidak terbuka",
            48)
    } catch { }
    exit 1
}

Write-Log ("URI     : " + $Uri)

$marker = "path="
$index = $Uri.IndexOf($marker, [StringComparison]::OrdinalIgnoreCase)
if ($index -lt 0) { Stop-WithMessage "Link tidak memuat parameter path. Klik ulang tombol 'Buka file' di halaman pegawai." }

$token = $Uri.Substring($index + $marker.Length)
$amp = $token.IndexOf("&")
if ($amp -ge 0) { $token = $token.Substring(0, $amp) }
$token = [Uri]::UnescapeDataString($token)
$token = $token.Replace("-", "+").Replace("_", "/").TrimEnd("=")

switch ($token.Length % 4) {
    2 { $token += "==" }
    3 { $token += "=" }
}

try {
    $path = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($token))
} catch {
    Stop-WithMessage "Path di dalam link rusak dan tidak bisa dibaca. Klik ulang tombol 'Buka file'."
}

Write-Log ("Path    : " + $path)

$allowedFile = Join-Path $PSScriptRoot "allowed.txt"
if (-not (Test-Path -LiteralPath $allowedFile)) {
    Stop-WithMessage ("Helper belum lengkap: file allowed.txt tidak ada di " + $PSScriptRoot +
        ".`nJalankan ulang Pasang-EditGateway.cmd.")
}
$prefix = (Get-Content -LiteralPath $allowedFile -TotalCount 1).Trim().TrimEnd("\")
if (-not $prefix) {
    Stop-WithMessage ("allowed.txt kosong, jadi WORK-AREA tidak diketahui.`nJalankan ulang Pasang-EditGateway.cmd.")
}

# Hanya izinkan path di bawah share work area yang dikonfigurasi.
if (-not $path.StartsWith($prefix + "\", [StringComparison]::OrdinalIgnoreCase)) {
    Stop-WithMessage ("Path ini di luar WORK-AREA yang diizinkan:`n" + $path +
        "`n`nDiizinkan hanya di bawah:`n" + $prefix +
        "`n`nKalau share WORK-AREA pindah, jalankan ulang installer-nya.")
}
if ($path -match "(^|\\)\.\.(\\|$)") {
    Stop-WithMessage ("Path mengandung '..' sehingga ditolak: " + $path)
}

$exists = Test-Path -LiteralPath $path
Write-Log ("Ada?    : " + $exists)
if (-not $exists) {
    Stop-WithMessage ("Windows di PC ini tidak bisa membuka file berikut:`n" + $path +
        "`n`nKemungkinan penyebab:" +
        "`n- Belum login ke share NAS dengan akun Windows ini (coba buka path di atas lewat File Explorer)." +
        "`n- Sesi edit sudah kedaluwarsa atau file sudah dipindahkan." +
        "`n- Path WORK-AREA di helper beda dengan server (jalankan ulang installer).")
}

try {
    Start-Process -FilePath $path
} catch {
    Stop-WithMessage ("File bisa diakses tapi tidak ada aplikasi default untuk tipe file ini:`n" + $path +
        "`n`nBuka manual lewat File Explorer, atau pasang Word/Excel.")
}

Write-Log "OK: diteruskan ke aplikasi default"
exit 0
