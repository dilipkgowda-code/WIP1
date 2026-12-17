$ErrorActionPreference = "Stop"

$repoRoot = $PSScriptRoot
$pythonCandidates = [System.Collections.Generic.List[string]]::new()
$envFile = Join-Path $repoRoot ".env"

if (Test-Path -LiteralPath $envFile) {
    $allowedSettings = @("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_USE_SSL")
    foreach ($line in Get-Content -LiteralPath $envFile) {
        $setting = $line.Trim()
        if (-not $setting -or $setting.StartsWith("#")) { continue }
        $parts = $setting -split "=", 2
        if ($parts.Count -ne 2) { continue }
        $name = $parts[0].Trim()
        if ($name -notin $allowedSettings) { continue }
        $value = $parts[1].Trim()
        if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
}

if ($env:LOCALAPPDATA) {
    foreach ($pythonRoot in @(
        (Join-Path $env:LOCALAPPDATA "Python"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python")
    )) {
        if (Test-Path -LiteralPath $pythonRoot) {
            Get-ChildItem -LiteralPath $pythonRoot -Directory -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending |
                ForEach-Object {
                    $candidate = Join-Path $_.FullName "python.exe"
                    if (Test-Path -LiteralPath $candidate) {
                        $pythonCandidates.Add($candidate)
                    }
                }
        }
    }
}

Get-Command python3.exe, python.exe -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -notmatch "\\WindowsApps\\" } |
    ForEach-Object { $pythonCandidates.Add($_.Source) }

$python = $pythonCandidates | Select-Object -First 1
if (-not $python) {
    throw "Python was not found. Install Python 3.10 or later, then run this script again."
}

$port = 8000
if ($env:PORT) {
    if (-not [int]::TryParse($env:PORT, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        throw "PORT must be a number from 1 to 65535."
    }
}

Push-Location $repoRoot
try {
    Write-Host "Using $python"
    & $python --version
    Write-Host "Starting the WIP prototype at http://127.0.0.1:$port/application-flow/login.html"
    Write-Host "Keep this window open while using the prototype. Press Ctrl+C to stop."
    & $python "application-flow/server.py"
    if ($LASTEXITCODE -ne 0) {
        throw "The prototype server exited with code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}

