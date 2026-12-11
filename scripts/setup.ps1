$ErrorActionPreference = "Continue"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

function Write-Info($msg) { Write-Host "[INFO] $msg" -ForegroundColor Cyan }
function Write-Skip($msg) { Write-Host "[SKIP] $msg" -ForegroundColor Green }
function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Yellow }

function Find-Python312 {
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $exe = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe.Trim())) {
            return $exe.Trim()
        }
    }

    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "C:\Python312\python.exe",
        "C:\Program Files\Python312\python.exe"
    )
    foreach ($path in $candidates) {
        if (Test-Path $path) {
            $ver = (& $path --version 2>&1) | Out-String
            if ($ver -match "Python 3\.12\.") {
                return $path
            }
        }
    }

    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) {
        $ver = (& $pythonCmd.Source --version 2>&1) | Out-String
        if ($ver -match "Python 3\.12\.") {
            return $pythonCmd.Source
        }
    }

    return $null
}

function Install-Python312 {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Info "Installing Python 3.12 via winget..."
        & winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements --scope user
        $found = Find-Python312
        if ($found) { return $found }
    }

    Write-Host "[ERROR] Python 3.12 is required but was not found." -ForegroundColor Red
    Write-Host "[ERROR] Install Python 3.12 and rerun setup.bat." -ForegroundColor Red
    exit 1
}

function Find-Ollama {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe",
        "C:\Program Files\Ollama\ollama.exe"
    )
    foreach ($path in $candidates) {
        if (Test-Path $path) {
            return $path
        }
    }
    return $null
}

function Install-Ollama {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Info "Installing Ollama via winget..."
        & winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements
        $found = Find-Ollama
        if ($found) { return $found }
    }

    Write-Info "Downloading OllamaSetup.exe..."
    $installer = Join-Path $env:TEMP "OllamaSetup.exe"
    Invoke-WebRequest -Uri "https://ollama.com/download/OllamaSetup.exe" -OutFile $installer
    Write-Info "Installing Ollama silently..."
    $proc = Start-Process -FilePath $installer -ArgumentList "/VERYSILENT /NORESTART" -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        Write-Host "[ERROR] Ollama installer exited with code $($proc.ExitCode)." -ForegroundColor Red
        exit 1
    }

    $found = Find-Ollama
    if (-not $found) {
        Write-Host "[ERROR] Ollama installation completed, but ollama.exe could not be found." -ForegroundColor Red
        exit 1
    }
    return $found
}

function Test-OllamaRunning {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

# 1. Python 3.12
Write-Step "1/6 Checking Python 3.12"
$Python312 = Find-Python312
if ($Python312) {
    $pyVer = ((& $Python312 --version 2>&1) | Out-String).Trim()
    Write-Skip "Python 3.12 already installed ($pyVer at $Python312)."
} else {
    $Python312 = Install-Python312
    Write-Info "Installed Python 3.12 at $Python312."
}

# 2. Virtual Environment (.venv)
Write-Step "2/6 Checking Python 3.12 Virtual Environment (.venv)"
$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (Test-Path $VenvPython) {
    $venvVer = ((& $VenvPython --version 2>&1) | Out-String).Trim()
    if ($venvVer -match "Python 3\.12\.") {
        Write-Skip "Virtual environment (.venv) already exists ($venvVer)."
    } else {
        Write-Info "Existing .venv uses $venvVer; recreating with Python 3.12..."
        Remove-Item $VenvDir -Recurse -Force
        & $Python312 -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] Failed to create .venv." -ForegroundColor Red; exit 1 }
    }
} else {
    Write-Info "Creating .venv using Python 3.12..."
    & $Python312 -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] Failed to create .venv." -ForegroundColor Red; exit 1 }
}

# 3. Python Packages
Write-Step "3/6 Checking Python Dependencies (requirements.txt)"
$ReqFile = Join-Path $ProjectRoot "requirements.txt"
$requiredSpecs = @(Get-Content $ReqFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("#") })
$installedRaw = & $VenvPython -m pip --disable-pip-version-check list --format=freeze 2>$null
$installedFreeze = @($installedRaw | ForEach-Object { $_.ToString().Trim().ToLowerInvariant() })

$missingSpecs = @()
foreach ($spec in $requiredSpecs) {
    if ($installedFreeze -notcontains $spec.ToLowerInvariant()) {
        $missingSpecs += $spec
    }
}

if ($missingSpecs.Count -eq 0) {
    Write-Skip "All $($requiredSpecs.Count) required Python packages are already installed in .venv."
} else {
    Write-Info "Installing $($missingSpecs.Count) required Python packages into .venv..."
    & $VenvPython -m pip --disable-pip-version-check install -r $ReqFile
    if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] pip install failed." -ForegroundColor Red; exit 1 }
}

$DevReqFile = Join-Path $ProjectRoot "requirements-dev.txt"
if (Test-Path $DevReqFile) {
    Write-Info "Installing development and test requirements..."
    & $VenvPython -m pip --disable-pip-version-check install -r $DevReqFile
    if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] development/test pip install failed." -ForegroundColor Red; exit 1 }
}

# 4. Ollama
Write-Step "4/6 Checking Ollama"
$OllamaExe = Find-Ollama
if ($OllamaExe) {
    Write-Skip "Ollama is already installed ($OllamaExe)."
} else {
    $OllamaExe = Install-Ollama
    Write-Info "Installed Ollama at $OllamaExe."
}

# 5. Start Ollama Server & Pull gemma3:1b
Write-Step "5/6 Checking Ollama Service and Gemma Model (gemma3:1b)"
if (Test-OllamaRunning) {
    Write-Skip "Ollama server is already running."
} else {
    Write-Info "Starting Ollama server in the background..."
    Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden
    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Seconds 1
        if (Test-OllamaRunning) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        Write-Host "[ERROR] Ollama server did not respond on http://127.0.0.1:11434 within 25 seconds." -ForegroundColor Red
        exit 1
    }
}

$tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5 -ErrorAction Stop
$hasGemma = $false
if ($tags -and $tags.models) {
    foreach ($m in $tags.models) {
        if ($m.name -eq "gemma3:1b" -or $m.model -eq "gemma3:1b") {
            $hasGemma = $true
            break
        }
    }
}

if ($hasGemma) {
    Write-Skip "Ollama model gemma3:1b is already installed."
} else {
    Write-Info "Pulling Ollama model gemma3:1b (this may take a minute on first run)..."
    & $OllamaExe pull gemma3:1b
    if ($LASTEXITCODE -ne 0) { Write-Host "[ERROR] Failed to pull gemma3:1b." -ForegroundColor Red; exit 1 }
}

# 6. .env Configuration
Write-Step "6/6 Checking .env Configuration"
$EnvPath = Join-Path $ProjectRoot ".env"
if (Test-Path $EnvPath) {
    Write-Skip ".env file already exists."
} else {
    $envContent = "OPENAI_API_KEY=ollama`r`nOPENAI_BASE_URL=http://localhost:11434/v1`r`nOPENAI_CHAT_MODEL=gemma3:1b`r`n"
    [System.IO.File]::WriteAllText($EnvPath, $envContent, [System.Text.UTF8Encoding]::new($false))
    Write-Info "Created .env configured for local Ollama (gemma3:1b)."
}

Write-Host "`nAll checks and installations succeeded!" -ForegroundColor Green
exit 0
