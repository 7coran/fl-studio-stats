@echo off
where pythonw >nul 2>nul && (start "" pythonw "%~dp0flkit.py" & exit /b)
python "%~dp0flkit.py" || (echo Needs Python 3.8+ from python.org - tick "Add to PATH". & pause)
