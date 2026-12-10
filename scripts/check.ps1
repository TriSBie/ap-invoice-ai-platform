# PowerShell 5.1 compatible quality gate runner for finance-ai-lab.
# Usage: .\scripts\check.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvScripts = Join-Path $ProjectRoot ".venv\Scripts"

function Resolve-Tool {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name
    )

    $venvExe = Join-Path $VenvScripts "$Name.exe"
    if (Test-Path -LiteralPath $venvExe) {
        return $venvExe
    }

    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -ne $cmd) {
        return $cmd.Source
    }

    Write-Error "Required tool '$Name' was not found in .venv\Scripts or PATH."
}

function Invoke-Gate {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StepLabel,
        [Parameter(Mandatory = $true)]
        [string]$Executable,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    Write-Host ""
    Write-Host "[$StepLabel] $Executable $($Arguments -join ' ')" -ForegroundColor Cyan
    & $Executable @Arguments
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        Write-Host "[FAIL] $StepLabel exited with code $exitCode" -ForegroundColor Red
        exit $exitCode
    }
    Write-Host "[PASS] $StepLabel" -ForegroundColor Green
}

$Ruff = Resolve-Tool -Name "ruff"
$Mypy = Resolve-Tool -Name "mypy"
$Pytest = Resolve-Tool -Name "pytest"

Push-Location -LiteralPath $ProjectRoot
try {
    Invoke-Gate -StepLabel "1/4 Ruff Lint"   -Executable $Ruff   -Arguments @("check", "src", "tests")
    Invoke-Gate -StepLabel "2/4 Ruff Format" -Executable $Ruff   -Arguments @("format", "--check", "src", "tests")
    Invoke-Gate -StepLabel "3/4 Mypy Strict" -Executable $Mypy   -Arguments @("src", "tests")
    Invoke-Gate -StepLabel "4/4 Pytest"      -Executable $Pytest -Arguments @("-v")

    Write-Host ""
    Write-Host "[ALL CHECKS PASSED]" -ForegroundColor Green
}
finally {
    Pop-Location
}
