@echo off
cd /d "%~dp0"

echo Installing ultralytics (includes PyTorch, about 2.5-3 GB, 10-40 minutes).
echo Keep this window open.
pause
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Install failed. Try:
    echo   python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    pause
    exit /b 1
)
echo Installing YOLO weights...
python download_weights.py
pause
