@echo off
setlocal EnableDelayedExpansion
pushd "%~dp0"
if not exist "_internal\bin\START_ALDET.bat" (
    echo [Error] Missing _internal\bin\START_ALDET.bat. Please re-extract the ALDET Windows archive.
    popd
    pause
    exit /b 1
)
call "_internal\bin\START_ALDET.bat" %*
set "RC=!errorlevel!"
popd
exit /b %RC%
