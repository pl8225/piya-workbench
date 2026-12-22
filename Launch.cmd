@echo off
setlocal
where pyw >nul 2>nul
if not errorlevel 1 (start "" pyw -3 "%~dp0workbench.py" %* & exit /b 0)
where pythonw >nul 2>nul
if not errorlevel 1 (start "" pythonw "%~dp0workbench.py" %* & exit /b 0)
echo Python with Tk is required. Run python workbench.py for diagnostics.
pause
