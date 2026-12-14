$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$Version = (Get-Content VERSION -Raw).Trim()
$Manuals = python packaging/check_readmes.py
if ($LASTEXITCODE -ne 0) { throw 'Check localized README files' }
python -m pip install -r packaging/windows-requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Installing build dependencies failed' }
python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw 'Profile and workspace tests failed' }
python -m PyInstaller --noconfirm --clean --windowed --onedir --collect-submodules winrt --name Harbor-SSH --icon harbor-ssh.png --add-data "VERSION:." --add-data "PRIVACY*.md:." --add-data "harbor-ssh.png:." windows_app.py
if ($LASTEXITCODE -ne 0) { throw 'Building Harbor SSH failed' }
$CheckFile = Join-Path (Resolve-Path dist).Path 'windows-smoke.txt'
Remove-Item $CheckFile -ErrorAction SilentlyContinue
$Smoke = Start-Process -FilePath (Resolve-Path dist/Harbor-SSH/Harbor-SSH.exe).Path -ArgumentList '--self-test', ('"{0}"' -f $CheckFile) -PassThru
if (!$Smoke.WaitForExit(45000)) {
    Stop-Process -Id $Smoke.Id -ErrorAction SilentlyContinue
    throw 'Windows GUI and notification smoke test timed out'
}
if ($Smoke.ExitCode -ne 0 -or !(Test-Path $CheckFile) -or (Get-Content $CheckFile -Raw) -ne $Version) { throw 'Windows GUI and terminal smoke test failed' }
Copy-Item -Path SECURITY.md, PRIVACY*.md -Destination dist/Harbor-SSH/
Copy-Item -LiteralPath README.md -Destination dist/Harbor-SSH/
Copy-Item -LiteralPath manual -Destination dist/Harbor-SSH/ -Recurse
Compress-Archive -Path dist/Harbor-SSH -DestinationPath "dist/harbor-ssh-$Version-windows-x64.zip" -Force
