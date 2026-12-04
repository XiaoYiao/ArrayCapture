param([Parameter(Mandatory=$true)][string]$Destination)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $app = Join-Path $Destination 'ActionConsole-CV610'
    if (Test-Path -LiteralPath $app) { throw "Choose a new output directory. Existing settings must be preserved." }
    foreach ($file in 'frontend/dist/index.html','bin/ffmpeg.exe','bin/ffprobe.exe') {
        if (!(Test-Path -LiteralPath $file)) { throw "Missing $file" }
    }
    & .venv\Scripts\python.exe -m PyInstaller --onedir --name ActionConsole-CV610 --distpath $Destination --workpath .tools\pybuild --specpath .tools --paths $root --collect-submodules uvicorn --collect-all rawpy --collect-all cv2 --exclude-module playwright --exclude-module pytest (Join-Path $root 'scripts/cv610_start.py')
    if ($LASTEXITCODE) { throw "PyInstaller failed" }
    New-Item -ItemType Directory -Path "$app\frontend","$app\bin" | Out-Null
    Copy-Item -LiteralPath frontend/dist -Destination "$app\frontend" -Recurse
    Copy-Item -LiteralPath bin/ffmpeg.exe,bin/ffprobe.exe -Destination "$app\bin"
    Copy-Item -LiteralPath LICENSE,THIRD_PARTY_NOTICES.md,docs/CV610.md,docs/CV610-hardware.md,docs/CV610-0.9.md -Destination $app
    Write-Output $app
} finally {
    Pop-Location
}
