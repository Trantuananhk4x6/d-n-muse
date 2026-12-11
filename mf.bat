@echo off
rem Muse Factory: mf doctor | mf run jobs\file.csv --join | mf status
setlocal
set PYTHONPATH=%~dp0factory
set PYTHONUTF8=1
rem "py" first: the Microsoft Store alias can shadow "python" on PATH
set PY=python
where py >nul 2>&1 && set PY=py -3
%PY% -m muse_factory %*
