@echo off
cd /d "%~dp0"
python make_news.py %*
if errorlevel 1 pause
