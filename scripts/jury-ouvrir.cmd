@echo off
rem Met le site du labo en ligne pour le jury, puis affiche le QR code.
rem SHIELD doit deja tourner (docker compose up -d).
chcp 65001 >nul
cd /d "%~dp0.."
docker compose --profile jury up -d --no-deps vitrine tunnel || goto echec
docker exec shield-vitrine page-qr || goto echec
if not "%1"=="--sans-page" start "" http://localhost:8088
exit /b 0
:echec
echo Rien de grave : le site reste visible sur http://localhost:8080
if not "%1"=="--sans-page" pause
exit /b 1
