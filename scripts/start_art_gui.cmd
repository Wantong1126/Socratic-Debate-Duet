@echo off
for %%i in (A B) do (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_openbci_gui.ps1" -ArtOnly -Instance %%i
    if errorlevel 1 exit /b 1
)
