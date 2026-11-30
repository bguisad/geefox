@echo off
cd /d "%~dp0"
if not exist "dist-web\index.html" (
    echo [GeeFox Desktop] Building frontend assets...
    call pnpm run build:web
)
start "" ".\node_modules\electron\dist\electron.exe" .
