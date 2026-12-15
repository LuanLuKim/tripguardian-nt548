@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
set AWS_EC2_METADATA_DISABLED=true
set AWS_MAX_ATTEMPTS=2
set PYTHONUTF8=1
echo NT548 - Reading AWS and publishing DB failures and backup age to CloudWatch hourly.
".venv\Scripts\python.exe" "ops\nt548\ops_live.py" --aws --publish-db --open
if errorlevel 1 pause
