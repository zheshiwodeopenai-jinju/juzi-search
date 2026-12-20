[CmdletBinding()]
param([string]$Python = "python")

$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    # Only the generated onedir bundle inside this project is replaced.
    & $Python -m PyInstaller --noconfirm --distpath ".\发行版" --workpath ".\build" ".\桔子搜索.spec"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)" }
    & $Python -B .\package_release.py --prepare
    if ($LASTEXITCODE -ne 0) { throw "Preparing manuals and notices failed ($LASTEXITCODE)" }
    Get-Item -LiteralPath ".\发行版\桔子搜索\桔子搜索.exe" | Select-Object -ExpandProperty FullName
}
finally {
    Pop-Location
}
