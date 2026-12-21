@echo off
rem Start the four Kigali Eats sites (customer, restaurant, courier, admin) with one command.
rem Reads settings from .env (copy .env.example), brings the database up to date, then starts every site.
rem Extra options are passed on, for example:  start --admin 0788123456 --load-demo
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo No .venv here yet. Create it first:  py -3 -m venv .venv  then  .venv\Scripts\python.exe -m pip install -r requirements.txt
  exit /b 1
)
.venv\Scripts\python.exe run_sites.py --migrate --simulated-payments %*
