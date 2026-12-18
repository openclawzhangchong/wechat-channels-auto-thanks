# GUI 版（Windows exe）

在 `scripts/auto_thanks.py` 的检测/翻页逻辑之上加了桌面界面：

- 大模型 API 配置：接口地址、API Key、模型名（默认 `http://127.0.0.1:7866/v1` / `zc`），明文保存到 exe 同目录 `wechat_thanks_config.json`
- 识别模式：
  - 自动（本地 CV 优先，识别不到胶囊时用大模型视觉兜底）
  - 仅本地 CV 识别
  - 仅大模型识别（OpenAI 兼容 `/chat/completions` + `image_url`，返回 JSON 坐标）
- 速度模式：稳健（现状）/ 快速（模板锁定+批量连点+等静止，约 2.5 倍速）
- 控制按钮：启动点谢谢 / 暂停 / 继续 / 停止
- 演练模式（只检测不点击不滑动）、测试连接、刷新设备
- 日志窗口实时显示每屏识别与点击

## 运行（源码）

```bash
pip install pillow numpy opencv-python-headless
python wechat_thanks_gui.py
```

需要 Python 自带 tkinter（Windows 官方安装包默认带）。

## 打包 exe

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name WeChatThanksAuto ^
  --distpath dist --workpath build --specpath build wechat_thanks_gui.py
```

或直接双击 `build_exe.bat`。

## 冒烟测试

```bash
WeChatThanksAuto.exe --autotest cv --seconds 6 --dry --autotest-log at.log
```

自动依次触发 启动→暂停→继续→停止，把 GUI 日志尾部写入 at.log；测试用独立配置不污染正式配置。
