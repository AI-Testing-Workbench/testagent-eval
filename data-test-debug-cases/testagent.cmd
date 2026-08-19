@echo off
if "%1"=="--version" (echo 1.0.0 & exit /b 0)
if "%1"=="models" (echo fixture/model & exit /b 0)
if "%1"=="run" (echo done & exit /b 0)
exit /b 2
