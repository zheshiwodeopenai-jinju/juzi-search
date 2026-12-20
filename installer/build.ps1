[CmdletBinding()]
param(
    [Parameter(Mandatory=$true, Position=0)][string]$Zip,
    [Parameter(Mandatory=$true, Position=1)][string]$Exe
)

# ASCII source for both Windows PowerShell 5.1 and PowerShell 7.
$ErrorActionPreference = "Stop"
$inputFile = Get-Item -LiteralPath $Zip
$outputFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Exe)
if ($inputFile.PSIsContainer -or $inputFile.Extension -ine ".zip") { throw "Expected a ZIP file." }
if ([IO.Path]::GetExtension($outputFile) -ine ".exe") { throw "Expected an .exe output path." }
if (Test-Path -LiteralPath $outputFile) { throw "Output already exists. Choose a new file name." }
$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$work = Join-Path ([IO.Path]::GetTempPath()) ("JuziBuild-" + [guid]::NewGuid().ToString("N"))
[void][IO.Directory]::CreateDirectory($work)
try {
    # Give csc a simple resource name even when the supplied path contains a comma.
    $payload = Join-Path $work "payload.zip"
    [IO.File]::Copy($inputFile.FullName, $payload)
    $digest = Join-Path $work "payload.sha256"
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($payload)
    try { [IO.File]::WriteAllText($digest, [BitConverter]::ToString($sha.ComputeHash($stream)).Replace("-", "")) }
    finally { $stream.Dispose(); $sha.Dispose() }
    $tempExe = Join-Path $work "Setup.exe"
    $icon = Join-Path $PSScriptRoot "..\app.ico"
    $arguments = @(
        "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/reference:System.IO.Compression.dll", "/reference:System.Drawing.dll",
        "/reference:System.Windows.Forms.dll", "/reference:Microsoft.CSharp.dll",
        "/win32manifest:$PSScriptRoot\setup.manifest",
        "/resource:$payload,payload.zip", "/resource:$digest,payload.sha256", "/out:$tempExe"
    )
    if (Test-Path -LiteralPath $icon) { $arguments += "/win32icon:$icon" }
    & $compiler @arguments "$PSScriptRoot\Setup.cs"
    if ($LASTEXITCODE -ne 0) { throw "C# compilation failed ($LASTEXITCODE)." }
    $check = Start-Process -FilePath $tempExe -ArgumentList "--verify" -Wait -PassThru -WindowStyle Hidden
    if ($check.ExitCode -ne 0) { throw "Package verification failed ($($check.ExitCode)). Check contents and paths." }
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($outputFile))
    [IO.File]::Move($tempExe, $outputFile)
    Get-Item -LiteralPath $outputFile | Select-Object -ExpandProperty FullName
}
finally {
    # Remove only files created by this invocation. Never recurse into a supplied path.
    foreach ($name in "payload.zip", "payload.sha256", "Setup.exe") {
        [IO.File]::Delete((Join-Path $work $name))
    }
    [IO.Directory]::Delete($work)
}
