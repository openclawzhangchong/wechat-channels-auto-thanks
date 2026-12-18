# wechat-channels-auto-thanks

用 adb + OpenCV 自动在微信视频号「点赞」通知列表里逐个点击「谢谢」（点后变成「已感谢」），
自动向下翻页、到底回顶循环，直到手动停止。也打包成了 WorkBuddy / Claude 风格的 Agent Skill。

## 它做什么

- 截图识别当前屏所有「谢谢」按钮（浅灰胶囊，宽 153 / 高 66 @1220 宽基准）
- 逐个点击；已变成「已感谢」（带红花图标、宽 186）的自动跳过
- 每点一次重新截图，适应点击后布局下移约 32px
- 上滑翻页约 3 行，和 7 行可视区重叠，不会漏掉未点条目
- 滑到底（连续 3 次无变化）自动回顶再扫，循环直到停止
- 息屏自动唤醒

## 前置条件

1. 安卓手机 USB 连接电脑，开启 USB 调试并授权（`adb devices` 状态为 `device`）
2. 手机解锁并停留在微信 → 视频号消息 →「点赞」列表页
3. 电脑有 Python 3，安装依赖：

```bash
pip install -r requirements.txt
```

## 用法

```bash
# 只识别不点击（先确认能检测到按钮）
python scripts/auto_thanks.py --dry-run

# 开始自动循环（Ctrl+C 停止；或在日志同目录 touch stop.flag）
python scripts/auto_thanks.py --log auto_thanks.log

# 只跑一遍 / 最多点 N 个 / 指定设备
python scripts/auto_thanks.py --once
python scripts/auto_thanks.py --max-taps 50
python scripts/auto_thanks.py --serial 496b8fa6
```

常用参数：`--adb` 指定 adb 路径；`--idle-wait` 空跑等待秒数（默认 20）；`--tap-delay` 点击间隔（默认 1.0）。

## 原理与实测坑

- 微信视频号该页面 `uiautomator dump` 返回空壳节点，**抓不到控件树**，只能截图 + OpenCV 颜色/尺寸检测。
- 按钮两种状态靠宽度 + 红色花朵像素区分：`谢谢` 宽 153 无红像素，`已感谢` 宽 186 有红像素。
- 点完一个按钮变宽，整列下移约 32px，必须每点一次重新截图定位。
- 滑动参数 `610 1900 → 610 1200 900ms` 实测位移约 1014px ≈ 3.2 行（行距 317px），保留重叠防漏项。
- 列表有「正在加载…」阶段，滑动无效时等 2.5s 复查，连续 3 次无变化才判到底。
- adb 会偶发掉线：长跑实测约 27 分钟时 `screencap` 返回空数据导致 PIL 报错崩溃。脚本已内置 PNG 魔数校验 + 重试 + `adb reconnect` + 循环内无限重连恢复；手工恢复用 `adb kill-server && adb start-server`。
- 检测阈值按 1220x2712 标定，其它分辨率按 `k = 屏宽/1220` 等比缩放；换机型识别不到时用 `--dry-run` 量实际胶囊坐标后调 `find_pills`。

## 快速模式

```bash
python scripts/auto_thanks.py --fast --fast-tap-delay 0.55 --log fast.log
```

- OpenCV 模板匹配锁定「谢谢/已感谢」按钮，几何检测兜底
- 滑动后连续截图直到画面静止（惯性约 2.3~3s）再取坐标
- 静止后一条 adb shell 批量连点整屏（间隔 0.55s，从下往上），点完截图校验补点
- 检测不到按钮自动按返回键回列表页
- 实测约 30+ 个/分（稳健模式 13 个/分），全程无漏点无错点

## GUI / exe 版

`gui/wechat_thanks_gui.py` 是带界面的 Windows 桌面版（tkinter，打包为单文件 exe）：

- 大模型 API 配置（OpenAI 兼容）：接口地址、API Key、模型名，默认 `http://127.0.0.1:7866/v1` / `zc`，明文保存在 exe 同目录 `wechat_thanks_config.json`
- 识别模式：自动（CV 优先 + 大模型视觉兜底）/ 仅 CV / 仅大模型
- 按钮：启动点谢谢 / 暂停 / 继续 / 停止；另有演练模式（只检测不点击）、测试连接、刷新设备
- 日志窗口实时输出

源码运行：`python gui/wechat_thanks_gui.py`（需带 tkinter 的 Python）；
打包：`gui/build_exe.bat` 或见 `gui/README.md`；GitHub Release 提供打包好的 exe。

## 作为 Skill 安装

把本目录整个复制到 `~/.workbuddy-ai/skills/wechat-channels-auto-thanks/` 即可，入口是 `SKILL.md`。

## License

MIT
