@echo off
rem Retire le site d'Internet. Le reste de SHIELD continue de tourner.
chcp 65001 >nul
cd /d "%~dp0.."
docker compose --profile jury rm -sf vitrine tunnel || exit /b 1
echo Site retire d'Internet.
