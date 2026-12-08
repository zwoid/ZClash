@echo off
cd /d "%~dp0"
set ZCLASH_CPU=1
start "" "ui\bin\ZClashUI.exe" %*
