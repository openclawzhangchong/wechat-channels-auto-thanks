#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微信视频号「点赞」列表自动点「谢谢」脚本（adb + OpenCV）。

用法:
    python auto_thanks.py                 # 自动找设备，循环点到底再回顶
    python auto_thanks.py --dry-run       # 只识别不点击，打印检测结果
    python auto_thanks.py --once          # 只跑一遍，到底就退出
    python auto_thanks.py --max-taps 50   # 最多点 50 个
    python auto_thanks.py --serial XXX    # 指定设备
停止:
    Ctrl+C，或 touch 日志同目录下的 stop.flag，或结束进程
"""
import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import time

import cv2
import numpy as np
from PIL import Image

# 基准分辨率（检测阈值按 1220x2712 标定，其它分辨率按宽度等比缩放）
BASE_W = 1220.0

HERE = os.path.dirname(os.path.abspath(__file__))


def log(msg, log_path):
    line = time.strftime("%H:%M:%S ") + str(msg)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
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
        except subprocess.TimeoutExpired:
            return b""

    def reconnect(self):
        try:
            subprocess.run([self.adb_path, "reconnect"], capture_output=True, timeout=10)
        except Exception:
            pass

    def screenshot(self):
        """带重试的截图：adb 偶发掉线时 screencap 返回空数据，不能直接抛异常把循环弄死。"""
        last_err = ""
        for attempt in range(8):
            data = self.run("exec-out", "screencap", "-p", timeout=20)
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                try:
                    arr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                    if arr is None:
                        raise ValueError("empty decode")
                    return arr[:, :, ::-1].astype(np.int16)  # BGR->RGB
                except Exception as e:  # 残缺 PNG
                    last_err = repr(e)
            else:
                last_err = f"bad screencap data len={len(data)}"
            if attempt in (2, 5):
                self.reconnect()
            time.sleep(1.5)
        raise RuntimeError(f"screenshot failed after retries: {last_err}")

    def tap(self, x, y):
        self.run("shell", "input", "tap", str(int(x)), str(int(y)))

    def swipe(self, x1, y1, x2, y2, dur_ms):
        self.run("shell", "input", "swipe", str(int(x1)), str(int(y1)),
                 str(int(x2)), str(int(y2)), str(int(dur_ms)))

    def screen_size(self):
        out = self.run("shell", "wm", "size").decode("utf-8", "ignore")
        m = re.search(r"Override size:\s*(\d+)x(\d+)", out)
        if not m:
            m = re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        if not m:
            raise SystemExit("无法获取屏幕分辨率: " + out)
        return int(m.group(1)), int(m.group(2))

    def is_awake(self):
        out = self.run("shell", "dumpsys", "power").decode("utf-8", "ignore")
        return "mWakefulness=Awake" in out

    def wake(self):
        self.run("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(1.0)
        self.swipe(610, 2200, 610, 800, 300)
        time.sleep(1.0)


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


def find_pills(im, W, H):
    """识别屏幕上的「谢谢 / 已感谢」胶囊按钮。

    特征（按 1220 宽标定，随分辨率等比缩放）:
      - 浅灰背景 (#E8~#FA 附近、近中性色)，圆角矩形
      - 位置在列表左侧: x≈210, 宽 153(谢谢) / 186(已感谢), 高 66
      - 「已感谢」带红色花朵图标(红像素)，且更宽
    返回按 y 排序的 [{x,y,w,h,thanked}]
    """
    k = W / BASE_W
    r, g, b = im[:, :, 0], im[:, :, 1], im[:, :, 2]
    gray = (r > 232) & (r < 250) & (np.abs(r - g) <= 4) & (np.abs(g - b) <= 4)
    mask = gray.astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    pills = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if (190 * k <= x <= 230 * k and 140 * k <= w <= 200 * k
                and 55 * k <= h <= 80 * k and area > 4000 * k * k):
            sub = im[y:y + h, x:x + w]
            red = int(((sub[:, :, 0] > 180) & (sub[:, :, 1] < 140) & (sub[:, :, 2] < 140)).sum())
            thanked = (red > 0) or (w >= 170 * k)
            pills.append(dict(x=int(x), y=int(y), w=int(w), h=int(h), thanked=bool(thanked)))
    pills.sort(key=lambda p: p["y"])
    return pills



def extract_templates(shot, W, H):
    """从一张稳定截图里裁出「谢谢」「已感谢」胶囊模板（OpenCV 模板匹配用来锁定按钮）。"""
    pills = find_pills(shot, W, H)
    t_thanks = t_thanked = None
    for p in pills:
        crop = shot[p["y"]:p["y"] + p["h"], p["x"]:p["x"] + p["w"]].astype(np.uint8)
        if not p["thanked"] and t_thanks is None:
            t_thanks = crop
        if p["thanked"] and t_thanked is None:
            t_thanked = crop
    return t_thanks, t_thanked


def find_pills_tm(shot, templates, W, H, thresh=0.88):
    """模板匹配锁定按钮（只在左侧按钮列区域搜索，速度 <50ms）。返回按 y 排序的列表。"""
    x0, x1 = int(0.10 * W), int(0.42 * W)
    region = shot[:, x0:x1].astype(np.uint8)
    found = []
    for thanked, tpl in templates:
        if tpl is None:
            continue
        if tpl.shape[0] >= region.shape[0] or tpl.shape[1] >= region.shape[1]:
            continue
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= thresh)
        if len(xs) == 0:
            continue
        scores = res[ys, xs]
        for idx in np.argsort(-scores):
            x, y, sc = int(xs[idx]), int(ys[idx]), float(scores[idx])
            if any(abs(x - f["x"]) < 20 and abs(y - f["y"]) < 20 for f in found):
                continue
            found.append(dict(x=x + x0, y=y, w=int(tpl.shape[1]), h=int(tpl.shape[0]),
                              thanked=bool(thanked), score=sc))
    found.sort(key=lambda r: r["y"])
    # 两种模板同一位置只留分数高的
    final = []
    for r in found:
        dup = None
        for f in final:
            if abs(r["y"] - f["y"]) < 30 and abs(r["x"] - f["x"]) < 30:
                dup = f
                break
        if dup is None:
            final.append(r)
        elif r["score"] > dup["score"]:
            dup.update(r)
    final.sort(key=lambda r: r["y"])
    return final


def run_fast(dev, W, H, k, args, log_path, stop_flag, safe_shot):
    """快速模式 v3（模板锁定 + 批量连点 + 等界面静止 + 误入自动返回）。

    实测数据（本机 1220x2712）：
      - 点击「谢谢」变「已感谢」是原地变化，不改变行位置（连续 4 次验证位置不变）
      - 真正会动的是滑动：滑完命令返回后列表还要惯性滑动约 2.3~3.0s 才完全静止；
        之前快速模式翻页后只等 0.8s 就截图取坐标，坐标是滑动中途的 → 点偏到行上 → 打开视频
    所以这里：滑动后用连续截图比对，直到「连续两张完全一致」才认为静止；
    静止后再用模板匹配锁定按钮，从下往上一条 shell 命令批量连点，点完截图校验补点；
    万一还是离开了列表页（检测不到任何胶囊）→ 自动按返回键回到列表。
    """
    def stopped():
        return os.path.exists(stop_flag)

    def L(msg):
        log(msg, log_path)

    def swipe_up():
        dev.swipe(W // 2, int(0.78 * H), W // 2, int(0.42 * H), 800)

    def swipe_down():
        dev.swipe(W // 2, int(0.42 * H), W // 2, int(0.78 * H), 800)

    gap = args.fast_tap_delay
    total_tapped = 0
    screen_no = 0
    passes = 0
    templates = None
    pills_prev_had = True

    def wait_settle(after_swipe=False):
        """连续截图直到画面静止（两张完全一致）。返回静止截图。"""
        prev = None
        last = None
        for _ in range(12):
            if stopped():
                raise SystemExit(0)
            time.sleep(0.25 if prev is None else 0.15)
            s = safe_shot()
            last = s
            if prev is not None and float(np.abs(s - prev).mean()) < 0.08:
                return s
            prev = s
        return last

    def detect(shot):
        nonlocal templates
        if templates is None or templates[0][1] is None or templates[1][1] is None:
            t1, t2 = extract_templates(shot, W, H)
            old = templates or [(False, None), (True, None)]
            templates = [(False, t1 if t1 is not None else old[0][1]),
                         (True, t2 if t2 is not None else old[1][1])]
        if templates[0][1] is not None and templates[1][1] is not None:
            pills = find_pills_tm(shot, templates, W, H)
            if pills:
                return pills
        return find_pills(shot, W, H)  # 兜底：几何检测

    def back_to_list():
        """检测不到胶囊时，按返回键尝试回到点赞列表页。"""
        for _ in range(2):
            if stopped():
                return None
            L("  检测不到按钮，按返回键尝试回列表页")
            dev.run("shell", "input", "keyevent", "KEYCODE_BACK")
            time.sleep(1.0)
            s = wait_settle()
            if detect(s):
                L("  已自动返回列表页")
                return s
        return None

    L(f"=== fast v3 loop start (tap_gap={gap}s) ===")
    shot = wait_settle()
    while screen_no < args.max_screens and not stopped():
        passes += 1
        L(f"--- pass {passes} ---")
        taps_this_pass = 0
        unchanged = 0
        while screen_no < args.max_screens and not stopped():
            if not dev.is_awake():
                L("  screen appears off -> waking")
                dev.wake()
            screen_no += 1
            pills = detect(shot)
            if not pills and pills_prev_had:
                recovered = back_to_list()
                if recovered is None:
                    L("WARN: 回不到列表页，停止（请手动检查手机界面）")
                    L(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===")
                    return
                shot = recovered
                pills = detect(shot)
            unthanked = [p for p in pills if not p["thanked"] and p["y"] + p["h"] <= H - 4]
            L(f"screen {screen_no}: pills={len(pills)} unthanked={len(unthanked)}")
            pills_prev_had = bool(pills)

            # 批量连点：从下往上（下面的先点），一条 shell 命令串行执行
            rounds = 0
            while unthanked and rounds < 3 and not stopped():
                rounds += 1
                pts = [(p["x"] + p["w"] // 2, p["y"] + p["h"] // 2)
                       for p in sorted(unthanked, key=lambda q: -q["y"])]
                if args.max_taps and total_tapped + len(pts) > args.max_taps:
                    pts = pts[: args.max_taps - total_tapped]
                if not pts:
                    break
                parts = []
                for i, (x, y) in enumerate(pts):
                    parts.append(f"input tap {x} {y}")
                    if i < len(pts) - 1:
                        parts.append(f"sleep {gap}")
                dev.run("shell", "; ".join(parts), timeout=120)
                for x, y in pts:
                    total_tapped += 1
                    taps_this_pass += 1
                    L(f"  tap #{total_tapped} at ({x},{y})")
                time.sleep(0.35)
                shot = safe_shot()  # 点击是原地变化（不位移），单张截图确认即可
                pills = detect(shot)
                if not pills and pills_prev_had:
                    recovered = back_to_list()
                    if recovered is None:
                        L("WARN: 回不到列表页，停止")
                        L(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===")
                        return
                    shot = recovered
                    pills = detect(shot)
                unthanked = [p for p in pills if not p["thanked"] and p["y"] + p["h"] <= H - 4]
                if unthanked:
                    L(f"  verify round {rounds}: {len(unthanked)} unthanked remain, retry")

            if args.max_taps and total_tapped >= args.max_taps:
                L(f"reached --max-taps {args.max_taps}, exit")
                L(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===")
                return

            # 翻页：滑完必须等画面真正静止（惯性滑动约 2.3~3s）
            before = shot
            swipe_up()
            after = wait_settle(after_swipe=True)
            diff = float(np.abs(after - before).mean())
            L(f"  scroll diff={diff:.2f} taps_this_pass={taps_this_pass} total={total_tapped}")
            if diff < 0.3:
                time.sleep(1.5)  # 可能正在加载更多
                after2 = wait_settle()
                if float(np.abs(after2 - before).mean()) < 0.3:
                    unchanged += 1
                    L(f"  no change ({unchanged}/3)")
                    if unchanged >= 3:
                        L(f"=== bottom reached. taps_this_pass={taps_this_pass} ===")
                        break
                    swipe_up()
                    shot = wait_settle(after_swipe=True)
                    continue
                unchanged = 0
                shot = after2
                continue
            unchanged = 0
            shot = after

        if args.once or stopped():
            break
        if taps_this_pass == 0 and passes > 1:
            L(f"idle pass: no new thanks buttons; wait {args.idle_wait}s then re-check")
            for _ in range(args.idle_wait):
                if stopped():
                    break
                time.sleep(1.0)
            if stopped():
                break
        for _ in range(10):
            if stopped():
                break
            swipe_down()
            time.sleep(0.8)
        time.sleep(1.0)
        L(f"=== back to top (pass {passes} done, total_tapped={total_tapped}) ===")
        shot = wait_settle()
    L(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===")


def main():
    ap = argparse.ArgumentParser(description="微信视频号点赞列表自动点「谢谢」")
    ap.add_argument("--serial", default=None, help="adb 设备序列号，默认自动选唯一设备")
    ap.add_argument("--adb", default=None, help="adb 可执行文件路径")
    ap.add_argument("--log", default=os.path.join(HERE, "auto_thanks.log"))
    ap.add_argument("--dry-run", action="store_true", help="只识别不点击不滑动")
    ap.add_argument("--once", action="store_true", help="只跑一遍，到底即退出")
    ap.add_argument("--max-taps", type=int, default=0, help="最多点击多少个（0=不限）")
    ap.add_argument("--max-screens", type=int, default=2000, help="最多扫描多少屏")
    ap.add_argument("--idle-wait", type=int, default=20, help="空跑一轮后等待秒数")
    ap.add_argument("--tap-delay", type=float, default=1.0, help="稳健模式每次点击后等待秒数")
    ap.add_argument("--fast", action="store_true", help="快速模式：点后只等0.25s即确认、翻页更远更快、复用截图（仍然逐次截图防错位）")
    ap.add_argument("--fast-tap-delay", type=float, default=0.8, help="快速模式批量连点的间隔秒数（实测 0.25s 微信会吞点击，0.8s 稳定生效）")
    ap.add_argument("--fast-settle", type=float, default=0.8, help="快速模式滑动后等待秒数")
    args = ap.parse_args()

    adb_path = find_adb(args.adb)
    serial = pick_serial(adb_path, args.serial)
    dev = Device(adb_path, serial)
    W, H = dev.screen_size()
    k = W / BASE_W
    log_path = args.log
    stop_flag = os.path.join(os.path.dirname(os.path.abspath(log_path)), "stop.flag")

    def stopped():
        return os.path.exists(stop_flag)

    def swipe_up():
        dev.swipe(W // 2, int(0.70 * H), W // 2, int(0.44 * H), 900)

    def swipe_down():
        dev.swipe(W // 2, int(0.37 * H), W // 2, int(0.70 * H), 900)

    log(f"=== loop start adb={adb_path} serial={serial} screen={W}x{H} k={k:.3f} ===", log_path)

    def safe_shot():
        """循环里用的截图：掉线/空数据时无限重连重试，直到恢复或用户叫停。"""
        while not stopped():
            try:
                return dev.screenshot()
            except RuntimeError as e:
                log(f"  screenshot failed: {e}; reconnect & retry in 3s", log_path)
                dev.reconnect()
                time.sleep(3.0)
        raise SystemExit(0)

    if args.dry_run:
        im = dev.screenshot()
        pills = find_pills(im, W, H)
        log(f"detected {len(pills)} pills:", log_path)
        for p in pills:
            log(f"  y={p['y']} w={p['w']} h={p['h']} -> {'已感谢' if p['thanked'] else '谢谢'}", log_path)
        return

    if args.fast:
        run_fast(dev, W, H, k, args, log_path, stop_flag, safe_shot)
        return

    total_tapped = 0
    screen_no = 0
    passes = 0
    while screen_no < args.max_screens and not stopped():
        passes += 1
        log(f"--- pass {passes} ---", log_path)
        taps_this_pass = 0
        unchanged = 0
        while screen_no < args.max_screens and not stopped():
            if not dev.is_awake():
                log("  screen appears off -> waking", log_path)
                dev.wake()
            screen_no += 1
            shot = safe_shot()
            pills = find_pills(shot, W, H)
            unthanked = [p for p in pills if not p["thanked"]]
            log(f"screen {screen_no}: pills={len(pills)} unthanked={len(unthanked)}", log_path)

            # 逐个点掉本屏未感谢的按钮（每点一次重截图，因为布局会轻微位移）
            last_y = None
            retry = 0
            for _ in range(60):
                if stopped():
                    break
                if args.max_taps and total_tapped >= args.max_taps:
                    log(f"reached --max-taps {args.max_taps}, exit", log_path)
                    log(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===", log_path)
                    return
                shot = safe_shot()
                pills = find_pills(shot, W, H)
                unthanked = [p for p in pills if not p["thanked"] and p["y"] + p["h"] <= H - 4]
                if not unthanked:
                    break
                p = unthanked[0]
                if last_y is not None and abs(p["y"] - last_y) <= 10 * k:
                    retry += 1
                    if retry >= 3:
                        log(f"  WARN: pill at y={p['y']} did not convert after retries, skip", log_path)
                        break
                else:
                    retry = 0
                last_y = p["y"]
                cx, cy = p["x"] + p["w"] // 2, p["y"] + p["h"] // 2
                dev.tap(cx, cy)
                total_tapped += 1
                taps_this_pass += 1
                log(f"  tap #{total_tapped} at ({cx},{cy}) [pill y={p['y']}]", log_path)
                time.sleep(args.tap_delay)

            shot_after = safe_shot()
            left = [p for p in find_pills(shot_after, W, H) if not p["thanked"]]
            if left:
                log(f"  WARN: {len(left)} unthanked remain: {[p['y'] for p in left]}", log_path)

            before = shot_after
            swipe_up()
            time.sleep(1.5)
            after = safe_shot()
            diff = float(np.abs(after - before).mean())
            log(f"  scroll diff={diff:.2f} taps_this_pass={taps_this_pass} total={total_tapped}", log_path)
            if diff < 0.3:
                time.sleep(2.5)  # 可能正在加载更多
                after2 = safe_shot()
                if float(np.abs(after2 - before).mean()) < 0.3:
                    unchanged += 1
                    log(f"  no change ({unchanged}/3)", log_path)
                    if unchanged >= 3:
                        log(f"=== bottom reached. taps_this_pass={taps_this_pass} ===", log_path)
                        break
                    swipe_up()
                    time.sleep(1.8)
                else:
                    unchanged = 0
            else:
                unchanged = 0

        if args.once or stopped():
            break
        if taps_this_pass == 0 and passes > 1:
            log(f"idle pass: no new thanks buttons; wait {args.idle_wait}s then re-check", log_path)
            for _ in range(args.idle_wait):
                if stopped():
                    break
                time.sleep(1.0)
            if stopped():
                break
        for _ in range(10):
            if stopped():
                break
            swipe_down()
            time.sleep(1.0)
        time.sleep(1.5)
        log(f"=== back to top (pass {passes} done, total_tapped={total_tapped}) ===", log_path)

    log(f"=== loop end: screens={screen_no} total_tapped={total_tapped} ===", log_path)


if __name__ == "__main__":
    main()
