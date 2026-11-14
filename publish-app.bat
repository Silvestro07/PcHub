@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
if exist "tools\publish.py" (
    set "PUBLISH_SCRIPT=tools\publish.py"
) else if exist "publish.py" (
    set "PUBLISH_SCRIPT=publish.py"
) else (
    echo ERROR: tools\publish.py was not found.
    pause
    exit /b 1
)

where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%PUBLISH_SCRIPT%"
    set "RESULT=!ERRORLEVEL!"
    goto finish
)

where python >nul 2>nul
if not errorlevel 1 (
    python "%PUBLISH_SCRIPT%"
    set "RESULT=!ERRORLEVEL!"
    goto finish
)

echo ERROR: Python 3 was not found.
echo Install Python 3 and make sure it is available in PATH.
set "RESULT=1"

:finish
echo.
if "%RESULT%"=="0" (
    echo Publish completed.
) else (
    echo Publish failed. Read the error above.
)
pause
exit /b %RESULT%
