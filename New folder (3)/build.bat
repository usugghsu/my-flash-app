@echo off
echo ========================================
echo    PaglaERP — Full Build Script
echo ========================================
echo.

echo [1/3] Compiling app.exe (Flask backend)...
python -m nuitka --onefile --windows-console-mode=disable --include-data-dir=templates=templates --include-data-dir=static=static --output-filename=app.exe app.py
if errorlevel 1 (
    echo [ERROR] app.exe compile failed!
    pause & exit /b 1
)
echo [OK] app.exe done!
echo.

echo [2/3] Compiling PaglaERP.exe (Launcher)...
python -m nuitka --onefile --windows-console-mode=disable --enable-plugin=tk-inter --output-filename=PaglaERP.exe launcher.py
if errorlevel 1 (
    echo [ERROR] PaglaERP.exe compile failed!
    pause & exit /b 1
)
echo [OK] PaglaERP.exe done!
echo.

echo [3/3] Building installer...
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" setup.iss
if errorlevel 1 (
    echo [ERROR] Installer build failed!
    pause & exit /b 1
)

echo.
echo ========================================
echo  Done! Output\PaglaERP_Setup_v1.0.exe
echo ========================================
pause
