<#
.SYNOPSIS
    BankIntel Windows PowerShell 5.1 Security & Readiness Scanner.
.DESCRIPTION
    Performs:
      1. Python SAST scan (bandit if installed, else built-in AST security check)
      2. Secret/credential leakage scan across repo (excluding .venv, node_modules, .env.example, tests)
      3. Dependency audit (npm.cmd audit --workspace=apps/web + pip-audit if installed)
      4. Production environment readiness verification
#>
[CmdletBinding()]
param(
    [switch]$StrictEnv
)

$ErrorActionPreference = "Continue"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

$Findings = 0
$Warnings = 0

function Write-Section([string]$Title) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host " $Title" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
}

# Locate Python interpreter (.venv preferred)
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $PythonExe = $cmd.Source } else { $PythonExe = $null }
}

# ----------------------------------------------------------------------------
# 1. Python SAST / Security AST Check
# ----------------------------------------------------------------------------
Write-Section "1. Python SAST / Security Check (services/python-engine/app)"

if (-not $PythonExe) {
    Write-Host "[WARN] Python interpreter not found; skipping Python SAST." -ForegroundColor Yellow
    $Warnings++
} else {
    $hasBandit = $false
    & $PythonExe -m bandit --version *> $null
    if ($LASTEXITCODE -eq 0) { $hasBandit = $true }

    if ($hasBandit) {
        Write-Host "[INFO] Running bandit against services/python-engine/app..." -ForegroundColor Gray
        & $PythonExe -m bandit -r "services/python-engine/app" -ll
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] Bandit reported medium/high security issues." -ForegroundColor Red
            $Findings++
        } else {
            Write-Host "[PASS] Bandit found no medium/high issues." -ForegroundColor Green
        }
    } else {
        Write-Host "[INFO] bandit not installed; running built-in Python AST security analyzer..." -ForegroundColor Gray
        $astScript = @'
import ast
import os
import sys

TARGET_DIR = os.path.join("services", "python-engine", "app")
SUSPICIOUS_VAR_TOKENS = ("secret", "password", "api_key", "private_key", "webhook_secret")
PLACEHOLDER_HINTS = ("change", "demo", "local-only", "test", "example", "dev_", "placeholder")

issues = []
warnings = []

for root, dirs, files in os.walk(TARGET_DIR):
    dirs[:] = [d for d in dirs if d != "__pycache__"]
    for fname in sorted(files):
        if not fname.endswith(".py"):
            continue
        fpath = os.path.join(root, fname)
        with open(fpath, "r", encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src, filename=fpath)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func_name = ""
                if isinstance(node.func, ast.Name):
                    func_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    parent = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
                    func_name = f"{parent}.{node.func.attr}" if parent else node.func.attr

                if func_name in {"eval", "exec", "os.system", "os.popen", "pickle.loads", "pickle.load"}:
                    issues.append(f"{fpath}:{node.lineno}: Dangerous call '{func_name}'")
                elif func_name == "yaml.load":
                    has_safe = any(kw.arg == "Loader" for kw in node.keywords)
                    if not has_safe:
                        issues.append(f"{fpath}:{node.lineno}: Unsafe yaml.load() without SafeLoader")
                elif func_name.startswith("subprocess."):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            issues.append(f"{fpath}:{node.lineno}: subprocess call with shell=True")
                elif func_name in {"hashlib.md5", "hashlib.sha1"}:
                    warnings.append(f"{fpath}:{node.lineno}: Weak hash '{func_name}' (verify non-security usage)")

            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        tname = target.id.lower()
                        if any(tok in tname for tok in SUSPICIOUS_VAR_TOKENS):
                            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) and len(node.value.value) >= 8:
                                val = node.value.value.lower()
                                if not any(h in val for h in PLACEHOLDER_HINTS):
                                    issues.append(f"{fpath}:{node.lineno}: Possible hardcoded secret in '{target.id}'")

for w in warnings:
    print(f"[WARN] {w}")
for i in issues:
    print(f"[FAIL] {i}")

if not issues:
    print("[PASS] Built-in AST check found 0 critical patterns (eval/exec/shell=True/unsafe yaml/hardcoded secrets).")
sys.exit(1 if issues else 0)
'@
        $astOutput = $astScript | & $PythonExe -
        $astExit = $LASTEXITCODE
        foreach ($line in $astOutput) {
            if ($line -like "[FAIL]*") {
                Write-Host $line -ForegroundColor Red
            } elseif ($line -like "[WARN]*") {
                Write-Host $line -ForegroundColor Yellow
                $Warnings++
            } else {
                Write-Host $line -ForegroundColor Green
            }
        }
        if ($astExit -ne 0) { $Findings++ }
    }
}

# ----------------------------------------------------------------------------
# 2. Secret / Credential Leakage Scan
# ----------------------------------------------------------------------------
Write-Section "2. Secret & Credential Leakage Scan"

$ExcludedPathRegex = '\\(\.venv|node_modules|dist|target|__pycache__|\.git|tests)\\|^\.env\.example$|\\\.env\.example$'
$BinaryExtRegex = '\.(pdf|png|jpg|jpeg|gif|webp|ico|docx|pptx|xlsx|db|sqlite|sqlite3|pyc|exe|dll|so|wasm|lock)$'

$SecretPatterns = @(
    @{ Name = "Google/Gemini API Key"; Regex = 'AIza[0-9A-Za-z_\-]{35}' },
    @{ Name = "AWS Access Key ID"; Regex = 'AKIA[0-9A-Z]{16}' },
    @{ Name = "Private Key Header"; Regex = '-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----' },
    @{ Name = "Live Razorpay Key"; Regex = 'rzp_live_[0-9A-Za-z]{8,}' },
    @{ Name = "Live Stripe/Payment Secret"; Regex = 'sk_live_[0-9A-Za-z]{12,}' },
    @{ Name = "Non-empty GEMINI_API_KEY assignment"; Regex = '(?m)^\s*GEMINI_API_KEY\s*=\s*["'']?[A-Za-z0-9_\-]{12,}["'']?\s*$' }
)

$AllFiles = Get-ChildItem -Path $RepoRoot -File -Recurse -Force -ErrorAction SilentlyContinue | Where-Object {
    $rel = $_.FullName.Substring($RepoRoot.Length).TrimStart('\')
    ($rel -notmatch $ExcludedPathRegex) -and
    ($rel -ne ".env.example") -and
    ($_.Name -notmatch $BinaryExtRegex) -and
    ($_.FullName -notmatch '\\(tests|node_modules|\.venv|dist|target|__pycache__|\.git)\\')
}

$SecretHits = 0
foreach ($f in $AllFiles) {
    if ($f.Length -gt 2MB) { continue }
    $content = Get-Content -Path $f.FullName -Raw -ErrorAction SilentlyContinue
    if (-not $content) { continue }
    foreach ($pat in $SecretPatterns) {
        if ($content -match $pat.Regex) {
            $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
            Write-Host "[FAIL] Potential $($pat.Name) detected in $rel" -ForegroundColor Red
            $SecretHits++
            $Findings++
        }
    }
}
if ($SecretHits -eq 0) {
    Write-Host "[PASS] No leaked live credentials or private keys detected across scanned source files." -ForegroundColor Green
}

# ----------------------------------------------------------------------------
# 3. Dependency Vulnerability Audit
# ----------------------------------------------------------------------------
Write-Section "3. Dependency Audit (npm & pip)"

$NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
if ($NpmCmd -and (Test-Path (Join-Path $RepoRoot "apps\web\package.json"))) {
    Write-Host "[INFO] Running npm.cmd audit --workspace=apps/web..." -ForegroundColor Gray
    $npmOut = & npm.cmd audit --workspace=apps/web 2>&1
    $npmExit = $LASTEXITCODE
    $npmOut | ForEach-Object { Write-Host "  $_" }
    if ($npmExit -ne 0) {
        Write-Host "[WARN] npm audit reported vulnerabilities or audit endpoint warning (exit $npmExit)." -ForegroundColor Yellow
        $Warnings++
    } else {
        Write-Host "[PASS] npm audit completed with 0 reported vulnerabilities." -ForegroundColor Green
    }
} else {
    Write-Host "[WARN] npm.cmd or apps/web/package.json not found; skipping npm audit." -ForegroundColor Yellow
    $Warnings++
}

if ($PythonExe) {
    & $PythonExe -m pip_audit --version *> $null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[INFO] Running pip-audit..." -ForegroundColor Gray
        & $PythonExe -m pip_audit -r "services/python-engine/requirements.txt"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[WARN] pip-audit reported vulnerable Python dependencies." -ForegroundColor Yellow
            $Warnings++
        } else {
            Write-Host "[PASS] pip-audit found no known vulnerabilities." -ForegroundColor Green
        }
    } else {
        Write-Host "[INFO] pip-audit not installed in environment (skipped; install via 'pip install pip-audit' in CI)." -ForegroundColor Gray
    }
}

# ----------------------------------------------------------------------------
# 4. Production Environment Readiness Verification
# ----------------------------------------------------------------------------
Write-Section "4. Production Environment Readiness Check"

$AppEnv = [Environment]::GetEnvironmentVariable("APP_ENV")
if (-not $AppEnv) { $AppEnv = "development" }
Write-Host "[INFO] Current APP_ENV=$AppEnv" -ForegroundColor Gray

$EnvChecks = @(
    @{ Name = "LOCAL_SESSION_SECRET"; MinLen = 24; BadPrefix = "local-only"; RequiredInProd = $true },
    @{ Name = "SERVICE_HMAC_SECRET"; MinLen = 24; BadPrefix = "dev_"; RequiredInProd = $true },
    @{ Name = "FIELD_ENCRYPTION_KEY"; MinLen = 64; BadPrefix = "0123456789abcdef0123456789abcdef"; RequiredInProd = $true },
    @{ Name = "RAZORPAY_KEY_SECRET"; MinLen = 12; BadPrefix = "rzp_test_"; RequiredInProd = $true },
    @{ Name = "RAZORPAY_WEBHOOK_SECRET"; MinLen = 12; BadPrefix = "rzp_webhook_secret_demo"; RequiredInProd = $true }
)

foreach ($chk in $EnvChecks) {
    $val = [Environment]::GetEnvironmentVariable($chk.Name)
    $isWeak = $false
    $reason = ""
    if (-not $val) {
        $isWeak = $true
        $reason = "not set"
    } elseif ($val.Length -lt $chk.MinLen) {
        $isWeak = $true
        $reason = "length < $($chk.MinLen)"
    } elseif ($chk.BadPrefix -and $val.StartsWith($chk.BadPrefix)) {
        $isWeak = $true
        $reason = "uses dev/example default"
    }

    if ($isWeak) {
        if ($AppEnv -eq "production" -or $StrictEnv) {
            Write-Host "[FAIL] $($chk.Name): $reason" -ForegroundColor Red
            $Findings++
        } else {
            Write-Host "[WARN] $($chk.Name): $reason (acceptable in development, must be rotated before production)" -ForegroundColor Yellow
            $Warnings++
        }
    } else {
        Write-Host "[PASS] $($chk.Name): configured (length $($val.Length))" -ForegroundColor Green
    }
}

$SeedDemo = [Environment]::GetEnvironmentVariable("SEED_DEMO_ACCOUNTS")
if ($AppEnv -eq "production" -and $SeedDemo -and $SeedDemo.ToLower() -ne "false") {
    Write-Host "[FAIL] SEED_DEMO_ACCOUNTS must be 'false' in production." -ForegroundColor Red
    $Findings++
} else {
    Write-Host "[PASS] SEED_DEMO_ACCOUNTS readiness check passed (APP_ENV=$AppEnv)." -ForegroundColor Green
}

Write-Host ""
Write-Host "Summary: Findings=$Findings, Warnings=$Warnings" -ForegroundColor Cyan

Pop-Location
if ($Findings -gt 0) {
    exit 1
}
exit 0
