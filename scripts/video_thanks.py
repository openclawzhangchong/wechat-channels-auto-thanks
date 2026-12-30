#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微信视频号：逐个视频自动点「谢谢」（点赞列表 + 推荐列表）—— adb + OpenCV 视觉版。

每个视频的流程：
  1. 在「视频」标签页 3 列宫格里点开一个视频
  2. 点底部 大拇指（赞）→ 底部半屏列表 → 逐个点「谢谢」/ 自动上滑翻页到底 → 点收起圆钮关闭
  3. 点底部 爱心（推荐）→ 底部半屏列表 → 逐个点「谢谢」/ 自动上滑翻页到底 → 点收起圆钮关闭
  4. 按返回退出视频回到宫格，按缩略图指纹找下一个没处理过的视频
  5. 宫格滑到底仍无新视频 → 结束

「谢谢」按钮自适应（不写死宽高）：
  在屏幕右侧区域找「浅灰中性色圆角胶囊」连通域，按相对屏高的高、相对屏宽的长宽比、
  面积填充率、内部深色文字像素数筛选；胶囊内部有红色花朵像素 = 已感谢，否则 = 谢谢。
  字号/机型/缩放变化时胶囊尺寸变化仍可识别。

用法:
    python video_thanks.py                    # 从「视频」标签页开始，逐个视频处理
    python video_thanks.py --dry-run          # 只识别打印，不点击不滑动
    python video_thanks.py --max-videos 3     # 只处理 3 个视频
    python video_thanks.py --fresh            # 清空进度记录从头跑
    python video_thanks.py --serial XXX       # 指定 adb 设备
停止:
    Ctrl+C，或 touch 同目录下 stop.flag
异常:
    脚本会把现场截图存到 ./debug/ANOMALY_<tag>_<时间>.png 并写 ./debug/anomaly.flag
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

import cv2
import numpy as np
from PIL import Image

BASE_W = 1220.0
HERE = os.path.dirname(os.path.abspath(__file__))

# ---- 基准布局（1220x2712 标定，其它分辨率按 k = W/1220 等比缩放）----
ICON_LIKE = (700, 2506)      # 视频底部「大拇指（赞）」图标中心
ICON_RECOMMEND = (991, 2501)  # 视频底部「爱心（推荐）」图标中心
CHEVRON = (66, 774)           # 半屏列表左上「收起」圆钮中心
GRID_COLS = [(1, 405), (408, 811), (814, 1218)]  # 宫格三列横向范围
CELL_H = 539.0                # 宫格单行高度（行间距 543）
GAP = 4.0
SHEET_SWIPE = (610, 2280, 610, 1120, 600)   # 列表内上滑
GRID_SWIPE = (610, 2250, 610, 1000, 500)    # 宫格上滑


def log(msg, log_path=None):
    line = time.strftime("%H:%M:%S ") + str(msg)
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
    print(line, flush=True)


def find_adb(explicit=None):
    cands = []
    if explicit:
        cands.append(explicit)
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env)
        if root:
            cands.append(os.path.join(root, "platform-tools", "adb.exe"))
            cands.append(os.path.join(root, "platform-tools", "adb"))
    w = shutil.which("adb")
    if w:
        cands.append(w)
    home = os.path.expanduser("~")
    cands += [
        r"D:\android-sdk\platform-tools\adb.exe",
        r"D:\platform-tools\adb.exe",
        r"C:\platform-tools\adb.exe",
        os.path.join(home, "AppData", "Local", "Android", "Sdk", "platform-tools", "adb.exe"),
        os.path.join(home, "AppData", "Local", "Programs", "scrcpy", "adb.exe"),
        "/usr/bin/adb",
        "/usr/local/bin/adb",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    raise SystemExit("找不到 adb，请用 --adb 指定路径，或把 platform-tools 加入 PATH")


class Device:
    def __init__(self, adb_path, serial):
        self.adb_path = adb_path
        self.serial = serial

    def run(self, *args, timeout=30):
        try:
            return subprocess.run(
                [self.adb_path, "-s", self.serial, *args],
                capture_output=True, timeout=timeout,
            ).stdout
        except (subprocess.TimeoutExpired, OSError):
            # OSError 含 WinError 5 权限被拒绝（Windows 锁屏/休眠后 adb 被拦）、文件被占用等
            return b""

    def reconnect(self):
        try:
            subprocess.run([self.adb_path, "reconnect"], capture_output=True, timeout=10)
        except Exception:
            pass

    def screenshot(self):
        """带重试的截图：adb 掉线时 screencap 返回空数据，不能把循环弄死。"""
        last_err = ""
        for attempt in range(6):
            data = self.run("exec-out", "screencap", "-p", timeout=20)
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                try:
                    return np.array(Image.open(io.BytesIO(data)).convert("RGB")).astype(np.int16)
                except Exception as e:
                    last_err = repr(e)
            else:
                last_err = f"bad screencap data len={len(data)}"
            if attempt in (1, 4):
                self.reconnect()
            time.sleep(1.2)
        raise RuntimeError(f"screenshot failed after retries: {last_err}")

    def tap(self, x, y):
        self.run("shell", "input", "tap", str(int(x)), str(int(y)))

    def swipe(self, x1, y1, x2, y2, dur_ms):
        self.run("shell", "input", "swipe", str(int(x1)), str(int(y1)),
                 str(int(x2)), str(int(y2)), str(int(dur_ms)))

    def back(self):
        self.run("shell", "input", "keyevent", "4")

    def wake(self):
        self.run("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(0.8)
        self.swipe(610, 2200, 610, 900, 300)
        time.sleep(0.8)

    def is_awake(self):
        out = self.run("shell", "dumpsys", "power").decode("utf-8", "ignore")
        return "mWakefulness=Awake" in out

    def screen_size(self):
        out = self.run("shell", "wm", "size").decode("utf-8", "ignore")
        m = re.search(r"Override size:\s*(\d+)x(\d+)", out)
        if not m:
            m = re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        if not m:
            raise SystemExit("无法获取屏幕分辨率: " + out)
        return int(m.group(1)), int(m.group(2))


def pick_serial(adb_path, serial=None):
    out = subprocess.run([adb_path, "devices"], capture_output=True).stdout.decode("utf-8", "ignore")
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    if serial:
        if serial not in devs:
            raise SystemExit(f"设备 {serial} 不在线，当前在线: {devs}")
        return serial
    if len(devs) == 1:
        return devs[0]
    if not devs:
        raise SystemExit("没有已授权的 adb 设备，请检查 USB 调试授权")
    raise SystemExit(f"检测到多台设备 {devs}，请用 --serial 指定")


# --------------------------------------------------------------------------
# 视觉识别
# --------------------------------------------------------------------------
def find_pills(im, W, H):
    """找半屏列表右侧的「谢谢 / 已感谢」胶囊按钮（尺寸自适应）。

    返回按 y 排序的 [{x,y,w,h,thanked,red}]
    """
    k = W / BASE_W
    r, g, b = im[:, :, 0], im[:, :, 1], im[:, :, 2]
    mn = np.minimum(np.minimum(r, g), b)
    mx = np.maximum(np.maximum(r, g), b)
    gray = ((mx - mn) <= 6) & (mn >= 226) & (mn <= 249)

    mask = np.zeros((H, W), np.uint8)
    y_from = int(0.22 * H)
    x_from = int(0.60 * W)
    mask[y_from:, x_from:] = gray[y_from:, x_from:].astype(np.uint8) * 255
    kk = max(3, int(round(5 * k)) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((kk, kk), np.uint8))

    n, labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    pills = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if not (0.014 * H <= h <= 0.050 * H):
            continue
        if not (0.07 * W <= w <= 0.30 * W):
            continue
        ar = w / max(1, h)
        if not (1.30 <= ar <= 4.2):
            continue
        if area < 0.68 * w * h:      # 圆角矩形填充率（含圆角，约 0.9+）
            continue
        if x + w < 0.90 * W:          # 右对齐
            continue
        sub = im[y:y + h, x:x + w]
        lum = sub.mean(axis=2)
        dark = int((lum < 120).sum())
        if dark < 45 * k * k:         # 内部要有文字（谢谢/已感谢）
            continue
        red = int(((sub[:, :, 0] > 160) & (sub[:, :, 1] < 140) & (sub[:, :, 2] < 140)
                   & ((sub[:, :, 0] - sub[:, :, 1]) > 50)).sum())
        thanked = red > 12 * k * k
        pills.append(dict(x=x, y=y, w=w, h=h, thanked=bool(thanked), red=red))
    pills.sort(key=lambda p: (p["y"], p["x"]))
    return pills


def has_sheet(im, W, H, pills=None):
    """判断底部半屏列表是否已打开。"""
    if pills is None:
        pills = find_pills(im, W, H)
    if pills:
        return True
    k = W / BASE_W
    # 列表左上「收起」圆钮：浅灰(≈237)圆盘
    cx, cy, r = int(CHEVRON[0] * k), int(CHEVRON[1] * k), int(22 * k)
    pts = [im[cy, cx - r], im[cy, cx + r], im[cy - r, cx], im[cy + r, cx]]
    ok = 0
    for v in pts:
        lo, hi = int(v.min()), int(v.max())
        if 230 <= lo and hi <= 244 and (hi - lo) <= 4:
            ok += 1
    return ok >= 3


def is_video_page(im, W, H):
    """视频详情页：底部工具栏是深色横条，带四个白色图标（赞/分享/爱心/评论）。

    兼容竖屏满屏视频（纯黑底）与横屏/带黑边的视频（深灰底 ≈ RGB 30,29,26）。
    四个图标框内都要有足够的亮像素，避免把宫格里深色缩略图误判成视频页。
    """
    k = W / BASE_W
    y0, y1 = int(2495 * k), int(2565 * k)
    strip = im[y0:y1, :, :]
    lum = strip.mean(axis=2)
    mean_lum = float(lum.mean())
    if mean_lum >= 42:
        return False
    bright = int((lum > 120).sum())
    if not (1200 * k * k < bright < 9500 * k * k):
        return False
    for (bx, by, bw, bh) in ((664, 2464, 73, 74), (807, 2464, 71, 72),
                             (950, 2469, 75, 69), (1093, 2469, 74, 64)):
        xa, ya = int(bx * k), int(by * k)
        xb, yb = int((bx + bw) * k), int((by + bh) * k)
        cnt = int((im[ya:yb, xa:xb].mean(axis=2) > 110).sum())
        if cnt < 120 * k * k:
            return False
    return True


def is_grid_page(im, W, H):
    return len(find_grid_cells(im, W, H)) >= 1


def find_grid_cells(im, W, H):
    """找「视频」标签页的 3 列宫格完整行。

    缩略图之间只有 2~4px 白色缝隙：把「整行几乎全白」看作行分隔，
    其余连续非白带里高度约等于一个格子的就是完整行。
    返回 [{y0,y1,cells:[{cx,cy,x0,x1,y0,y1},...]}]
    """
    k = W / BASE_W
    white = im.min(axis=2) >= 246
    x0, x1 = int(0.01 * W), int(0.99 * W)
    ratio = white[:, x0:x1].mean(axis=1)
    content = ratio < 0.88
    y_start = int(0.10 * H)

    runs = []
    s = None
    for y in range(y_start, H):
        if content[y]:
            if s is None:
                s = y
        else:
            if s is not None:
                runs.append((s, y - 1))
                s = None
    if s is not None:
        runs.append((s, H - 1))

    full_h = CELL_H * k
    pitch = (CELL_H + GAP) * k
    out = []
    for (a, b) in runs:
        h = b - a + 1
        if h > full_h * 1.25:
            # 粘连（极少见）：按行距切分
            n_est = int(round((h + GAP * k) / pitch))
            if n_est >= 2:
                for i in range(n_est):
                    aa = int(round(a + i * pitch))
                    bb = min(b, int(round(aa + full_h - 1)))
                    if full_h * 0.82 <= (bb - aa + 1) <= full_h * 1.10:
                        out.append((aa, bb))
            continue
        if not (full_h * 0.82 <= h <= full_h * 1.10):
            continue    # 只露出一点的行不要，滚上来再处理
        # 三列之间有 2px 白色竖缝（x=406-407 与 812-813）：两处竖缝都几乎全白才算宫格行
        ok_cols = 0
        for gx in (406, 812):
            xa, xb = int(round(gx * k)), int(round((gx + 2) * k))
            seg = white[a:b + 1, xa:max(xb, xa + 1)]
            if seg.size and float(seg.mean()) > 0.93:
                ok_cols += 1
        if ok_cols < 2:
            continue
        out.append((a, b))

    rows = []
    for a, b in sorted(out):
        cy = (a + b) // 2
        row_cells = []
        for (c0, c1) in GRID_COLS:
            row_cells.append(dict(
                cx=int(round((c0 + c1) / 2.0 * k)), cy=cy,
                x0=int(round(c0 * k)), x1=int(round(c1 * k)), y0=a, y1=b,
            ))
        rows.append(dict(y0=a, y1=b, cells=row_cells))
    return rows


def cell_fp(im, cell):
    """缩略图指纹：16x16 灰度均值哈希 + 4x4 彩色均值。"""
    crop = im[cell["y0"]:cell["y1"] + 1, cell["x0"]:cell["x1"] + 1].astype(np.uint8)
    pil = Image.fromarray(crop)
    g = np.array(pil.convert("L").resize((16, 16), Image.BILINEAR)).astype(np.float32)
    bits = "".join("1" if v else "0" for v in (g > g.mean()).flatten())
    col = np.array(pil.resize((4, 4), Image.BILINEAR)).astype(np.float32).reshape(-1)
    return {"bits": bits, "col": [round(float(v), 1) for v in col]}


def fp_same(a, b, ham_max=14, col_max=9.0):
    ham = sum(1 for x, y in zip(a["bits"], b["bits"]) if x != y)
    if ham > ham_max:
        return False
    d = float(np.abs(np.array(a["col"]) - np.array(b["col"])).mean())
    return d <= col_max


# --------------------------------------------------------------------------
# 按钮规格锁定：实测两种规格（基准 1220 宽，均右对齐到 x≈1187）
#   点赞列表：谢谢 169x78 / 已感谢 207x78
#   推荐列表：谢谢 159x78 / 已感谢 192x78
# 每屏先用实测宽度投票锁定当前属于哪种规格，再按该规格的期望宽高校验每个胶囊，
# 不合规格的（粘连/误检/半截）丢掉不点 —— 规格变了/未知则退回纯几何自适应。
# --------------------------------------------------------------------------
SPECS = {
    "like": {"thank": (169.0, 78.0), "thanked": (207.0, 78.0)},
    "recommend": {"thank": (159.0, 78.0), "thanked": (192.0, 78.0)},
}
RIGHT_EDGE = 1187.0


def detect_spec(pills, W, H):
    """按当前屏胶囊实测宽高投票，判断是哪种规格；无法匹配返回 'unknown'（走几何自适应）。"""
    k = W / BASE_W
    votes = {}
    for name, sp in SPECS.items():
        for p in pills:
            exp_w, exp_h = sp["thanked"] if p["thanked"] else sp["thank"]
            if abs(p["w"] / k - exp_w) <= 5 and abs(p["h"] / k - exp_h) <= 5:
                votes[name] = votes.get(name, 0) + 1
    if not votes:
        return "unknown"
    return max(votes, key=votes.get)


def filter_spec(pills, spec, W, H):
    """只保留符合该规格宽高/右对齐的胶囊（防误检框），点的时候坐标才准。"""
    k = W / BASE_W
    sp = SPECS[spec]
    out = []
    for p in pills:
        exp_w, exp_h = sp["thanked"] if p["thanked"] else sp["thank"]
        if abs(p["w"] / k - exp_w) > 7 or abs(p["h"] / k - exp_h) > 6:
            continue
        if abs((p["x"] + p["w"]) / k - RIGHT_EDGE) > 8:
            continue
        out.append(p)
    return out


# --------------------------------------------------------------------------
# 状态与持久化
# --------------------------------------------------------------------------
class State:
    def __init__(self, path):
        self.path = path
        self.videos = []   # [{fp, events, status, ts}]
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.videos = json.load(f).get("videos", [])
        except Exception:
            self.videos = []

    def find(self, fp):
        for v in self.videos:
            if fp_same(v["fp"], fp):
                return v
        return None

    def add(self, fp, info):
        self.videos.append({"fp": fp, **info})
        self.save()

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"videos": self.videos}, f, ensure_ascii=False)
        os.replace(tmp, self.path)


class Runner:
    def __init__(self, dev, W, H, args, log_path):
        self.dev = dev
        self.W, self.H = W, H
        self.k = W / BASE_W
        self.args = args
        self.log_path = log_path
        self.total_taps = 0
        self.videos_done = 0
        self.sheets_done = 0
        self.debug_dir = os.path.join(HERE, "debug")
        os.makedirs(self.debug_dir, exist_ok=True)
        self.stop_flag = os.path.join(os.path.dirname(os.path.abspath(log_path)), "stop.flag")
        self.last_hb = 0.0
        self.last_stage = ""
        self.overlays = 0
        self.skip_fps = []      # 本次运行里失败的视频，避免同一次运行反复重试
        self.shot_fails = 0     # 连续截图失败次数（手机掉线/被拔/休眠）

    # ---- 基础 ----
    def log(self, msg):
        self.last_stage = str(msg)
        log(msg, self.log_path)

    def heartbeat(self, im):
        """每 --heartbeat 秒存一张现场图 debug/live.jpg + heartbeat.txt，供人工/视觉巡检。"""
        every = getattr(self.args, "heartbeat", 0) or 0
        if every <= 0:
            return
        now = time.time()
        if now - self.last_hb < every:
            return
        self.last_hb = now
        try:
            bgr = cv2.cvtColor(im.astype(np.uint8), cv2.COLOR_RGB2BGR)
            cv2.imwrite(os.path.join(self.debug_dir, "live.jpg"), bgr,
                        [cv2.IMWRITE_JPEG_QUALITY, 82])
            with open(os.path.join(self.debug_dir, "heartbeat.txt"), "w", encoding="utf-8") as f:
                f.write(f"{time.strftime('%F %T')} | {self.last_stage}\n")
        except Exception:
            pass

    def stopped(self):
        return os.path.exists(self.stop_flag)

    def shot(self):
        """循环内截图：掉线时重连重试，直到恢复或用户叫停。"""
        while not self.stopped():
            try:
                if not self.dev.is_awake():
                    self.log("  screen off -> waking")
                    self.dev.wake()
                im = self.dev.screenshot()
                self.shot_fails = 0
                self.heartbeat(im)
                return im
            except RuntimeError as e:
                self.shot_fails += 1
                self.log(f"  screenshot failed ({self.shot_fails}/{self.args.max_shot_fails}): {e}; reconnect & retry in 3s")
                if self.shot_fails >= self.args.max_shot_fails:
                    # 连续几分钟截图失败 = 手机被拔/没电/休眠太久：保存现场并干净退出，留给人工接回后续跑
                    try:
                        with open(os.path.join(self.debug_dir, "disconnected.flag"), "w", encoding="utf-8") as f:
                            f.write(f"{time.strftime('%F %T')} phone disconnected; stop after {self.shot_fails} shot failures\n")
                    except Exception:
                        pass
                    log("=== PHONE DISCONNECTED: 连续截图失败，退出（接回手机后直接重跑即可从断点继续） ===", self.log_path)
                    raise SystemExit(3)
                self.dev.reconnect()
                time.sleep(3.0)
        raise SystemExit(0)

    def save_shot(self, im, tag):
        name = f"{tag}_{time.strftime('%H%M%S')}.png"
        path = os.path.join(self.debug_dir, name)
        Image.fromarray(im.astype(np.uint8)).save(path)
        try:
            with open(os.path.join(self.debug_dir, "anomaly.flag"), "w", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {tag} {path}\n")
        except Exception:
            pass
        return path

    def anomaly(self, tag, im=None, detail=""):
        path = self.save_shot(im, tag) if im is not None else ""
        self.log(f"ANOMALY [{tag}] {detail} shot={path}")

    def swipe_px(self, x1, y1, x2, y2, dur):
        k = self.k
        self.dev.swipe(int(x1 * k), int(y1 * k), int(x2 * k), int(y2 * k), dur)

    @staticmethod
    def diff(a, b):
        return float(np.abs(a - b).mean())

    # ---- 列表（半屏面板）处理 ----
    def process_sheet(self, kind, im=None, pills=None):
        """在已打开的点赞/推荐列表里点「谢谢」并翻页到底，返回点击次数。

        im/pills 可传入「已截好的第一屏」，复用截图减少等待；之后每步复用校验截图。
        """
        args = self.args
        k = self.k
        taps = 0
        it = 0
        self.overlays = 0
        stuck_y = {}      # y -> 连续失败次数（点完仍是谢谢）
        unchanged = 0
        screens = 0
        while it < 80 and screens < args.max_sheet_screens and not self.stopped():
            it += 1
            if im is None:
                im = self.shot()
                pills = find_pills(im, self.W, self.H)
            if not pills:
                if is_video_page(im, self.W, self.H):
                    self.log(f"  [{kind}] list already closed -> stop sheet")
                    break
                # 列表被用户资料卡等浮层盖住（列表变暗，胶囊检测归零）→ 返回键关掉
                self.overlays += 1
                if self.overlays > 8:
                    self.anomaly("sheet_overlay_stuck", im, "overlay keeps covering list")
                    break
                self.log(f"  [{kind}] list covered by overlay -> BACK to dismiss ({self.overlays})")
                self.dev.back()
                time.sleep(0.9)
                im = None
                continue
            spec = detect_spec(pills, self.W, self.H)
            n_all = len(pills)
            if spec in SPECS:
                locked = filter_spec(pills, spec, self.W, self.H)
                if locked:
                    pills = locked
            un = [p for p in pills if not p["thanked"]]
            targets = [p for p in un if stuck_y.get(p["y"], 0) < 3]
            self.log(f"  [{kind}] spec={spec} pills={len(pills)}/{n_all} unthanked={len(un)} targets={len(targets)}")
            if targets:
                if args.dry_run:
                    for p in targets:
                        self.log(f"    would tap ({p['x'] + p['w'] // 2},{p['y'] + p['h'] // 2})")
                    return taps
                for p in targets:
                    if self.stopped():
                        break
                    cx, cy = p["x"] + p["w"] // 2, p["y"] + p["h"] // 2
                    self.dev.tap(cx, cy)
                    taps += 1
                    self.total_taps += 1
                    time.sleep(args.tap_delay)
                time.sleep(args.after_tap_wait)
                after = self.shot()
                pills2 = find_pills(after, self.W, self.H)
                for _try in range(2):
                    if pills2 or is_video_page(after, self.W, self.H):
                        break
                    # 偶发：一击落在行空白处弹出用户资料卡（底部卡片）盖住列表，列表变暗→胶囊归零
                    # 先等 0.4s 让卡片动画到位再判断（半暗状态曾骗过 has_sheet），再 BACK 关闭后重检
                    time.sleep(0.4)
                    after = self.shot()
                    pills2 = find_pills(after, self.W, self.H)
                    if pills2 or is_video_page(after, self.W, self.H):
                        break
                    self.log(f"  overlay after batch (profile card?) -> BACK to dismiss ({_try + 1})")
                    self.dev.back()
                    time.sleep(0.9)
                    after = self.shot()
                    pills2 = find_pills(after, self.W, self.H)
                # 校验：同 y 位置是否仍为未感谢
                rem = 0
                for p in targets:
                    still = any((not q["thanked"]) and abs(q["y"] - p["y"]) <= 12 * k
                                for q in pills2)
                    if still:
                        stuck_y[p["y"]] = stuck_y.get(p["y"], 0) + 1
                        rem += 1
                    else:
                        stuck_y.pop(p["y"], None)
                left = sum(1 for q in pills2 if not q["thanked"])
                self.log(f"    tapped {len(targets)} -> still_unthanked={left} (retry-failed {rem})")
                if rem:
                    # 有没转换成功的：等一会再截一次，仍不行就计入重试
                    time.sleep(0.9)
                    after = self.shot()
                    pills2 = find_pills(after, self.W, self.H)
                    for p in list(stuck_y.keys()):
                        if not any((not q["thanked"]) and abs(q["y"] - p) <= 12 * k for q in pills2):
                            stuck_y.pop(p, None)
                im, pills = after, pills2      # 复用校验截图，省一次截屏
                continue

            if un:
                self.log(f"  [{kind}] WARN {len(un)} unthanked stuck at y={[p['y'] for p in un]}, scroll on")
            # 翻页：用「胶囊位置签名 + 内容区像素差」判断是否真的滚动了
            # （列表底部有一直转的加载小点，整屏 diff 会被动画干扰，所以只比中间内容区）
            before = im
            before_sig = [(p["y"], p["thanked"]) for p in pills]
            self.swipe_px(*SHEET_SWIPE)
            time.sleep(args.scroll_delay)
            first = self.shot()
            after = self.wait_still(first)      # 等滑动惯性停稳再取坐标
            after_pills = find_pills(after, self.W, self.H)
            after_sig = [(p["y"], p["thanked"]) for p in after_pills]
            d = self.diff_band(before, after)
            screens += 1
            moved = (after_sig != before_sig) or d > 3.5
            if not moved:
                time.sleep(1.4)
                after2 = self.shot()
                pills2 = find_pills(after2, self.W, self.H)
                sig2 = [(p["y"], p["thanked"]) for p in pills2]
                d2 = self.diff_band(before, after2)
                if sig2 == before_sig and d2 < 3.5:
                    unchanged += 1
                    self.log(f"  [{kind}] scroll band_diff={d:.2f}/{d2:.2f} pills_same no-change {unchanged}/2")
                    if unchanged >= 2:
                        self.log(f"  [{kind}] bottom reached")
                        break
                    im, pills = after2, pills2
                    continue
                self.log(f"  [{kind}] late content arrived band_diff={d2:.2f}")
                unchanged = 0
                im, pills = after2, pills2
                continue
            unchanged = 0
            stuck_y = {}
            self.log(f"  [{kind}] scroll band_diff={d:.2f} pills {len(pills)}->{len(after_pills)}")
            im, pills = after, after_pills
        return taps

    def diff_band(self, a, b):
        """只比较列表中间内容区（避开顶部头图与底部加载动画）。"""
        H = self.H
        y0, y1 = int(0.30 * H), int(0.86 * H)
        return float(np.abs(a[y0:y1] - b[y0:y1]).mean())

    def wait_still(self, first, tries=3, gap=0.45, thr=0.6):
        """等列表画面静止：滑动惯性/布局动画没停就取坐标是资料卡误弹的根因。"""
        cur = first
        for _ in range(tries):
            time.sleep(gap)
            nxt = self.shot()
            d = self.diff_band(cur, nxt)
            cur = nxt
            if d < thr:
                return nxt
        return cur

    def close_sheet(self, ref_before):
        """关闭半屏列表：点收起圆钮；不行再按返回。返回关闭后的截图。"""
        k = self.k
        for attempt in range(2):
            self.dev.tap(int(CHEVRON[0] * k), int(CHEVRON[1] * k))
            time.sleep(1.2)
            im = self.shot()
            if not has_sheet(im, self.W, self.H):
                return im
            self.log(f"  close sheet attempt {attempt + 1} did not close")
        self.dev.back()
        time.sleep(1.2)
        return self.shot()

    def process_video(self, label=""):
        """当前在视频详情页：点赞列表 + 推荐列表。"""
        args = self.args
        k = self.k
        events = []
        im = self.shot()
        if not is_video_page(im, self.W, self.H):
            self.anomaly("not_video_page", im, "expected video detail page before tapping icons")
            return False, events
        for kind, icon in (("like", ICON_LIKE), ("recommend", ICON_RECOMMEND)):
            if self.stopped():
                break
            pre = self.shot()
            self.dev.tap(int(icon[0] * k), int(icon[1] * k))
            time.sleep(args.open_wait)
            im = self.shot()
            pills = find_pills(im, self.W, self.H)
            opened = bool(pills) or has_sheet(im, self.W, self.H)
            if not opened:
                time.sleep(1.5)
                im = self.shot()
                pills = find_pills(im, self.W, self.H)
                opened = bool(pills) or has_sheet(im, self.W, self.H)
            if not opened:
                self.log(f"  [{kind}] no list opened (maybe zero) -> skip")
                events.append({"kind": kind, "opened": False, "taps": 0})
                continue
            self.log(f"  [{kind}] list opened: pills={len(pills)}")
            im = self.wait_still(im, tries=2, gap=0.35)
            pills = find_pills(im, self.W, self.H)
            t = self.process_sheet(kind, im, pills)
            events.append({"kind": kind, "opened": True, "taps": t})
            self.sheets_done += 1
            im = self.close_sheet(pre)
            if has_sheet(im, self.W, self.H):
                self.anomaly(f"sheet_stuck_{kind}", im, "sheet still open after close attempts")
                return False, events
            if not is_video_page(im, self.W, self.H):
                self.anomaly(f"not_video_after_{kind}", im, "after closing sheet not on video page")
                return False, events
        # 退出视频
        if args.dry_run:
            return True, events
        self.dev.back()
        time.sleep(args.back_wait)
        im = self.shot()
        if (not is_video_page(im, self.W, self.H)) and is_grid_page(im, self.W, self.H):
            return True, events
        # 可能在列表里/其他页：再退一次
        self.log("  ANOMALY? back did not land on grid, try another BACK")
        self.dev.back()
        time.sleep(1.2)
        im = self.shot()
        if (not is_video_page(im, self.W, self.H)) and is_grid_page(im, self.W, self.H):
            return True, events
        self.anomaly("back_not_grid", im, "BACK x2 did not return to profile grid")
        return False, events

    # ---- 宫格页面 ----
    def ensure_top(self):
        """把「视频」列表滑到顶部。"""
        unchanged = 0
        for _ in range(40):
            if self.stopped():
                return
            before = self.shot()
            self.swipe_px(*GRID_SWIPE_DOWN)
            time.sleep(0.9)
            after = self.shot()
            if self.diff(after, before) < 0.5:
                unchanged += 1
                if unchanged >= 2:
                    break
            else:
                unchanged = 0
        self.log("  grid scrolled to top")

    def grid_candidates(self, im, state):
        """当前屏可见完整行里，没处理过的缩略图（从上到下、从左到右）。

        用「出现次序」处理缩略图长得一模一样的情况：
        本屏第 n 次出现该指纹的格子，只有前 n-1 个都被处理过才跳过。
        """
        out = []
        groups = []   # [{"fp": fp, "occ": 本屏出现次数}]
        for row in find_grid_cells(im, self.W, self.H):
            for cell in row["cells"]:
                fp = cell_fp(im, cell)
                grp = None
                for g in groups:
                    if fp_same(g["fp"], fp):
                        grp = g
                        break
                if grp is None:
                    grp = {"fp": fp, "occ": 0}
                    groups.append(grp)
                grp["occ"] += 1
                processed = sum(1 for v in state.videos
                                if v.get("status") in ("done", "failed") and fp_same(v["fp"], fp))
                processed += sum(1 for sf in self.skip_fps if fp_same(sf, fp))
                if grp["occ"] > processed:
                    out.append((cell, fp))
        return out

    def run(self):
        args = self.args
        state = State(args.state)
        self.log(f"=== video_thanks start screen={self.W}x{self.H} state={args.state} "
                 f"(done={sum(1 for v in state.videos if v.get('status') == 'done')}) ===")
        im = self.shot()
        # 起始状态自愈：半屏列表→收起；视频页→返回；再不行才报异常
        for _ in range(3):
            if is_video_page(im, self.W, self.H):
                self.log("  currently on a video page -> BACK to grid")
                self.dev.back()
                time.sleep(1.5)
                im = self.shot()
                continue
            if has_sheet(im, self.W, self.H):
                self.log("  currently a sheet open -> close")
                self.dev.tap(int(CHEVRON[0] * self.k), int(CHEVRON[1] * self.k))
                time.sleep(1.2)
                im = self.shot()
                continue
            break
        if not is_grid_page(im, self.W, self.H):
            self.anomaly("start_not_grid", im, "not on 视频 tab grid; put phone on profile→视频 tab first")
            return 2

        self.ensure_top()
        no_new_swipes = 0
        processed_this_run = 0
        guard = 0
        while guard < 400 and not self.stopped():
            guard += 1
            if args.max_videos and processed_this_run >= args.max_videos:
                self.log(f"reached --max-videos {args.max_videos}, stop")
                break
            im = self.shot()
            if is_video_page(im, self.W, self.H):
                # 意外停在视频页：退回去
                self.log("  unexpectedly on video page -> BACK")
                self.dev.back()
                time.sleep(1.3)
                continue
            rows = find_grid_cells(im, self.W, self.H)
            if not rows:
                self.log("  no complete grid row visible; try scroll")
                self.swipe_px(*GRID_SWIPE)
                time.sleep(args.scroll_delay)
                continue
            cands = self.grid_candidates(im, state)
            if not cands:
                before = im
                self.swipe_px(*GRID_SWIPE)
                time.sleep(args.scroll_delay)
                after = self.shot()
                d = self.diff(after, before)
                if d < 0.5:
                    time.sleep(1.8)
                    after2 = self.shot()
                    if self.diff(after2, before) < 0.5:
                        no_new_swipes += 1
                        self.log(f"  grid scroll diff={d:.2f} no-change {no_new_swipes}/3")
                        if no_new_swipes >= 3:
                            self.log("=== grid bottom reached: no unprocessed video ===")
                            break
                        continue
                no_new_swipes = 0
                self.log(f"  grid scroll diff={d:.2f} (all visible done, scroll for more)")
                continue
            no_new_swipes = 0
            cell, fp = cands[0]
            if args.dry_run:
                self.log(f"  DRY: would open cell at ({cell['cx']},{cell['cy']}) row y={cell['y0']}..{cell['y1']}")
                break
            self.log(f"--- video #{processed_this_run + 1} cell=({cell['cx']},{cell['cy']}) "
                     f"row={cell['y0']}..{cell['y1']} ---")
            self.dev.tap(cell["cx"], cell["cy"])
            time.sleep(args.open_wait)
            im2 = self.shot()
            if not is_video_page(im2, self.W, self.H):
                # 可能是加载慢：再等两轮；还不行才是真的没打开（私密/异常）
                for _ in range(2):
                    time.sleep(2.2)
                    im2 = self.shot()
                    if is_video_page(im2, self.W, self.H):
                        break
            if not is_video_page(im2, self.W, self.H):
                self.anomaly("cell_tap_no_video", im2, f"tapped ({cell['cx']},{cell['cy']}) but not video page")
                state.add(fp, {"status": "failed", "events": [], "ts": time.strftime("%F %T"),
                               "note": "tap did not open video"})
                # 若打开了别的页面，退回宫格
                if not is_grid_page(im2, self.W, self.H):
                    self.dev.back()
                    time.sleep(1.2)
                continue

            ok, events = self.process_video()
            taps = sum(e.get("taps", 0) for e in events)
            if ok:
                processed_this_run += 1
                self.videos_done += 1
                state.add(fp, {"status": "done", "events": events, "ts": time.strftime("%F %T")})
                self.log(f"--- video done: taps={taps} total_taps={self.total_taps} "
                         f"videos_done={self.videos_done} ---")
            else:
                self.anomaly("video_failed", self.shot(), f"process_video failed events={events}")
                # 记为 retry：下次运行会重试这个视频；本次运行内跳过免得死循环
                state.add(fp, {"status": "retry", "events": events, "ts": time.strftime("%F %T")})
                self.skip_fps.append(fp)
                # 恢复到宫格：视频页→BACK；列表/资料卡→点收起或 BACK
                for _ in range(8):
                    im3 = self.shot()
                    if is_grid_page(im3, self.W, self.H) and not is_video_page(im3, self.W, self.H):
                        break
                    if is_video_page(im3, self.W, self.H):
                        self.dev.back()
                        time.sleep(1.2)
                    elif find_pills(im3, self.W, self.H) or has_sheet(im3, self.W, self.H):
                        self.dev.tap(int(CHEVRON[0] * self.k), int(CHEVRON[1] * self.k))
                        time.sleep(1.1)
                    else:
                        self.dev.back()
                        time.sleep(1.0)
                processed_this_run += 1
                if args.stop_on_anomaly:
                    self.log("stop_on_anomaly set -> exit for visual repair")
                    break
        self.log(f"=== video_thanks end: videos_done={self.videos_done} sheets={self.sheets_done} "
                 f"taps={self.total_taps} ===")
        return 0


GRID_SWIPE_DOWN = (610, 1000, 610, 2250, 500)


def selftest():
    """合成 8 种规格的胶囊按钮（含实测两种规格 159/169/192/207 宽），验证 find_pills 自适应。"""
    W, H = 1220, 2712
    cases = [(159, 78, False), (169, 78, False), (192, 78, True), (207, 78, True),
             (120, 60, False), (260, 100, True), (200, 96, False), (150, 74, True)]
    fails = 0
    for (pw, ph, thanked) in cases:
        im = np.full((H, W, 3), 255, np.uint8)
        # 背景放几行灰分隔线 + 干扰文字块，模拟真实列表
        for yy in range(900, 2600, 177):
            cv2.line(im, (40, yy), (1180, yy), (251, 251, 251), 2)
        x0, y0 = 1187 - pw, 1200
        cv2.rectangle(im, (x0, y0), (x0 + pw - 1, y0 + ph - 1), (242, 242, 242), -1)
        tx0 = x0 + int(pw * 0.36)
        for i in range(4):   # 用几根细竖条近似文字笔画（真实笔画细，形态学闭运算能填上）
            bx = tx0 + i * int(pw * 0.14)
            cv2.rectangle(im, (bx, y0 + int(ph * 0.30)), (bx + max(3, int(pw * 0.05)), y0 + int(ph * 0.70)),
                          (25, 25, 25), -1)
        if thanked:
            cv2.circle(im, (x0 + int(pw * 0.17), y0 + ph // 2), max(4, int(ph * 0.20)), (205, 65, 65), -1)
        pills = find_pills(im.astype(np.int16), W, H)
        ok = (len(pills) == 1 and pills[0]["thanked"] == thanked
              and abs(pills[0]["w"] - pw) <= 12 and abs(pills[0]["h"] - ph) <= 8)
        print(("PASS" if ok else "FAIL"),
              f"w={pw:3d} h={ph:3d} thanked={str(thanked):5s} -> {pills}")
        fails += 0 if ok else 1
    print("selftest:", "PASS" if fails == 0 else f"FAIL({fails})")
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description="微信视频号：逐视频自动点「谢谢」（点赞+推荐列表）")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--adb", default=None)
    ap.add_argument("--log", default=os.path.join(HERE, "video_thanks.log"))
    ap.add_argument("--state", default=os.path.join(HERE, "video_thanks_state.json"))
    ap.add_argument("--fresh", action="store_true", help="清空进度记录")
    ap.add_argument("--dry-run", action="store_true", help="只识别不点击")
    ap.add_argument("--max-videos", type=int, default=0, help="本次最多处理多少个视频（0=不限）")
    ap.add_argument("--max-sheet-screens", type=int, default=400, help="单个列表最多翻多少屏")
    ap.add_argument("--tap-delay", type=float, default=0.52, help="批量点谢谢时每次间隔秒（实测 0.5 稳；<0.5 易触发行误点弹资料卡）")
    ap.add_argument("--after-tap-wait", type=float, default=0.5, help="一批点完后到截图校验的等待秒")
    ap.add_argument("--open-wait", type=float, default=1.8, help="点开视频/列表后等待秒")
    ap.add_argument("--scroll-delay", type=float, default=0.45, help="滑动后首张截图前等待秒（随后还会等画面静止）")
    ap.add_argument("--back-wait", type=float, default=1.2, help="返回后等待秒")
    ap.add_argument("--heartbeat", type=float, default=120.0, help="每 N 秒存一张现场图 debug/live.jpg（0=关）")
    ap.add_argument("--max-shot-fails", type=int, default=12, help="连续截图失败多少次后判定掉线退出（每次约10s，默认约2分钟）")
    ap.add_argument("--stop-on-anomaly", action="store_true", help="遇到异常立即停下交给人工/视觉修复")
    ap.add_argument("--selftest", action="store_true", help="离线自检：多规格胶囊按钮自适应识别")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())

    if args.fresh and os.path.exists(args.state):
        os.remove(args.state)

    adb_path = find_adb(args.adb)
    serial = pick_serial(adb_path, args.serial)
    dev = Device(adb_path, serial)
    W, H = dev.screen_size()
    log(f"device serial={serial} adb={adb_path} screen={W}x{H}", args.log)
    runner = Runner(dev, W, H, args, args.log)
    try:
        code = runner.run()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        log("interrupted by user", args.log)
        code = 130
    sys.exit(code if code is not None else 0)


if __name__ == "__main__":
    main()
