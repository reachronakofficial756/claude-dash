# Claude Dash installer for Windows.
#   irm https://raw.githubusercontent.com/saiyam0211/claude-dash/main/install.ps1 | iex
# Everything is inside a function, so a half-downloaded script does nothing and errors
# do not close your window.
function Install-ClaudeDash {
    $ErrorActionPreference = 'Stop'
    $source = if ($env:CLAUDE_DASH_SOURCE) { $env:CLAUDE_DASH_SOURCE }
              else { 'https://github.com/saiyam0211/claude-dash/archive/refs/heads/main.zip' }
    $data = Join-Path $HOME '.claude-dash'
    $venv = Join-Path $data 'venv'
    $bin = Join-Path $HOME '.local\bin'

    Write-Host "`nInstalling Claude Dash`n"

    function Find-Python {
        foreach ($name in 'py', 'python', 'python3') {
            if (-not (Get-Command $name -ErrorAction SilentlyContinue)) { continue }
            # The Microsoft Store stub exists but cannot run code.
            try { & $name -c 'import sys, venv; sys.exit(sys.version_info < (3, 9))' 2>$null } catch { continue }
            if ($LASTEXITCODE -eq 0) { return $name }
        }
    }

    $python = Find-Python
    if (-not $python -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        $answer = Read-Host 'Python is needed. Install it now with winget? [Y/n]'
        if ($answer -notmatch '^[nN]') {
            winget install --exact --id Python.Python.3.12
            $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                        [Environment]::GetEnvironmentVariable('Path', 'User')
            $python = Find-Python
        }
    }
    if (-not $python) {
        Write-Host 'Install Python 3.9 or newer from https://python.org/downloads, then run this again.'
        return
    }

    New-Item -ItemType Directory -Force -Path $data, $bin | Out-Null
    $py = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path $py)) { & $python -m venv $venv }
    # A running copy holds its files open, so stop it before replacing them.
    if (Test-Path (Join-Path $venv 'Scripts\claude-dash.exe')) { & $py -m dash stop }

    Write-Host '  Downloading...'
    & $py -m pip install --quiet --upgrade pip
    & $py -m pip install --quiet segno
    & $py -m pip install --quiet --upgrade --force-reinstall --no-deps $source
    if ($LASTEXITCODE -ne 0) { Write-Host 'Download failed.'; return }
    & $py -m pip install --quiet pywebpush
    if ($LASTEXITCODE -ne 0) { Write-Host '  Phone notifications could not be installed. Everything else works.' }

    Set-Content -Path (Join-Path $bin 'claude-dash.cmd') -Encoding ascii `
        -Value '@"%USERPROFILE%\.claude-dash\venv\Scripts\python.exe" -X utf8 -m dash %*'
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (($userPath -split ';') -notcontains $bin) {
        [Environment]::SetEnvironmentVariable('Path', "$userPath;$bin", 'User')
        $env:Path += ";$bin"
        Write-Host "  Added $bin to your PATH."
    }

    & $py -X utf8 -m dash setup
}
Install-ClaudeDash
