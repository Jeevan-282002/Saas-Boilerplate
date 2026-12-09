#!/usr/bin/env pwsh
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$CliScript = Join-Path $ScriptDir "scripts\saasforge_cli.py"

if (-not (Test-Path $CliScript)) {
    Write-Error "Could not find $CliScript"
    exit 1
}

function Find-Python {
    $venvPython = Join-Path $ScriptDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        return @{ Exe = $venvPython; Prefix = @() }
    }

    if (Get-Command "py" -ErrorAction SilentlyContinue) {
        & py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @{ Exe = "py"; Prefix = @("-3") }
        }
    }

    foreach ($cmd in @("python3", "python")) {
        if (Get-Command $cmd -ErrorAction SilentlyContinue) {
            & $cmd -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $cmd; Prefix = @() }
            }
        }
    }

    if (Get-Command "uv" -ErrorAction SilentlyContinue) {
        $uvPy = (& uv python find ">=3.8" 2>$null)
        if ($LASTEXITCODE -eq 0 -and $uvPy -and (Test-Path $uvPy)) {
            return @{ Exe = $uvPy; Prefix = @() }
        }
    }

    return $null
}

$python = Find-Python
if ($null -eq $python -and -not [Console]::IsInputRedirected) {
    $answer = Read-Host "Python 3.8+ is not installed. Attempt automatic installation now? [y/N]"
    if ($answer -match '^(y|yes)$') {
        if (Get-Command "winget" -ErrorAction SilentlyContinue) {
            Write-Host "Installing Python 3.13 via winget (approve Windows prompt if shown)..."
            & winget install -e --id Python.Python.3.13 --accept-package-agreements --accept-source-agreements
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
            $python = Find-Python
        }
        if ($null -eq $python) {
            Write-Host "Bootstrapping standalone Python 3.13 via uv..."
            Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
            $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
            & uv python install 3.13
            $python = Find-Python
        }
    }
}

if ($null -eq $python) {
    Write-Error "Python 3.8+ is required to run the SaaSForge setup CLI. Install Python 3 via 'winget install Python.Python.3.13' or https://www.python.org/downloads/ and retry."
    exit 1
}

$allArgs = @($python.Prefix) + @($CliScript) + @($args)
& $python.Exe @allArgs
exit $LASTEXITCODE
