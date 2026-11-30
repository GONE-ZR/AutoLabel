@echo off
cd /d "%~dp0"

REM 只结束 AutoLabel 自己那条 cloudflared（命令行含 127.0.0.1:<port>），
REM 旧实现 taskkill /IM cloudflared.exe 会误杀机器上其它隧道。
powershell -NoProfile -ExecutionPolicy Bypass -Command "$port = if ($env:AUTOLABEL_PORT) { $env:AUTOLABEL_PORT } else { '5180' }; Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'cloudflared.exe' -and $_.CommandLine -like ('*127.0.0.1:' + $port + '*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul
REM PID 先校验进程名再杀，降低 PID 被系统复用后误杀无关进程的概率。
python -c "import sys,os,json,subprocess;sys.path.insert(0,'.');import utils;p=os.path.join(utils.DATA_ROOT,'server.json');d=json.load(open(p,encoding='utf-8'));pid=str(d['pid']);out=subprocess.run(['tasklist','/FI','PID eq '+pid,'/FO','CSV','/NH'],capture_output=True,text=True).stdout.lower();(('autolabel' in out or 'python' in out) and subprocess.run(['taskkill','/F','/PID',pid]))" 2>nul
echo AutoLabel stopped.
timeout /t 2 >nul
