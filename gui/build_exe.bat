@echo off
rem 需要带 tkinter 的 Python 3.12+ 和依赖: pip install pyinstaller pillow numpy opencv-python-headless
cd /d "%~dp0"
python -m PyInstaller --noconfirm --onefile --windowed --name WeChatThanksAuto ^
  --distpath dist --workpath build --specpath build wechat_thanks_gui.py
echo.
echo 输出: %~dp0dist\WeChatThanksAuto.exe
pause
