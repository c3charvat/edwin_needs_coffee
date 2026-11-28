<#
.SYNOPSIS
    Run the on-target test suite on the Pico.

.DESCRIPTION
    Uploads the app (via upload.ps1, without restarting it) and the tests in tests/, then
    runs tests/run.py on the board over mpremote and streams the results.

    Logic tests and read-only hardware tests (MAX31865, buttons at rest, display) always
    run. Tests that need a person or switch the heater are opt-in.

    The app is stopped while the tests run and the heater is held off. Reset the board
    afterwards to start the app again.

.PARAMETER Port
    Serial port of the Pico, e.g. COM5. Defaults to auto-detect.

.PARAMETER Interactive
    Also run tests that ask you to press each button and to look at the display/SSR LED.

.PARAMETER Relay
    Also run the test that switches the heater SSR on for a moment.
    Disconnect the heater's mains supply first.

.PARAMETER SkipUpload
    Don't upload the app first (tests are still uploaded).

.PARAMETER LogicOnly
    Run only the logic tests (no hardware needed - works on a bare Pico).

.EXAMPLE
    .\run_tests.ps1

.EXAMPLE
    .\run_tests.ps1 -LogicOnly

.EXAMPLE
    .\run_tests.ps1 -Interactive -Relay
#>
[CmdletBinding()]
param(
    [string]$Port = "auto",
    [switch]$Interactive,
    [switch]$Relay,
    [switch]$SkipUpload,
    [switch]$LogicOnly
)

# Failures are detected via exit codes and explicit throws (see upload.ps1)
$ErrorActionPreference = "Continue"

$Root = $PSScriptRoot
$Scripts = Join-Path $Root ".venv\Scripts"
$MpRemote = Join-Path $Scripts "mpremote.exe"
$MpyCross = Join-Path $Scripts "mpy-cross.exe"

if (-not $SkipUpload) {
    & (Join-Path $Root "upload.ps1") -Port $Port -NoReset
}
if (-not ((Test-Path $MpRemote) -and (Test-Path $MpyCross))) {
    throw "mpremote/mpy-cross missing. Run: .\.venv\Scripts\python -m pip install -r requirements.txt"
}

$TestFiles = Get-ChildItem (Join-Path $Root "tests") -Filter *.py | Sort-Object Name
$checkOut = Join-Path ([System.IO.Path]::GetTempPath()) "run_tests_check.mpy"
foreach ($file in $TestFiles) {
    & $MpyCross -o $checkOut $file.FullName
    if ($LASTEXITCODE -ne 0) {
        Remove-Item $checkOut -ErrorAction SilentlyContinue
        throw "MicroPython syntax error in tests\$($file.Name)"
    }
}
Remove-Item $checkOut -ErrorAction SilentlyContinue

if ($Relay) {
    Write-Warning "The relay test switches the heater SSR. Make sure the heater's mains supply is disconnected."
    $answer = Read-Host "Continue? (y/N)"
    if ($answer -notmatch '^[yY]') { throw "Cancelled." }
}

$py = @{ $true = "True"; $false = "False" }
$mkdirCode = "import os`ntry:`n    os.mkdir('tests')`nexcept OSError:`n    pass"
$runCode = "import tests.run`ntests.run.main(interactive=$($py[[bool]$Interactive]), relay=$($py[[bool]$Relay]), hardware=$($py[-not $LogicOnly]))"

$mpArgs = @("connect", $Port, "exec", $mkdirCode)
foreach ($file in $TestFiles) {
    $mpArgs += @("+", "fs", "cp", $file.FullName, ":tests/$($file.Name)")
}
$mpArgs += @("+", "exec", $runCode)

Write-Host "Running on-target tests ($Port)..."
& $MpRemote @mpArgs
$code = $LASTEXITCODE
Write-Host ""
if ($code -ne 0) {
    Write-Host "TESTS FAILED (mpremote exit code $code)" -ForegroundColor Red
}
else {
    Write-Host "ALL TESTS PASSED" -ForegroundColor Green
}
Write-Host "The app is stopped. Reset the board to start it: .\.venv\Scripts\mpremote reset"
exit $code
