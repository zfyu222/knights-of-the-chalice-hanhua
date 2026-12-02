@echo off
setlocal
if "%~1"=="" exit /b 2
set "BUILD=%~f1"
set "SOURCE=%~dp0"
for %%I in ("%SOURCE%..\..\..\Tools") do set "KOTC_TOOLS=%%~fI"
set "MINHOOK=%KOTC_TOOLS%\native\MinHook"
set "PYTHON=%KOTC_TOOLS%\AINiee\venv\Scripts\python.exe"

if /i not "%VSCMD_ARG_TGT_ARCH%"=="x86" (
    for /f "usebackq delims=" %%I in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do (
        call "%%I\VC\Auxiliary\Build\vcvars32.bat" >nul
    )
)
if /i not "%VSCMD_ARG_TGT_ARCH%"=="x86" exit /b 2

"%PYTHON%" "%SOURCE%gen_winmm.py" "%BUILD%"
if errorlevel 1 exit /b 1
pushd "%BUILD%"
cl /nologo /O2 /MT /c /TC /I"%MINHOOK%\include" "%MINHOOK%\src\buffer.c" "%MINHOOK%\src\hook.c" "%MINHOOK%\src\trampoline.c" "%MINHOOK%\src\hde\hde32.c"
if errorlevel 1 exit /b 1
cl /nologo /O2 /MT /std:c++17 /EHsc /LD /I"%BUILD%" /I"%MINHOOK%\include" "%SOURCE%kotc_text.cpp" buffer.obj hook.obj trampoline.obj hde32.obj /link /DEF:winmm.def /IMPLIB:proxy.lib /OUT:winmm.dll
set "BUILD_CODE=%ERRORLEVEL%"
popd
exit /b %BUILD_CODE%
