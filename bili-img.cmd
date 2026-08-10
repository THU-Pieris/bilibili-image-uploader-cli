@echo off
setlocal
set "UPLOADER_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%UPLOADER_PYTHON%" (
  echo Error: the uploader is not installed. Run install.ps1 first. 1>&2
  exit /b 1
)
"%UPLOADER_PYTHON%" -m bilibili_image_uploader %*
exit /b %errorlevel%
