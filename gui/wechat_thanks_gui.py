#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微信视频号「点赞」列表自动点「谢谢」——桌面 GUI 版（Windows exe）。

本地使用：配置以明文保存在 exe 同目录 wechat_thanks_config.json。
控制循环沿用 scripts/auto_thanks.py：adb + OpenCV 识别胶囊按钮；
可选用 OpenAI 兼容的大模型视觉接口兜底/接管识别。
"""
import base64
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

import cv2
import numpy as np
from PIL import Image

try:
    import tkinter as tk
    from tkinter import ttk, scrolledtext
except Exception as e:  # pragma: no cover
    raise SystemExit("tkinter 不可用: %r" % (e,))

BASE_W = 1220.0

DEFAULT_CONFIG = {
    "base_url": "http://127.0.0.1:7866/v1",
    "api_key": "18596950010",
    "model": "zc",
    "mode": "auto",        # auto / cv / llm
    "speed": "slow",       # slow / fast
    "fast_tap_delay": 0.55,
    "dry_run": False,
    "tap_delay": 1.0,
    "idle_wait": 20,
}

MODE_LABELS = [
    ("auto", "自动（本地CV优先，识别不到时用大模型）"),
    ("cv", "仅本地 CV 识别"),
    ("llm", "仅大模型识别"),
]

SPEED_LABELS = [
    ("slow", "稳健（现状：每点一次重截图确认）"),
    ("fast", "快速（模板锁定+批量连点+等静止，约2.5倍速）"),
]


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(app_dir(), "wechat_thanks_config.json")


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        if os.path.isfile(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in cfg:
                    if k in data:
                        cfg[k] = data[k]
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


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
    return None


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
        except Exception:
            return b""

    def reconnect(self):
        try:
            subprocess.run([self.adb_path, "reconnect"], capture_output=True, timeout=10)
        except Exception:
            pass

    def screenshot(self):
        last_err = ""
        for attempt in range(8):
            data = self.run("exec-out", "screencap", "-p", timeout=20)
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                try:
                    return np.array(Image.open(io.BytesIO(data)).convert("RGB")).astype(np.int16)
                except Exception as e:
                    last_err = repr(e)
            else:
                last_err = "bad screencap data len=%d" % len(data)
            if attempt in (2, 5):
                self.reconnect()
            time.sleep(1.5)
        raise RuntimeError("screenshot failed: " + last_err)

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
            raise RuntimeError("无法获取屏幕分辨率: " + out)
        return int(m.group(1)), int(m.group(2))

    def is_awake(self):
        out = self.run("shell", "dumpsys", "power").decode("utf-8", "ignore")
        return "mWakefulness=Awake" in out

    def wake(self, W, H):
        self.run("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(1.0)
        self.swipe(W // 2, int(0.81 * H), W // 2, int(0.30 * H), 300)
        time.sleep(1.0)


def list_devices(adb_path):
    try:
        out = subprocess.run([adb_path, "devices"], capture_output=True, timeout=10).stdout
    except Exception:
        return []
    devs = []
    for line in out.decode("utf-8", "ignore").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    return devs


def find_pills(im, W, H):
    """识别「谢谢 / 已感谢」胶囊按钮（按 1220 宽标定，随分辨率等比缩放）。"""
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
    """从稳定截图裁出「谢谢」「已感谢」胶囊模板，供 OpenCV 模板匹配锁定按钮。"""
    pills = find_pills(shot, W, H)
    t1 = t2 = None
    for p in pills:
        crop = shot[p["y"]:p["y"] + p["h"], p["x"]:p["x"] + p["w"]].astype(np.uint8)
        if not p["thanked"] and t1 is None:
            t1 = crop
        if p["thanked"] and t2 is None:
            t2 = crop
    return t1, t2


def find_pills_tm(shot, templates, W, H, thresh=0.88):
    """模板匹配锁定按钮（只在左侧按钮列区域搜索）。返回按 y 排序列表。"""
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


def llm_find_thanks(im, cfg, log):
    """调用 OpenAI 兼容视觉接口，返回截图上「谢谢」按钮中心像素坐标列表；失败返回 None。"""
    try:
        pil = Image.fromarray(im.astype(np.uint8))
        w = 610
        h = max(1, round(pil.height * w / pil.width))
        small = pil.resize((w, h))
        buf = io.BytesIO()
        small.save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode()
        prompt = (
            "这是一个手机截图（微信视频号点赞列表页）。每条通知下方有一个胶囊按钮：未感谢的显示「谢谢」，"
            "已感谢的显示「已感谢」。" + ("图片尺寸为 %dx%d 像素。" % (w, h)) +
            "请找出图中所有显示「谢谢」的按钮（不要「已感谢」），返回它们的中心点像素坐标。"
            "只输出 JSON 数组，格式: [{\"x\": 123, \"y\": 456}]，不要输出其它内容。"
        )
        body = {
            "model": cfg["model"],
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                ],
            }],
            "temperature": 0,
        }
        url = cfg["base_url"].rstrip("/") + "/chat/completions"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + cfg["api_key"]},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        m = re.search(r"\[[\s\S]*\]", str(content))
        if not m:
            log("大模型返回无法解析: " + str(content)[:120])
            return None
        arr = json.loads(m.group(0))
        H, W = im.shape[0], im.shape[1]
        sx = W / float(w)
        sy = H / float(h)
        pts = []
        for it in arr:
            if not isinstance(it, dict):
                continue
            try:
                x = float(it.get("x", -1)) * sx
                y = float(it.get("y", -1)) * sy
            except Exception:
                continue
            if 0.12 * W <= x <= 0.45 * W and 0.05 * H <= y <= 0.985 * H:
                pts.append((int(x), int(y)))
        return pts
    except Exception as e:
        log("大模型调用失败: " + repr(e))
        return None


class Engine:
    """后台循环线程：点谢谢 + 翻页 + 暂停/继续/停止。"""

    def __init__(self, cfg, log_cb, status_cb):
        self.cfg = cfg
        self.log = log_cb
        self.status = status_cb
        self.thread = None
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()  # set = 运行，clear = 暂停
        self.state = "stopped"  # stopped / running / paused
        self.total_tapped = 0
        self.screen_no = 0
        self.serial = ""

    # ---- 外部控制 ----
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.pause_event.set()
        self.total_tapped = 0
        self.screen_no = 0
        self.state = "running"
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def pause(self):
        if self.state == "running":
            self.pause_event.clear()
            self.state = "paused"
            self.status("paused", self.total_tapped, self.screen_no)

    def resume(self):
        if self.state == "paused":
            self.pause_event.set()
            self.state = "running"
            self.status("running", self.total_tapped, self.screen_no)

    def stop(self):
        self.stop_event.set()
        self.pause_event.set()
        if self.thread:
            self.thread.join(timeout=5.0)
        self.state = "stopped"
        self.status("stopped", self.total_tapped, self.screen_no)

    # ---- 暂停/停止等待 ----
    def _wait_if_paused(self):
        if not self.pause_event.is_set():
            self.log("已暂停（点「继续」恢复）")
            self.status("paused", self.total_tapped, self.screen_no)
            while not self.pause_event.wait(0.2):
                if self.stop_event.is_set():
                    return False
            if not self.stop_event.is_set():
                self.log("继续运行")
                self.status("running", self.total_tapped, self.screen_no)
        return not self.stop_event.is_set()

    def _sleep(self, sec):
        end = time.time() + sec
        while time.time() < end:
            if self.stop_event.is_set():
                return False
            if not self.pause_event.is_set():
                if not self._wait_if_paused():
                    return False
                end = time.time() + sec
            time.sleep(0.1)
        return not self.stop_event.is_set()

    # ---- 主循环 ----
    def _run(self):
        try:
            self._loop()
        except Exception as e:
            self.log("循环异常退出: %r" % (e,))
        finally:
            if self.state != "stopped":
                self.state = "stopped"
            self.status("stopped", self.total_tapped, self.screen_no)

    def _safe_shot(self, dev):
        while not self.stop_event.is_set():
            if not self.pause_event.is_set():
                if not self._wait_if_paused():
                    return None
            try:
                return dev.screenshot()
            except RuntimeError as e:
                self.log("截图失败: %s，3 秒后重连重试" % e)
                dev.reconnect()
                if not self._sleep(3.0):
                    return None
        return None

    def _loop(self):
        cfg = self.cfg
        adb_path = find_adb()
        if not adb_path:
            self.log("找不到 adb，请确认已安装 Android platform-tools 并连接手机")
            return
        devs = list_devices(adb_path)
        if not devs:
            self.log("没有在线的 adb 设备：请检查 USB 连接与调试授权")
            return
        sel = str(cfg.get("serial", "") or "").strip()
        self.serial = sel if sel in devs else devs[0]
        dev = Device(adb_path, self.serial)
        W, H = dev.screen_size()
        k = W / BASE_W
        mode = cfg.get("mode", "auto")
        dry = bool(cfg.get("dry_run", False))
        self.log("启动：设备=%s 分辨率=%dx%d 模式=%s%s" % (
            self.serial, W, H, mode, " [演练模式]" if dry else ""))
        self.status("running", self.total_tapped, self.screen_no)

        if dry:
            shot = self._safe_shot(dev)
            if shot is None:
                return
            self.screen_no = 1
            pills = find_pills(shot, W, H)
            un = [p for p in pills if not p["thanked"]]
            self.log("演练：本地CV识别到 %d 个胶囊（未感谢 %d 个）" % (len(pills), len(un)))
            for p in pills:
                self.log("  胶囊 y=%d -> %s" % (p["y"], "已感谢" if p["thanked"] else "谢谢"))
            if mode in ("auto", "llm") and (mode == "llm" or len(pills) == 0):
                pts = llm_find_thanks(shot, cfg, self.log)
                self.log("演练：大模型识别结果=%s" % (pts if pts is not None else "失败"))
            self.status("running", self.total_tapped, self.screen_no)
            self.log("演练结束（未点击、未滑动）")
            return

        if cfg.get("speed", "slow") == "fast":
            self._loop_fast(dev, W, H, cfg)
            return

        def swipe_up():
            dev.swipe(W // 2, int(0.70 * H), W // 2, int(0.44 * H), 900)

        def swipe_down():
            dev.swipe(W // 2, int(0.37 * H), W // 2, int(0.70 * H), 900)

        def tap_point(x, y):
            dev.tap(x, y)
            self.total_tapped += 1
            self.log("点击 #%d (%d,%d)" % (self.total_tapped, x, y))
            self.status("running", self.total_tapped, self.screen_no)
            return self._sleep(float(cfg.get("tap_delay", 1.0)))

        def llm_flow(shot):
            """大模型识别模式：从下往上点（避免布局下移导致坐标失效），最多 3 轮校验。"""
            tapped = 0
            for rnd in range(3):
                if self.stop_event.is_set():
                    break
                pts = llm_find_thanks(shot, cfg, self.log)
                if pts is None:
                    self.log("大模型识别失败，本轮跳过")
                    break
                if not pts:
                    break
                self.log("大模型识别到 %d 个「谢谢」按钮" % len(pts))
                for (x, y) in sorted(pts, key=lambda p: -p[1]):
                    if self.stop_event.is_set():
                        break
                    if not self._wait_if_paused():
                        return tapped
                    if not tap_point(x, y):
                        return tapped
                    tapped += 1
                shot = self._safe_shot(dev)
                if shot is None:
                    break
            return tapped

        passes = 0
        while not self.stop_event.is_set():
            passes += 1
            self.log("--- 第 %d 轮 ---" % passes)
            taps_this_pass = 0
            unchanged = 0
            while not self.stop_event.is_set():
                if not self._wait_if_paused():
                    break
                try:
                    if not dev.is_awake():
                        self.log("屏幕熄灭，尝试唤醒")
                        dev.wake(W, H)
                except Exception:
                    pass
                self.screen_no += 1
                shot = self._safe_shot(dev)
                if shot is None:
                    break
                pills = find_pills(shot, W, H)
                un = [p for p in pills if not p["thanked"]]
                self.log("第 %d 屏：胶囊=%d 未感谢=%d" % (self.screen_no, len(pills), len(un)))
                self.status(self.state, self.total_tapped, self.screen_no)

                use_llm = (mode == "llm") or (mode == "auto" and len(pills) == 0)
                if use_llm:
                    t = llm_flow(shot)
                    taps_this_pass += t
                else:
                    # 本地 CV 逐个点（每点一次重截图，布局会下移约 32px）
                    last_y = None
                    retry = 0
                    for _ in range(60):
                        if self.stop_event.is_set():
                            break
                        if not self._wait_if_paused():
                            break
                        shot2 = self._safe_shot(dev)
                        if shot2 is None:
                            break
                        pills2 = find_pills(shot2, W, H)
                        un2 = [p for p in pills2 if not p["thanked"] and p["y"] + p["h"] <= H - 4]
                        if not un2:
                            break
                        p = un2[0]
                        if last_y is not None and abs(p["y"] - last_y) <= 10 * k:
                            retry += 1
                            if retry >= 3:
                                self.log("警告：y=%d 的按钮点了 3 次仍未变「已感谢」，跳过" % p["y"])
                                break
                        else:
                            retry = 0
                        last_y = p["y"]
                        if not tap_point(p["x"] + p["w"] // 2, p["y"] + p["h"] // 2):
                            break
                        taps_this_pass += 1

                if self.stop_event.is_set():
                    break
                if not self._wait_if_paused():
                    break
                shot_after = self._safe_shot(dev)
                if shot_after is None:
                    break
                before = shot_after
                swipe_up()
                if not self._sleep(1.5):
                    break
                after = self._safe_shot(dev)
                if after is None:
                    break
                diff = float(np.abs(after - before).mean())
                self.log("翻页 diff=%.2f 本轮已点=%d 累计=%d" % (diff, taps_this_pass, self.total_tapped))
                if diff < 0.3:
                    if not self._sleep(2.5):
                        break
                    after2 = self._safe_shot(dev)
                    if after2 is None:
                        break
                    if float(np.abs(after2 - before).mean()) < 0.3:
                        unchanged += 1
                        self.log("页面无变化 (%d/3)" % unchanged)
                        if unchanged >= 3:
                            self.log("=== 到底了（本轮点了 %d 个） ===" % taps_this_pass)
                            break
                        swipe_up()
                        if not self._sleep(1.8):
                            break
                    else:
                        unchanged = 0
                else:
                    unchanged = 0

            if self.stop_event.is_set():
                break
            if taps_this_pass == 0 and passes > 1:
                wait_s = int(cfg.get("idle_wait", 20))
                self.log("本轮没有新的「谢谢」，等 %d 秒后回顶再查" % wait_s)
                if not self._sleep(wait_s):
                    break
            for _ in range(10):
                if self.stop_event.is_set() or not self._wait_if_paused():
                    break
                swipe_down()
                if not self._sleep(1.0):
                    break
            if not self._sleep(1.5):
                break
            self.log("=== 已回到顶部（第 %d 轮结束，累计点 %d 个） ===" % (passes, self.total_tapped))

        self.log("已停止，累计点击 %d 个" % self.total_tapped)



    def _loop_fast(self, dev, W, H, cfg):
        """快速模式 v3：OpenCV 模板锁定按钮 + 一条 shell 批量连点 + 滑动后等画面真正静止 + 误入自动返回。

        实测教训：
          - 点击「谢谢」是原地变化，不改变行位置；
          - 滑动后列表还会惯性滑动约 2.3~3s，必须等画面静止（连续两张截图一致）再取坐标，否则点偏到行上会打开视频；
          - 批量点击间隔要 ≥0.5s，0.25s 会被微信吞掉（只有第一个生效）。
        """
        gap = float(cfg.get("fast_tap_delay", 0.55))
        mode = cfg.get("mode", "auto")

        def swipe_up():
            dev.swipe(W // 2, int(0.78 * H), W // 2, int(0.42 * H), 800)

        def swipe_down():
            dev.swipe(W // 2, int(0.42 * H), W // 2, int(0.78 * H), 800)

        templates = None
        self.log("快速模式：模板锁定 + 批量连点（间隔 %.2fs）+ 等画面静止" % gap)

        def wait_settle():
            prev = None
            last = None
            for _ in range(12):
                if self.stop_event.is_set():
                    return last
                time.sleep(0.25 if prev is None else 0.15)
                s = self._safe_shot(dev)
                if s is None:
                    return last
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
            return find_pills(shot, W, H)

        def back_to_list():
            for _ in range(2):
                if self.stop_event.is_set():
                    return None
                self.log("  检测不到按钮，按返回键尝试回列表页")
                dev.run("shell", "input", "keyevent", "KEYCODE_BACK")
                if not self._sleep(1.0):
                    return None
                s = wait_settle()
                if s is not None and detect(s):
                    self.log("  已自动返回列表页")
                    return s
            return None

        shot = wait_settle()
        if shot is None:
            return
        pills_prev_had = True
        passes = 0
        while not self.stop_event.is_set():
            passes += 1
            self.log("--- 第 %d 轮 ---" % passes)
            taps_this_pass = 0
            unchanged = 0
            while not self.stop_event.is_set():
                if not self._wait_if_paused():
                    break
                try:
                    if not dev.is_awake():
                        self.log("屏幕熄灭，尝试唤醒")
                        dev.wake(W, H)
                except Exception:
                    pass
                self.screen_no += 1
                pills = detect(shot)
                if not pills and pills_prev_had:
                    recovered = back_to_list()
                    if recovered is None:
                        self.log("警告：回不到列表页，已停止（请手动检查手机）")
                        self.stop_event.set()
                        break
                    shot = recovered
                    pills = detect(shot)
                unthanked = [p for p in pills if not p["thanked"] and p["y"] + p["h"] <= H - 4]
                self.log("第 %d 屏：胶囊=%d 未感谢=%d" % (self.screen_no, len(pills), len(unthanked)))
                self.status(self.state, self.total_tapped, self.screen_no)
                pills_prev_had = bool(pills)

                llm_points = None
                if mode == "llm" or (mode == "auto" and len(pills) == 0):
                    llm_points = llm_find_thanks(shot, cfg, self.log)
                    if llm_points is None:
                        self.log("大模型识别失败，本屏跳过")
                        llm_points = []
                    elif llm_points:
                        self.log("大模型识别到 %d 个「谢谢」按钮" % len(llm_points))

                rounds = 0
                while (unthanked or llm_points) and rounds < 3 and not self.stop_event.is_set():
                    rounds += 1
                    if not self._wait_if_paused():
                        break
                    if llm_points:
                        pts = sorted(llm_points, key=lambda p: -p[1])
                    else:
                        pts = [(p["x"] + p["w"] // 2, p["y"] + p["h"] // 2)
                               for p in sorted(unthanked, key=lambda q: -q["y"])]
                    parts = []
                    for i, (x, y) in enumerate(pts):
                        parts.append("input tap %d %d" % (int(x), int(y)))
                        if i < len(pts) - 1:
                            parts.append("sleep %.2f" % gap)
                    dev.run("shell", "; ".join(parts), timeout=120)
                    for x, y in pts:
                        self.total_tapped += 1
                        taps_this_pass += 1
                        self.log("点击 #%d (%d,%d)" % (self.total_tapped, int(x), int(y)))
                    self.status("running", self.total_tapped, self.screen_no)
                    if not self._sleep(0.35):
                        break
                    shot = self._safe_shot(dev)
                    if shot is None:
                        break
                    pills = detect(shot)
                    if not pills and pills_prev_had:
                        recovered = back_to_list()
                        if recovered is None:
                            self.log("警告：回不到列表页，已停止")
                            self.stop_event.set()
                            break
                        shot = recovered
                        pills = detect(shot)
                    unthanked = [p for p in pills if not p["thanked"] and p["y"] + p["h"] <= H - 4]
                    if llm_points is not None:
                        llm_points = llm_find_thanks(shot, cfg, self.log) if (unthanked or not pills) else []
                        if llm_points is None:
                            llm_points = []
                    if unthanked or llm_points:
                        self.log("校验第 %d 轮：仍有未感谢，补点" % rounds)

                if self.stop_event.is_set():
                    break
                if not self._wait_if_paused():
                    break
                before = shot
                swipe_up()
                after = wait_settle()
                if after is None:
                    break
                diff = float(np.abs(after - before).mean())
                self.log("翻页 diff=%.2f 本轮已点=%d 累计=%d" % (diff, taps_this_pass, self.total_tapped))
                if diff < 0.3:
                    if not self._sleep(1.5):
                        break
                    after2 = wait_settle()
                    if after2 is None:
                        break
                    if float(np.abs(after2 - before).mean()) < 0.3:
                        unchanged += 1
                        self.log("页面无变化 (%d/3)" % unchanged)
                        if unchanged >= 3:
                            self.log("=== 到底了（本轮点了 %d 个） ===" % taps_this_pass)
                            break
                        swipe_up()
                        shot = wait_settle()
                        if shot is None:
                            break
                        continue
                    unchanged = 0
                    shot = after2
                    continue
                unchanged = 0
                shot = after

            if self.stop_event.is_set():
                break
            if taps_this_pass == 0 and passes > 1:
                wait_s = int(cfg.get("idle_wait", 20))
                self.log("本轮没有新的「谢谢」，等 %d 秒后回顶再查" % wait_s)
                if not self._sleep(wait_s):
                    break
            for _ in range(10):
                if self.stop_event.is_set() or not self._wait_if_paused():
                    break
                swipe_down()
                if not self._sleep(0.8):
                    break
            if not self._sleep(1.0):
                break
            self.log("=== 已回到顶部（第 %d 轮结束，累计点 %d 个） ===" % (passes, self.total_tapped))
            shot = wait_settle()
            if shot is None:
                break
        self.log("已停止，累计点击 %d 个" % self.total_tapped)


class App:
    def __init__(self):
        self.cfg = load_config()
        self.q = queue.Queue()
        self.engine = Engine(self.cfg, self._log_from_thread, self._status_from_thread)

        self.root = tk.Tk()
        self.root.title("微信视频号 · 自动点谢谢")
        self.root.geometry("760x680")
        self.root.minsize(700, 600)
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll_queue)
        self._refresh_devices()
        self._log("就绪。配置默认：%s 模型 %s" % (self.cfg["base_url"], self.cfg["model"]))

    # ---------- UI ----------
    def _build_ui(self):
        root = self.root
        pad = dict(padx=8, pady=4)

        # 大模型配置
        f1 = ttk.LabelFrame(root, text="大模型 API 配置（OpenAI 兼容，明文保存到 exe 同目录）")
        f1.pack(fill="x", **pad)
        self.var_url = tk.StringVar(value=self.cfg["base_url"])
        self.var_key = tk.StringVar(value=self.cfg["api_key"])
        self.var_model = tk.StringVar(value=self.cfg["model"])
        self.var_mode = tk.StringVar(value=dict(MODE_LABELS).get(self.cfg.get("mode", "auto"), MODE_LABELS[0][1]))
        self.var_dry = tk.BooleanVar(value=bool(self.cfg.get("dry_run", False)))

        ttk.Label(f1, text="接口地址").grid(row=0, column=0, sticky="w", padx=6, pady=3)
        ttk.Entry(f1, textvariable=self.var_url, width=44).grid(row=0, column=1, sticky="we", pady=3)
        ttk.Label(f1, text="API Key").grid(row=1, column=0, sticky="w", padx=6, pady=3)
        ttk.Entry(f1, textvariable=self.var_key, width=44).grid(row=1, column=1, sticky="we", pady=3)
        ttk.Label(f1, text="模型名").grid(row=2, column=0, sticky="w", padx=6, pady=3)
        ttk.Entry(f1, textvariable=self.var_model, width=44).grid(row=2, column=1, sticky="we", pady=3)
        ttk.Label(f1, text="识别模式").grid(row=3, column=0, sticky="w", padx=6, pady=3)
        self.cmb_mode = ttk.Combobox(f1, textvariable=self.var_mode, state="readonly",
                                     values=[x[1] for x in MODE_LABELS], width=42)
        self.cmb_mode.grid(row=3, column=1, sticky="we", pady=3)
        self.var_speed = tk.StringVar(value=dict(SPEED_LABELS).get(self.cfg.get("speed", "slow"), SPEED_LABELS[0][1]))
        ttk.Label(f1, text="速度模式").grid(row=4, column=0, sticky="w", padx=6, pady=3)
        self.cmb_speed = ttk.Combobox(f1, textvariable=self.var_speed, state="readonly",
                                      values=[x[1] for x in SPEED_LABELS], width=42)
        self.cmb_speed.grid(row=4, column=1, sticky="we", pady=3)
        row4 = ttk.Frame(f1)
        row4.grid(row=5, column=0, columnspan=3, sticky="we", padx=6, pady=4)
        ttk.Checkbutton(row4, text="演练模式（只检测不点击不滑动）", variable=self.var_dry).pack(side="left")
        self.btn_test = ttk.Button(row4, text="测试连接", command=self._test_llm)
        self.btn_test.pack(side="right")
        f1.columnconfigure(1, weight=1)

        # 设备
        f2 = ttk.LabelFrame(root, text="手机设备（USB 调试）")
        f2.pack(fill="x", **pad)
        self.var_dev = tk.StringVar(value="自动检测")
        self.cmb_dev = ttk.Combobox(f2, textvariable=self.var_dev, state="readonly", width=30)
        self.cmb_dev.pack(side="left", padx=6, pady=4)
        ttk.Button(f2, text="刷新设备", command=self._refresh_devices).pack(side="left", padx=4)
        self.var_dev_info = tk.StringVar(value="")
        ttk.Label(f2, textvariable=self.var_dev_info).pack(side="left", padx=8)

        # 控制
        f3 = ttk.LabelFrame(root, text="控制")
        f3.pack(fill="x", **pad)
        self.btn_start = tk.Button(f3, text="▶ 启动点谢谢", width=16, height=2,
                                   bg="#2e7d32", fg="white", activebackground="#1b5e20",
                                   activeforeground="white", command=self._on_start)
        self.btn_start.pack(side="left", padx=6, pady=6)
        self.btn_pause = tk.Button(f3, text="⏸ 暂停", width=12, height=2,
                                   bg="#f9a825", fg="black", command=self._on_pause, state="disabled")
        self.btn_pause.pack(side="left", padx=6, pady=6)
        self.btn_resume = tk.Button(f3, text="▶ 继续", width=12, height=2,
                                    bg="#1565c0", fg="white", activebackground="#0d47a1",
                                    activeforeground="white", command=self._on_resume, state="disabled")
        self.btn_resume.pack(side="left", padx=6, pady=6)
        self.btn_stop = tk.Button(f3, text="■ 停止", width=12, height=2,
                                  bg="#c62828", fg="white", activebackground="#8e0000",
                                  activeforeground="white", command=self._on_stop, state="disabled")
        self.btn_stop.pack(side="left", padx=6, pady=6)

        # 状态
        f4 = ttk.LabelFrame(root, text="状态")
        f4.pack(fill="x", **pad)
        self.var_state = tk.StringVar(value="状态：已停止")
        ttk.Label(f4, textvariable=self.var_state, font=("Microsoft YaHei UI", 11, "bold")).pack(
            anchor="w", padx=8, pady=4)

        # 日志
        f5 = ttk.LabelFrame(root, text="日志")
        f5.pack(fill="both", expand=True, **pad)
        self.txt = scrolledtext.ScrolledText(f5, height=14, state="disabled",
                                             font=("Consolas", 9))
        self.txt.pack(fill="both", expand=True, padx=4, pady=4)

    # ---------- 配置收集 ----------
    def _collect_cfg(self):
        mode = self.var_mode.get()
        for key, label in MODE_LABELS:
            if label == mode:
                mode = key
                break
        cfg = dict(self.cfg)
        cfg["base_url"] = self.var_url.get().strip() or DEFAULT_CONFIG["base_url"]
        cfg["api_key"] = self.var_key.get().strip()
        cfg["model"] = self.var_model.get().strip() or DEFAULT_CONFIG["model"]
        cfg["mode"] = mode
        sp = self.var_speed.get()
        for key, label in SPEED_LABELS:
            if label == sp:
                sp = key
                break
        cfg["speed"] = sp
        cfg["dry_run"] = bool(self.var_dry.get())
        dev_sel = self.var_dev.get()
        cfg["serial"] = "" if dev_sel in ("", "自动检测") else dev_sel
        self.cfg.clear()
        self.cfg.update(cfg)
        save_config(cfg)
        return cfg

    # ---------- 线程回调 ----------
    def _log_from_thread(self, msg):
        self.q.put(("log", time.strftime("%H:%M:%S ") + str(msg)))

    def _status_from_thread(self, state, tapped, screen):
        self.q.put(("status", (state, tapped, screen)))

    def _log(self, msg):
        self.txt.configure(state="normal")
        self.txt.insert("end", time.strftime("%H:%M:%S ") + str(msg) + "\n")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.txt.configure(state="normal")
                    self.txt.insert("end", payload + "\n")
                    self.txt.see("end")
                    self.txt.configure(state="disabled")
                elif kind == "status":
                    state, tapped, screen = payload
                    text = {"running": "运行中", "paused": "已暂停", "stopped": "已停止"}.get(state, state)
                    self.var_state.set("状态：%s    已点击：%d    已扫屏：%d" % (text, tapped, screen))
                    self._sync_buttons(state)
                elif kind == "llm_test":
                    ok, msg = payload
                    self._log(("连接测试成功：" if ok else "连接测试失败：") + msg)
                    self.btn_test.configure(state="normal")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _sync_buttons(self, state):
        running = state in ("running", "paused")
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_pause.configure(state="normal" if state == "running" else "disabled")
        self.btn_resume.configure(state="normal" if state == "paused" else "disabled")
        self.btn_stop.configure(state="normal" if running else "disabled")

    # ---------- 动作 ----------
    def _refresh_devices(self):
        adb_path = find_adb()
        if not adb_path:
            self.cmb_dev["values"] = ["自动检测"]
            self.var_dev.set("自动检测")
            self.var_dev_info.set("未找到 adb")
            return
        devs = list_devices(adb_path)
        vals = ["自动检测"] + devs
        self.cmb_dev["values"] = vals
        if self.var_dev.get() not in vals:
            self.var_dev.set("自动检测")
        self.var_dev_info.set("在线设备：%s" % (", ".join(devs) if devs else "无"))

    def _test_llm(self):
        cfg = self._collect_cfg()
        self.btn_test.configure(state="disabled")
        self._log("测试大模型连接：%s ..." % cfg["base_url"])

        def work():
            try:
                url = cfg["base_url"].rstrip("/") + "/models"
                req = urllib.request.Request(url, headers={"Authorization": "Bearer " + cfg["api_key"]})
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read().decode("utf-8", "ignore"))
                ids = [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]
                ok = (not ids) or (cfg["model"] in ids) or True
                self.q.put(("llm_test", (True, "可用模型 %s，当前选用 %s" % (", ".join(ids) or "(空)", cfg["model"]))))
            except Exception as e:
                self.q.put(("llm_test", (False, repr(e))))

        threading.Thread(target=work, daemon=True).start()

    def _on_start(self):
        cfg = self._collect_cfg()
        self._log("点击「启动」")
        self.engine.cfg = cfg
        self.engine.start()
        self._sync_buttons("running")

    def _on_pause(self):
        self._log("点击「暂停」")
        self.engine.pause()

    def _on_resume(self):
        self._log("点击「继续」")
        self.engine.resume()

    def _on_stop(self):
        self._log("点击「停止」")
        self.engine.stop()
        self._sync_buttons("stopped")

    def _on_close(self):
        try:
            self.engine.stop()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def autotest(mode, seconds, log_path, dry=False):
    """自动化冒烟测试：程序化触发 启动/暂停/继续/停止，结果写文件。"""
    global CONFIG_PATH
    CONFIG_PATH = log_path + ".cfg.json"  # 测试用独立配置，不污染正式 config
    app = App()
    lines = []

    def rec(msg):
        lines.append(time.strftime("%H:%M:%S ") + msg)
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except Exception:
            pass

    rec("autotest start mode=%s" % mode)
    app.var_mode.set(dict(MODE_LABELS)[mode])
    app.var_dry.set(bool(dry))
    steps = [
        (1500, lambda: (rec("click 启动"), app.btn_start.invoke())),
        (1500 + int(seconds * 1000), lambda: (rec("click 暂停"), app.btn_pause.invoke())),
        (1500 + int(seconds * 1000) + 3000, lambda: (rec("click 继续"), app.btn_resume.invoke())),
        (1500 + int(seconds * 1000) + 3000 + int(seconds * 1000), lambda: (rec("click 停止"), app.btn_stop.invoke())),
        (1500 + int(seconds * 1000) + 3000 + int(seconds * 1000) + 2500, lambda: (rec("state=%s" % app.var_state.get()), rec("--- GUI log tail ---"), rec(app.txt.get("1.0", "end").strip()[-1500:]), app.root.destroy())),
    ]
    for ms, fn in steps:
        app.root.after(ms, fn)
    app.run()
    rec("autotest done")


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    args = sys.argv[1:]
    if "--autotest" in args:
        mode = args[args.index("--autotest") + 1] if args.index("--autotest") + 1 < len(args) else "cv"
        seconds = int(args[args.index("--seconds") + 1]) if "--seconds" in args else 8
        log_path = args[args.index("--autotest-log") + 1] if "--autotest-log" in args else os.path.join(app_dir(), "autotest.log")
        autotest(mode, seconds, log_path, dry=("--dry" in args))
        return
    App().run()


if __name__ == "__main__":
    main()
