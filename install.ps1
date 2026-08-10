[CmdletBinding()]
param(
    [switch]$Dev
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$UploaderVenv = Join-Path $ProjectRoot ".venv"
$UploaderPython = Join-Path $UploaderVenv "Scripts\python.exe"

if (-not (Test-Path -LiteralPath $UploaderPython)) {
    python -m venv $UploaderVenv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the virtual environment (exit code $LASTEXITCODE)."
    }
}

& $UploaderPython -m pip install --disable-pip-version-check --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "Could not upgrade pip (exit code $LASTEXITCODE)."
}
if ($Dev) {
    & $UploaderPython -m pip install --disable-pip-version-check -e "$ProjectRoot[dev]"
} else {
    & $UploaderPython -m pip install --disable-pip-version-check -e $ProjectRoot
}
if ($LASTEXITCODE -ne 0) {
    throw "Could not install the uploader (exit code $LASTEXITCODE)."
}

Write-Host "Installed successfully. Run:"
Write-Host "  $ProjectRoot\bili-img.cmd --help"
Write-Host "  $ProjectRoot\bili-img.cmd auth set"
