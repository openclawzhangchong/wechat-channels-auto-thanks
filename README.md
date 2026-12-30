# wechat-channels-auto-thanks

用 adb + OpenCV 自动在微信视频号「点赞」通知列表里逐个点击「谢谢」（点后变成「已感谢」），
自动向下翻页、到底回顶循环，直到手动停止。也打包成了 WorkBuddy / Claude 风格的 Agent Skill。

## 新：逐个视频自动点「谢谢」（video_thanks.py）

`scripts/video_thanks.py` 面向**自己主页的全部视频**：在「视频」标签页的 3 列宫格里
逐个点开视频 → 点底部 **大拇指（赞）** 把他的点赞列表里每个「谢谢」点掉 → 点 **爱心（推荐）**
把推荐列表里的「谢谢」点掉 → 退回宫格 → 下一个视频，直到宫格到底。

```bash
# 手机停留在：微信 → 视频号 → 我的主页 → 「视频」标签页（列表顶部/中间都行，脚本会自己滑到顶）
python scripts/video_thanks.py                 # 跑全部未处理视频（可 Ctrl+C 或 touch stop.flag 停）
python scripts/video_thanks.py --dry-run       # 只识别不点击，看会打开哪个格子
python scripts/video_thanks.py --max-videos 3  # 这次最多处理 3 个
python scripts/video_thanks.py --fresh         # 清空进度 video_thanks_state.json 从头跑
python scripts/video_thanks.py --selftest        # 离线自检：合成 8 种规格胶囊（含实测 159/169/192/207 宽）验证自适应
python scripts/video_thanks.py --stop-on-anomaly  # 遇到异常立即停下，留给人工/视觉修复
```

> 实测两种规格（推荐列表 / 点赞列表）：`谢谢` 159×78 / 169×78，`已感谢` 192×78 / 207×78（基准 1220 宽），
> 全部右对齐到 x≈1187。脚本不写死任何尺寸，点击点取检测框中心，规格变化/缩放/字号变化都不会点错。

特点：

- **「谢谢」尺寸自适应 + 双规格锁定**：不再写死 153/186 宽度。按「右侧浅灰(≈242)中性色圆角胶囊」
  连通域 + 相对屏高/宽的长宽比/填充率 + 内部深色文字像素筛选；内部有红色花朵像素 = 已感谢，
  否则 = 谢谢。每屏再用实测宽高**投票锁定当前规格**（点赞列表：谢谢 169×78 / 已感谢 207×78；
  推荐列表：谢谢 159×78 / 已感谢 192×78，均右对齐到 x≈1187），按该规格的期望宽高+右对齐校验每个胶囊，
  不合规格的粘连/半截/误检框直接丢弃不点；规格匹配不上时自动退回纯几何自适应。
- **滑动后等画面静止再取坐标**：`wait_still()` 连续截图直到内容区 diff<0.6 才识别与点击——
  列表惯性没停就点，一击会落在行空白处弹出用户资料卡（这就是之前「点错」的根因）；
  `--tap-delay` 默认回到稳妥的 0.52s。
- **自动翻页到底**：用「胶囊 y 坐标签名 + 中间内容区像素差」判断是否真的滚动，
  避开列表底部一直转的加载小动画（整屏 diff 会被它干扰而永远判不到底）。
- **逐个视频不重复不遗漏**：对宫格缩略图做 16×16 均值哈希 + 4×4 彩色均值指纹，
  进度存 `scripts/video_thanks_state.json`，中断后重跑自动跳过已完成的视频；
  对长得一模一样的相邻缩略图用「出现次序」区分。
- **横竖屏/带黑边视频都支持**：视频页识别按「底部深色栏 + 四个白色图标框内亮像素」判断，
  不依赖纯黑背景（横屏视频底栏是深灰 RGB≈30,29,26）。
- **任何不对就留现场**：意外页面/列表关不掉/点缩略图没进视频 等都会把截图存到
  `scripts/debug/ANOMALY_<tag>_<时间>.png` 并写 `debug/anomaly.flag`，日志里带 `ANOMALY` 字样。
- **起始状态自愈**：启动时若停在半屏列表/视频页，会自动收起/返回再开始。
- **浮层自愈**：连点中途弹出用户资料卡盖住列表时，检测「无胶囊+无列表头+不是视频页」→ 自动 BACK 关闭并继续补点；
  若列表被意外关闭（回到视频页）则优雅结束该列表，不盲目按返回把页面退飞。
- **巡检心跳**：每 `--heartbeat` 秒（默认 120s）把现场截图压成 `scripts/debug/live.jpg` 并写 `debug/heartbeat.txt`
  （时间 + 当前阶段），agent 每 2 分钟看一眼就能及时发现卡住/跑偏。
- **掉线干净退出**：手机被拔/没电/休眠导致连续 `--max-shot-fails`（默认 12，约 2~4 分钟）截图失败时，
  写 `debug/disconnected.flag` 并以退出码 3 结束（不再整夜空转、也不因 Windows 权限异常崩溃）；手机接回重跑即从断点续跑。
- **提速参数**（实测约快 30%）：`--tap-delay 0.45`、`--after-tap-wait 0.5`、`--open-wait 1.8`、
  `--scroll-delay 0.9`、`--back-wait 1.2`；一批点完复用校验截图不再二次截屏；列表已打开时不再重复截图。

### 实测踩过的坑（video_thanks.py）

- **「已感谢」再点一次会退回「谢谢」**（toggle）。所以只能点 thanked=False 的胶囊，不能无脑点同列坐标；
  误点回退后脚本会在下一轮把它当未感谢重新点回来。规格锁定后只点符合规格的胶囊，避免点到粘连误检框。
- **失败不丢视频**：处理失败记 `status="retry"` 并自动恢复到宫格，下次运行会重新处理该视频（不会误标 done 被跳过）。
- **列表底部有一直转的加载小点**：整屏 diff 会被动画撑到 10+，永远判不到底。到底判定必须用
  「胶囊 y 签名 + 中间内容区（0.30H~0.86H）diff」。
- **点错/弹用户资料卡的根因 = 滑动惯性没停就取坐标**：0.45s 档时每次翻页后的第一批点击几乎必弹卡片
  （日志特征：`scroll → screen pills=10 unthanked=10 → overlay after batch → still_unthanked=10`）。
  修复：滑动后 `wait_still()` 等画面静止；资料卡自愈先等 0.4s 让卡片动画到位再判断再 BACK；
  `tap_delay` 回到 0.52s。修复后翻页首批点击不再弹卡。
- **批量点击可能整批落空**：列表突然插入新点赞导致行位移动，一击落在行空白处弹资料卡 → 该批 10 个全没点到；
  校验发现 still_unthanked=10 → BACK 关资料卡 → 自动重新点这一屏（日志可见 `overlay after batch` 后紧跟补点成功）。
- **列表里偶有 2.0 左右的小动画**（横幅/头像动图）：内容区 diff 阈值取 3.5（真实滚动 8~25），
  免得把动画当滚动、在底部空转。
- **按钮尺寸随列表而变化**：点赞列表 谢谢 169×78 / 已感谢 207×78，推荐列表 谢谢 159×78 / 已感谢 192×78。
  全部靠自适应胶囊检测，不写死尺寸。
- **横屏视频（16:9 带黑边）**底栏是深灰 RGB≈(30,29,26) 而不是纯黑；`is_video_page` 用
  「四图标框内亮像素 + 底栏暗度<42」判断，纯黑/深灰都认，宫格深色缩略图不会误判。
- **手机息屏会掉 adb**（`offline`）：先 `adb shell svc power stayon true`，
  `adb shell settings put system screen_off_timeout 1800000`。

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
