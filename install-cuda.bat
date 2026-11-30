@echo off
cd /d "%~dp0"

echo Installing CUDA 13.0 PyTorch (RTX 50 series / Blackwell, about 1.9 GB).
echo Keep this window open.
python -m pip install torch==2.12.0+cu130 torchvision==0.27.0+cu130 --extra-index-url https://download.pytorch.org/whl/cu130
if errorlevel 1 (
    echo [ERROR] CUDA PyTorch install failed. Check network and retry.
    pause
    exit /b 1
)

python -c "import torch;print('torch',torch.__version__);print('cuda_available',torch.cuda.is_available());print('gpu',torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')"
pause
