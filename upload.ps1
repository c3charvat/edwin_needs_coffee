<#
.SYNOPSIS
    Upload the coffee controller to the Pico with mpremote.

.DESCRIPTION
    Copies only the files the program needs (skipping nanogui demos, unused drivers and
    fonts, docs and firmware images), then resets the board so boot.py and main.py run.
    Every file is syntax-checked with mpy-cross first, so a broken file is never uploaded.

    /settings.json on the board is never touched, so the saved setpoint and PID gains
    survive uploads. mpremote skips files that are already identical on the board.

    Connecting stops the running program; main.py turns the heater off when it exits.

.PARAMETER Port
    Serial port of the Pico, e.g. COM5. Defaults to auto-detect.

.PARAMETER NoReset
    Don't reset the board after uploading.

.PARAMETER Force
    Copy every file even if it is unchanged on the board.

.EXAMPLE
    .\upload.ps1

.EXAMPLE
    .\upload.ps1 -Port COM5 -NoReset
#>
[CmdletBinding()]
param(
    [string]$Port = "auto",
    [switch]$NoReset,
    [switch]$Force
)

# Failures are detected via exit codes and explicit throws. "Stop" would also turn any
# stderr output from native tools (e.g. pip notices) into terminating errors in PS 5.1.
$ErrorActionPreference = "Continue"

# Paths relative to the project root; uploaded to the same path on the board
$Files = @(
    "main.py"
    "boot.py"
    "color_setup.py"
    "config.py"
    "lib/autotune.py"
    "lib/buttons.py"
    "lib/settings.py"
    "lib/max/max31865.py"
    "lib/pid/__init__.py"
    "lib/pid/simple_pid.py"
    "lib/pythonNanoGui/drivers/ePaper2in9.py"
    "lib/pythonNanoGui/gui/core/__init__.py"
    "lib/pythonNanoGui/gui/core/colors.py"
    "lib/pythonNanoGui/gui/core/nanogui.py"
    "lib/pythonNanoGui/gui/core/writer.py"
    "lib/pythonNanoGui/gui/fonts/arial10.py"
    "lib/pythonNanoGui/gui/fonts/arial35.py"
    "lib/pythonNanoGui/gui/fonts/freesans20.py"
)

$Root = $PSScriptRoot
$Scripts = Join-Path $Root ".venv\Scripts"
$Python = Join-Path $Scripts "python.exe"
$MpRemote = Join-Path $Scripts "mpremote.exe"
$MpyCross = Join-Path $Scripts "mpy-cross.exe"

if (-not (Test-Path $Python)) {
    throw "No .venv found in $Root. Create it with: python -m venv .venv"
}
if (-not ((Test-Path $MpRemote) -and (Test-Path $MpyCross))) {
    Write-Host "Installing requirements into .venv..."
    & $Python -m pip install --quiet -r (Join-Path $Root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "pip install -r requirements.txt failed" }
}

# Check every file exists and compiles for MicroPython before touching the board
$missing = $Files | Where-Object { -not (Test-Path (Join-Path $Root $_)) }
if ($missing) {
    throw "Missing files:`n  $($missing -join "`n  ")"
}
$checkOut = Join-Path ([System.IO.Path]::GetTempPath()) "upload_check.mpy"
$failed = @()
foreach ($file in $Files) {
    & $MpyCross -o $checkOut (Join-Path $Root $file)
    if ($LASTEXITCODE -ne 0) { $failed += $file }
}
Remove-Item $checkOut -ErrorAction SilentlyContinue
if ($failed) {
    throw "MicroPython syntax errors in:`n  $($failed -join "`n  ")"
}
Write-Host "Syntax check passed ($($Files.Count) files)."

# Create the folders on the board, then copy each file to its exact path, all in one
# mpremote session. Without -f, mpremote skips files that are unchanged on the board.
$Dirs = $Files | ForEach-Object {
    $parts = $_.Split("/")
    for ($i = 1; $i -lt $parts.Count; $i++) { $parts[0..($i - 1)] -join "/" }
} | Sort-Object -Unique
$mkdirCode = "import os`nfor d in ($(($Dirs | ForEach-Object { "'$_'" }) -join ','),):`n    try:`n        os.mkdir(d)`n    except OSError:`n        pass"

$mpArgs = @("connect", $Port, "exec", $mkdirCode)
foreach ($file in $Files) {
    $cp = @("+", "fs", "cp")
    if ($Force) { $cp += "-f" }
    $mpArgs += $cp + @((Join-Path $Root $file), ":$file")
}
if (-not $NoReset) {
    $mpArgs += @("+", "reset")
}

Write-Host "Uploading to Pico ($Port)..."
& $MpRemote @mpArgs
if ($LASTEXITCODE -ne 0) {
    throw "mpremote failed (exit code $LASTEXITCODE). Is the Pico connected, and is MicroPico disconnected from it?"
}
Write-Host ("Upload complete." + $(if ($NoReset) { "" } else { " Board reset; main.py is starting." }))
