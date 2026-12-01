@echo off
rem Muse Factory: mf doctor | mf run jobs\file.csv --join | mf status
setlocal
set PYTHONPATH=%~dp0factory
set PYTHONUTF8=1
python -m muse_factory %*
