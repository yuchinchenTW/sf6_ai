"""Windows offline training-room runner for Modern Mai."""

import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import math
import msvcrt
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk

import cv2
import mss
import numpy as np
from PIL import Image, ImageTk

import mai_combat as combat
from mai_policy import bar_strip, choose, costume_patches, health, learn, observe, positions, resize, sequence


ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "mai_setup.json"
POLICY = ROOT / "mai_policy.json"
GAME_DIR = Path(r"D:\SteamLibrary\steamapps\common\Street Fighter 6")
MODERN_KEYS = {
    name: ord(key) for name, key in {
        "up": "W", "left": "A", "down": "S", "right": "D",
        "light": "U", "medium": "J", "heavy": "K", "special": "I",
        "assist": "L", "di": "Y", "parry": "O", "throw": "H",
    }.items()
}
user32, kernel = ct.windll.user32, ct.windll.kernel32
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel.OpenProcess.restype = wt.HANDLE
kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD)]
kernel.CloseHandle.argtypes = [wt.HANDLE]
kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
kernel.CreateFileW.restype = wt.HANDLE
user32.GetClientRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
user32.ClientToScreen.argtypes = [wt.HWND, ct.POINTER(wt.POINT)]
user32.SetProcessDPIAware()


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                     delete=False) as stream:
        name = stream.name
        try:
            json.dump(data, stream, separators=(",", ":"), allow_nan=False)
        except BaseException:
            stream.close()
            os.unlink(name)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def game_window():
    hwnd = user32.GetForegroundWindow()
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if process:
        try:
            name, size = ct.create_unicode_buffer(2048), wt.DWORD(2048)
            if kernel.QueryFullProcessImageNameW(process, 0, name, ct.byref(size)):
                if Path(name.value).name.lower() == "streetfighter6.exe":
                    return hwnd
        finally:
            kernel.CloseHandle(process)
    return None


def capture(camera, hwnd):
    rect, origin = wt.RECT(), wt.POINT()
    if not (user32.GetClientRect(hwnd, ct.byref(rect)) and
            user32.ClientToScreen(hwnd, ct.byref(origin))) or min(rect.right, rect.bottom) < 100:
        raise RuntimeError("無法讀取遊戲視窗，請使用視窗或無邊框模式。")
    pixels = camera.grab((origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom))
    return resize(np.asarray(pixels)[:, :, :3])


class Hotkeys:
    def __init__(self):
        self.previous = set()

    def poll(self):
        held = {vk for vk in (0x77, 0x79) if user32.GetAsyncKeyState(vk) & 0x8000}
        pressed = held - self.previous
        self.previous = held
        if 0x79 in pressed:
            raise KeyboardInterrupt
        return 0x77 in pressed


class KeyData(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class MouseData(ct.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t)]


class Payload(ct.Union):
    _fields_ = [("key", KeyData), ("mouse", MouseData)]


class Input(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("payload", Payload)]


class Keyboard:
    def __init__(self, bindings):
        self.held = set()
        self.codes = {name: user32.MapVirtualKeyW(vk, 4) for name, vk in bindings.items()}
        if not all(self.codes.values()):
            raise ValueError("按鍵無法轉換成鍵盤掃描碼，請重新校正。")
        for name, vk in bindings.items():
            if vk in (0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E):
                self.codes[name] |= 0xE000

    def set(self, names=()):
        wanted = set(names)
        for name in sorted(self.held ^ wanted, key=lambda n: (n in wanted, n)):
            code = self.codes[name]
            flags = 8 | int(code >> 8 == 0xE0) | (0 if name in wanted else 2)
            event = Input(1, Payload(key=KeyData(0, code & 255, flags, 0, 0)))
            if user32.SendInput(1, ct.byref(event), ct.sizeof(event)) != 1:
                raise RuntimeError("遊戲未接受鍵盤輸入，請確認兩個程式使用相同權限。")
            self.held.symmetric_difference_update([name])


CONTROLS = [("left", "左"), ("right", "右"), ("down", "下"), ("throw", "普通投（單鍵）"),
            ("light", "輕攻擊"), ("medium", "中攻擊"), ("assist", "輔助／Assist")]
MARKS = ["舞胸口的服裝圖案或接縫", "舞腰部的腰帶或衣料邊緣", "對手胸口的服裝圖案或接縫", "對手腰部的腰帶或衣料邊緣",
         "左血條彩色區的左端", "左血條彩色區的右端", "右血條彩色區的左端", "右血條彩色區的右端"]


def calibrate(frame, custom_keys=False):
    window = tk.Tk()
    window.title("SF6 現代舞校正")
    message = tk.StringVar()
    tk.Label(window, textvariable=message, font=("Microsoft JhengHei", 12)).pack()
    screen = tk.Canvas(window, width=640, height=360, highlightthickness=0)
    screen.pack()
    photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
    screen.create_image(0, 0, anchor="nw", image=photo)
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
    keys = {} if custom_keys else MODERN_KEYS.copy()
    points = []
    profile = {"keys": keys, "colors": [], "patches": [], "bars": []}

    def prompt(prefix=""):
        if len(keys) < len(CONTROLS):
            text = "按一下遊戲裡綁定的鍵盤按鍵：" + CONTROLS[len(keys)][1]
        else:
            text = "點選" + MARKS[len(points)]
            if len(points) >= 4:
                text += "（同一條血條的兩端請點在同一條水平線）"
        message.set(prefix + text)

    def bind(event):
        if len(keys) >= len(CONTROLS):
            return
        vk = event.keycode
        if vk in (0x77, 0x79) or vk in keys.values() or not user32.MapVirtualKeyW(vk, 4):
            prompt("請換一個有效且未使用的鍵。")
            return
        keys[CONTROLS[len(keys)][0]] = vk
        prompt()

    def click(event):
        if len(keys) < len(CONTROLS):
            return
        p = (event.x, event.y)
        if not (1 <= p[0] < 639 and 1 <= p[1] < 359):
            return
        i = len(points)
        if i < 4 and not 74 <= p[1] < 324:
            prompt("請點角色身體。")
            return
        if i >= 4 and p[1] >= 74:
            prompt("請點畫面上方的體力條。")
            return
        if i in (5, 7) and (p[0] - points[-1][0] < 60 or abs(p[1] - points[-1][1]) > 5):
            prompt("請點同一條血條的另一端。")
            return
        points.append(p)
        screen.create_oval(p[0]-3, p[1]-3, p[0]+3, p[1]+3, outline="white", tags=f"dot{i}")
        if i in (1, 3):
            pair = points[-2:]
            profile["patches"].append(costume_patches(lab, pair))
            profile["colors"].append([np.median(lab[y-1:y+2, x-1:x+2], axis=(0, 1)).astype(int).tolist()
                                      for x, y in pair])
            estimates = positions(frame, profile)
            center = (pair[0][0] + pair[1][0]) / 2
            x = estimates[-1]
            overlap = i == 3 and x is not None and abs(estimates[0] - x) < 5
            if x is None or abs(x - center) > 32 or overlap:
                del points[-2:]
                profile["patches"].pop()
                profile["colors"].pop()
                screen.delete(f"dot{i-1}", f"dot{i}")
                who = "舞" if i == 1 else "對手"
                prompt(f"{who}的位置不明確，請改點有花紋的部位。")
                return
            if i == 3:
                profile["close"] = abs(estimates[0] - x)
        if len(points) < len(MARKS):
            prompt()
            return
        for (x, y), (right, _) in (points[4:6], points[6:8]):
            bar = {"line": [y, x, right]}
            bar["full"] = bar_strip(frame, bar).astype(int).tolist()
            profile["bars"].append(bar)
        save(PROFILE, profile)
        print("校正已儲存。", flush=True)
        window.destroy()

    prompt()
    window.bind("<KeyPress>", bind)
    screen.bind("<Button-1>", click)
    window.focus_force()
    window.mainloop()


class Pause(Exception):
    pass


class FeedUnavailable(Exception):
    pass


class MemoryFeed:
    def __init__(self, game_dir, seat=1):
        self.path = game_dir / "reframework/data/mai_telemetry.json"
        self.seat = seat
        self.last_publication = None
        self.skipped_frames = None

    def snapshot(self):
        for attempt in range(3):
            try:
                # The Lua publisher atomically replaces this file on Windows.
                handle = kernel.CreateFileW(str(self.path), 0x80000000, 7, None, 3, 0x80, None)
                if handle == wt.HANDLE(-1).value:
                    raise ct.WinError()
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
                with os.fdopen(fd, "r", encoding="utf-8-sig") as f:
                    age = time.time() - os.fstat(f.fileno()).st_mtime
                    data = json.load(f)
                break
            except FileNotFoundError:
                raise FeedUnavailable("尚未收到模組資料。請重開 SF6，進入離線訓練或本機對戰。") from None
            except (OSError, ValueError):
                if attempt == 2:
                    raise FeedUnavailable("模組資料暫時無法讀取。") from None
                time.sleep(0.003)
        if not isinstance(data, dict):
            raise FeedUnavailable("模組資料格式錯誤。")
        status = data.get("status")
        if not -0.1 <= age <= (0.35 if status == "ready" else 2):
            raise FeedUnavailable("模組資料已停止更新。請確認離線對戰畫面正在運行。")
        if status != "ready":
            messages = {"outside_training": "請進入 Fighting Ground 離線訓練場或本機對戰。",
                        "paused": "請關閉遊戲暫停選單。",
                        "waiting_players": "正在等待雙方角色載入。",
                        "api_error": "模組無法讀取遊戲欄位：" + str(data.get("detail", ""))}
            raise FeedUnavailable(messages.get(status, "無法辨識模組資料格式。"))
        if data.get("version") not in (4,5,6,7) or self.seat==2 and data["version"]<6:
            raise FeedUnavailable("請在 REFramework 的 ScriptRunner 按 Reset Scripts，載入逐招資料。")
        try:
            for name in ("p1", "p2"):
                f = data[name]
                if f["id"] < 0 or f["move"] < 0:
                    raise FeedUnavailable("等待雙方角色和招式資料，請在離線對戰畫面開始下一局。")
                if not (0 < f["max_life"] and 0 <= f["life"] <= f["max_life"] and
                        0 <= f["hp"] <= 1 and f["lost"] >= 0 and 0 <= f["sa"] <= 3.01 and
                        math.isfinite(f["x"]) and math.isfinite(f["y"])):
                    raise ValueError
        except (KeyError, ValueError, TypeError):
            raise FeedUnavailable("遊戲的角色或資源欄位不完整。") from None
        if data[f"p{self.seat}"]["id"] != combat.MAI_ID:
            raise FeedUnavailable(f"請在 P{self.seat} 選擇現代操作的舞。")
        if self.seat==2:
            # The policy and historical exchanges use p1 for Mai, p2 for the opponent.
            data["p1"], data["p2"] = data["p2"], data["p1"]
            data["x1"], data["x2"] = data["p1"]["x"], data["p2"]["x"]
            data["hp1"], data["hp2"] = data["p1"]["hp"], data["p2"]["hp"]
        data["mai_seat"] = self.seat
        data["read_lag_frames"] = max(0,int(age*60))
        publication=(data["session"],data["round"],data["frame"])
        if publication!=self.last_publication:
            last=self.last_publication
            self.skipped_frames=(publication[2]-last[2]-1 if last and last[:2]==publication[:2]
                                 and last[2]<publication[2] else None)
            self.last_publication=publication
        if data["p2"]["id"]==combat.ZANGIEF_ID:
            data["skipped_feed_frames"]=self.skipped_frames
        return data


def train(camera, profile, hotkeys):
    keyboard = Keyboard(profile["keys"])
    policy = read(POLICY) if POLICY.exists() else {}
    running = False
    def hit_points(frame):
        return [health(frame, bar) for bar in profile["bars"]]

    print("遊戲內按 F8 開始／暫停，F10 結束。", flush=True)
    try:
        while True:
            toggle = hotkeys.poll()
            hwnd = game_window()
            if toggle and hwnd:
                running = not running
                print("訓練中" if running else "已暫停", flush=True)
            if not hwnd and running:
                running = False
                print("遊戲失去焦點，已暫停。", flush=True)
            if not running:
                time.sleep(0.02)
                continue
            data = capture(camera, hwnd)
            state = observe(data, profile)
            if state is None:
                time.sleep(0.04)
                continue
            zone, direction = state
            action = choose(zone, policy)
            before = hit_points(data)
            if max(before) < 0.05:
                time.sleep(0.08)
                continue
            minimum = before.copy()
            valid = True
            next_sample = time.monotonic() + 0.09
            try:
                for controls, frames in sequence(action, direction):
                    if hotkeys.poll() or user32.GetForegroundWindow() != hwnd:
                        raise Pause
                    keyboard.set(controls)
                    end = time.monotonic() + frames / 60
                    while time.monotonic() < end:
                        if hotkeys.poll() or user32.GetForegroundWindow() != hwnd:
                            raise Pause
                        # Capture during recovery. Sampling between fast inputs adds jitter.
                        if frames >= 20 and time.monotonic() >= next_sample:
                            hp = hit_points(capture(camera, hwnd))
                            valid &= all(v <= start + 0.06 for v, start in zip(hp, before))
                            minimum = list(map(min, minimum, hp))
                            next_sample = time.monotonic() + 0.09
                        time.sleep(0.003)
                keyboard.set()
                if user32.GetForegroundWindow() != hwnd:
                    raise Pause
                hp = hit_points(capture(camera, hwnd))
                valid &= all(v <= start + 0.06 for v, start in zip(hp, before))
                minimum = list(map(min, minimum, hp))
                loss = max(start - low for start, low in zip(before, minimum))
                if zone != "far" and valid and max(minimum) > 0.04 and loss < 0.55:
                    reward = learn(policy, zone, action, before, minimum)
                    save(POLICY, policy)
                    print(f"{zone:5} {action:7} 對手掉血 {before[1] - minimum[1]:.1%} 傷害差 {reward:+.1%}", flush=True)
            except Pause:
                running = False
                print("已暫停，回到練習場按 F8 繼續。", flush=True)
            finally:
                keyboard.set()
    finally:
        keyboard.set()


def train_combat(profile, hotkeys, feed):
    keys = Keyboard(MODERN_KEYS | profile["keys"])
    book = combat.Notebook(ROOT / "mai_training.sqlite3")
    prior = read(POLICY) if POLICY.exists() else {}
    running = False
    feed_version = None
    print("逐招訓練：F8 開始／暫停，F10 離開。傷害與對策會寫進 mai_training.sqlite3。", flush=True)
    try:
        while True:
            hwnd = game_window()
            if hotkeys.poll() and hwnd:
                running = not running
                if not running:
                    keys.set()
                    book.pause()
                print("訓練中" if running else "已暫停", flush=True)
            if running and not hwnd:
                running = False
                keys.set()
                book.pause()
                print("遊戲失去焦點，已暫停。", flush=True)
            if not running:
                time.sleep(0.02)
                continue
            try:
                s = feed.snapshot()
                if s.get("version")!=feed_version:
                    feed_version=s["version"]
                    print(f"牆前站位對策已載入，遊戲模組 v{feed_version}。",flush=True)
                book.observe(s)
                if not book.round_id:
                    keys.set()
                    time.sleep(0.015)
                    continue
                if combat.gap(s)<.001 and not combat.throw_response(s):
                    keys.set(combat.recovery_guard(s) if s.get("overlap_forward") else ())
                    time.sleep(.006)
                    continue
                if combat.locked(s) and not combat.throw_response(s) and not combat.impact_response(s):
                    keys.set(combat.recovery_guard(s))
                    time.sleep(0.008)
                    continue
                phase, move = book.context(s)
                action = book.choose(s, phase, move, prior)
                watch_frames = combat.opener_watch_frames(s,action,phase)
                if watch_frames:
                    # Observe in guard before the game can buffer the attack.
                    watch_round, watch_side = book.round_id, combat.forward(s)
                    watch_end = s["frame"]+watch_frames
                    while s["frame"]<watch_end:
                        if hotkeys.poll() or user32.GetForegroundWindow()!=hwnd:
                            raise Pause
                        keys.set(combat.recovery_guard(s))
                        time.sleep(.003)
                        s = feed.snapshot()
                        book.observe(s)
                        moving = (0<s["p2"]["move"]<17 or
                                  s["p2"]["id"]==combat.JP_ID and s["p2"]["move"]==17)
                        if (book.round_id!=watch_round or combat.forward(s)!=watch_side
                                or not moving or s.get("pending_input")
                                or s.get("rush_path") or combat.locked(s)):
                            break
                    if (book.round_id!=watch_round or combat.forward(s)!=watch_side
                            or combat.locked(s) and not combat.throw_response(s)):
                        keys.set(combat.recovery_guard(s) if book.round_id else ())
                        continue
                    phase,move = book.context(s)
                    if action not in combat.options(s,phase):
                        action = book.choose(s,phase,move,prior)
                start, rid, toward = s, book.round_id, combat.forward(s)
                events = []
                started = False
                sa3_input = False
                throw_input = False
                route = None
                def note(sample, final=False):
                    a,b = sample["p1"],sample["p2"]
                    jamie_di=b["id"]==combat.JAMIE_ID and b["move"]==combat.impact_start_motion(b["id"])
                    event = [sample["frame"],a["move"],b["move"],a["drive"],a["sa"],
                             a["life"],b["life"],a["blocks"],b["blocks"],a["combo"],a.get("flames")]
                    if action=="jump_grab":
                        event.extend((a["y"],b.get("move_frame",-1)))
                        if b["id"]==combat.ZANGIEF_ID:
                            event.extend(("up" in keys.held,sample.get("skipped_feed_frames"),sample.get("read_lag_frames")))
                    elif (route is not None or action in combat.FAN_ACTIONS or sample.get("rush_path")
                          or b["move"]>=600 and 0<=b.get("move_frame",-1)<=12
                          or jamie_di and 13<=b.get("move_frame",-1)<=25
                          or b["id"]==combat.BLANKA_ID and b["move"]==873
                          or b["id"]==combat.JP_ID and b["move"]==958 and 13<=b.get("move_frame",-1)<=23):
                        event.append({"gap":round(combat.gap(sample),3),"target_y":round(b["y"],3),
                                      "target_stun":b.get("hitstun",0),"mai_frame":a.get("move_frame"),
                                      "target_frame":b.get("move_frame"),"target_input":b.get("input_bits"),
                                      "mai_blockstun":a.get("blockstun",0),"mai_hitstun":a.get("hitstun",0),
                                      "rush_path":sample.get("rush_path"),"rush_closing":sample.get("rush_closing",0),
                                      "keys":sorted(keys.held)})
                        if jamie_di:
                            event[-1].update(mai_stop=a.get("stop"),target_stop=b.get("stop"),
                                             target_throw_invuln=b.get("throw_invuln"),target_full_invuln=b.get("full_invuln"))
                    if not events or event[1:] != events[-1][1:] or (final and event[0]!=events[-1][0]):
                        events.append(event)
                if action in combat.ASSIST_START or action=="intercept" or action in combat.RUSH_OPENERS:
                    route = combat.AssistRoute(action,s,phase,rush_damage=book.rush_damage,recipe_picker=book.pick_recipe)
                note(s)
                walk_throw = combat.WalkThrow(s) if action == "walk_throw" else None
                fan_cast = combat.FanCast(action) if action in combat.FAN_ACTIONS else None
                steps = iter(()) if route or walk_throw or fan_cast else iter(combat.inputs(action,toward,s))
                immediate = (action=="timed_parry" and (s["p2"]["id"],s["p2"]["move"])==(combat.BLANKA_ID,873)
                             or s["p2"]["id"]==combat.ZANGIEF_ID and (action in ("break_throw","jump_grab")
                                 or s["p2"]["move"] in combat.ZANGIEF_GUARD_RANGE and action in ("guard","timed_parry"))
                             or action=="back_throw" and s["p2"]["id"]==combat.JAMIE_ID and combat.impact_response(s)==action
                             or action in ("guard","stand_guard","counter_di","impact_sa1","impact_sa2","impact_parry","break_throw")
                             and s["p2"]["id"]==combat.JAMIE_ID
                             or action in ("guard","stand_guard","timed_parry","jump_grab","impact_sa1","jump_over_di","counter_di","back_throw")
                             and s["p2"]["id"]==combat.MARISA_ID
                             or action=="jump_grab" and s["p2"]["id"]==combat.MANON_ID)
                contact_sample = s if immediate else None
                while True:
                    if hotkeys.poll() or user32.GetForegroundWindow() != hwnd:
                        raise Pause
                    if contact_sample is None:
                        s = feed.snapshot()
                        book.observe(s)
                    else:
                        s,contact_sample = contact_sample,None
                    if book.round_id != rid:
                        if route and not book.round_id and s["round"] == start["round"] and s["p2"]["life"] == 0 and route.pressed is not None:
                            route.step(s)
                        break
                    if route is None and combat.forward(s) != toward:
                        break
                    if action=="retreat" and combat.mai_strike_guard(s):
                        # The backdash releases back between taps. Stop before
                        # that release if a strike came into range mid-sequence.
                        if (s["p2"]["id"],s["p2"]["move"])==(combat.MARISA_ID,615):
                            book.last_retreat_frame=s["frame"]
                        keys.set(combat.recovery_guard(s))
                        break
                    if not started and combat.forward(s)==toward:
                        check = combat.startup_check(s)
                        check_phase = "input_check" if s.get("predicted_startup") else "startup_check"
                        escape = combat.throw_response(s)
                        if (escape!=action and (escape=="break_throw"
                                or escape=="jump_grab" and s["p2"]["id"] in (combat.ZANGIEF_ID,combat.HONDA_ID,combat.JP_ID,combat.MANON_ID,combat.MARISA_ID))):
                            phase,action,move,start = "throw_defense",escape,s["p2"]["move"],s
                            route = walk_throw = fan_cast = None
                            steps = iter(combat.inputs(action,toward,s))
                            events = []
                            note(s)
                        elif (not escape and action in ("walk","guard","stand_guard","bait_guard","retreat","corner_advance")
                              and (s["p2"]["id"],s["p2"]["move"])==(combat.BLANKA_ID,873)
                              and combat.contact_parry(s)):
                            phase,move = book.context(s)
                            action,start = "timed_parry",s
                            steps = iter(combat.inputs(action,toward,s))
                            events = []
                            note(s)
                        elif not escape and check and phase!="punish" and (phase,action)!=(check_phase,check) and combat.options(s,check_phase)=={check:1}:
                            phase,action,move,start = check_phase,check,s.get("predicted_startup") or s["p2"]["move"],s
                            route = combat.AssistRoute(action,s,phase,rush_damage=book.rush_damage,recipe_picker=book.pick_recipe)
                            walk_throw = None
                            fan_cast = None
                            events = []
                            note(s)
                    finishing = False
                    if walk_throw is not None:
                        controls,frames = walk_throw.step(s),1
                        if controls is None:
                            break
                    elif fan_cast is not None:
                        controls,frames = fan_cast.step(s),1
                        if controls is None:
                            break
                    elif route is None:
                        step = next(steps,None)
                        if step is None:
                            break
                        controls,frames = step
                        if action=="corner_advance" and combat.marisa_retreat_space(s):
                            frames=24
                        elif action in ("walk","corner_advance") and combat.open_ground(s) and combat.gap(s)>combat.POKE_RANGE:
                            frames=24
                        if action=="walk" and combat.pressure_walk_window(s):
                            frames=combat.remaining(s["p2"])-5
                        if not controls and frames >= 12:
                            controls = combat.recovery_guard(s)
                    if route is not None:
                        controls,frames = route.step(s),1
                        if controls is None:
                            if not started:
                                break
                            controls,frames = combat.recovery_guard(s),6
                            finishing = True
                    elif action != "break_throw" and ("throw" in controls or action.startswith("sa") and "heavy" in controls):
                        limit = combat.THROW_REACH if "throw" in controls else (0.9 if action == "sa3" else combat.CLOSE)
                        if action=="sa2" and combat.sa2_finish_window(start):
                            if not combat.sa2_finish_window(s):
                                break
                            limit = 2.5
                        if combat.gap(s) > limit or (s["p2"]["y"] > 0.15 and "throw" in controls):
                            break
                        if (action in combat.THROW_ACTIONS and not throw_input and not combat.throw_open(s)
                                and combat.impact_response(s)!=action):
                            break
                        if action=="tech" and "throw" in controls and not combat.delayed_tech_allowed(s):
                            break
                    if not started and action not in combat.options(s, phase):
                        break
                    if action in ("walk","corner_advance") and toward in controls and toward not in keys.held:
                        book.last_walk_press=(toward,s["frame"])
                    if action=="retreat" and not started and s["p2"]["id"]==combat.MARISA_ID:
                        book.last_retreat_frame=s["frame"]
                    keys.set(controls)
                    if not started and action=="jump_grab" and s["p2"]["id"]==combat.ZANGIEF_ID:
                        note(s)
                    if fan_cast is not None and not started and "special" in controls:
                        book.fan_request = (action,s["frame"])
                    if route is not None:
                        note(s)
                        if not started and controls and action in combat.GROUND_STARTERS:
                            route.prefer_drive = book.prefer_extension(s,action,phase)
                    throw_input |= "throw" in controls
                    sa3_input |= all(key in controls for key in ("down","heavy","special"))
                    started |= bool(controls)
                    end = time.monotonic() + frames / 60
                    interrupt = False
                    while time.monotonic() < end:
                        if hotkeys.poll() or user32.GetForegroundWindow() != hwnd:
                            raise Pause
                        # At SPD range the captured startup can last only four ticks.
                        poll_interval=(.002 if s["p2"]["id"]==combat.ZANGIEF_ID and combat.gap(s)<=combat.SPD_BUFFER
                                       else .006)
                        time.sleep(min(poll_interval, max(0, end - time.monotonic())))
                        s = feed.snapshot()
                        book.observe(s)
                        note(s)
                        defense = action in ("guard","stand_guard","parry","retreat","walk","bait_guard","corner_advance",
                                             "timed_parry","timed_parry_low","impact_parry")
                        if route and book.round_id != rid and s["round"] == start["round"] and s["p2"]["life"] == 0 and route.pressed is not None:
                            route.step(s)
                        if (not finishing and route and route.pressed is not None and route.confirmed is None and book.round_id==rid
                                and route.starter_contact(s)):
                            contact_sample = s
                            break
                        # Buffer a short punish before closing the defensive exchange.
                        # Waiting for a second policy loop can consume the entire gap.
                        escape = combat.throw_response(s) if book.round_id==rid else None
                        if s["p2"]["id"]==combat.MANON_ID and escape=="jump_grab" and route and route.pressed is not None:
                            # Keep confirming a strike already sent to the game.
                            escape=None
                        parry = combat.contact_parry(s) if defense and book.round_id==rid else None
                        reply = (escape or combat.parry_punish(s) or ("anti_air" if combat.anti_air_window(s) else None)
                                 or (parry if (s["p2"]["id"],s["p2"]["move"])==(combat.BLANKA_ID,873) else None)
                                 or combat.punish_action(s,s.get("recent_block",False))
                                 or combat.startup_check(s) or combat.rush_check(s)
                                 or combat.take_turn(s)
                                 or combat.check_approach(s)
                                 or parry
                                 or combat.pressure_throw(s,phase)
                                 ) if defense and book.round_id==rid else (
                                     combat.startup_check(s) if walk_throw is not None and walk_throw.sent is None
                                     and book.round_id==rid else None)
                        if escape=="break_throw" or (escape=="jump_grab" and action!=escape
                                                     and s["p2"]["id"] in (combat.ZANGIEF_ID,combat.HONDA_ID,combat.JP_ID,combat.MANON_ID,combat.MARISA_ID)):
                            reply = escape
                        elif (defense and not escape and s.get("zangief_approach_until",-1)>=s["frame"]
                              and 0<s["p2"]["move"]<17):
                            reply = "guard"
                        if (not escape and action not in ("bait_guard","guard") and book.round_id==rid
                                and ((defense and combat.guard_saihasho(s))
                                     or ((s.get("ingrid_projectile_guard") or s.get("dhalsim_fire_guard")
                                          or s.get("guile_boom_guard") or s.get("akuma_fire_guard")) and
                                         (defense or fan_cast is not None or walk_throw is not None
                                          or action in combat.RUSH_OPENERS and route.pressed is None)))):
                            reply = "bait_guard"
                        stance = combat.mai_strike_guard(s)
                        enemy=s["p2"]
                        followup_guard=(enemy["id"]==combat.DEE_JAY_ID and enemy["move"] in combat.DEE_JAY_FOLLOWUPS
                                        or enemy["id"]==combat.ZANGIEF_ID and enemy["move"] in combat.ZANGIEF_GUARD_RANGE
                                        or enemy["id"]==combat.JAMIE_ID and enemy["move"] in combat.JAMIE_GUARD_MOVES
                                        or enemy["id"]==combat.MARISA_ID and enemy["move"] in combat.MARISA_GUARD_RANGE
                                        and action!="timed_parry"
                                        or enemy["id"]==combat.MARISA_ID and enemy["move"] in (905,958)
                                        or (enemy["id"],enemy["move"])==(combat.MANON_ID,640)
                                        or enemy["id"]==combat.BLANKA_ID and (enemy["move"] in (622,639,640,646)
                                            or enemy["move"] in (602,609,611,625,873) and action not in ("timed_parry","timed_parry_low"))
                                        or enemy["id"]==combat.CAMMY_ID and enemy["move"] in combat.CAMMY_GUARD_NORMALS
                                        or enemy["id"]==combat.LUKE_ID and enemy["move"]==629 and s.get("rush_path"))
                        required_guard = (stance if followup_guard or (enemy["id"],enemy["move"])==(combat.AKUMA_ID,661)
                                          else combat.jp_projectile_guard(s))
                        if (required_guard and book.round_id==rid and not escape
                                and (defense or fan_cast is not None and fan_cast.sent is None
                                     or walk_throw is not None and walk_throw.sent is None
                                     or action in combat.RUSH_OPENERS and route and route.pressed is None)):
                            guard_phase,_ = book.context(s)
                            guard_choices=combat.options(s,guard_phase)
                            if enemy["id"] in (combat.MARISA_ID,combat.JAMIE_ID,combat.ZANGIEF_ID) and guard_choices=={"timed_parry":1}:
                                reply="timed_parry"
                            elif guard_choices=={required_guard:1}:
                                reply = required_guard
                        if (book.round_id==rid and action=="stand_guard" and combat.dhalsim_air_teleport(s)):
                            keys.set(combat.recovery_guard(s))
                        if (stance and defense and not reply and action not in ("timed_parry","timed_parry_low","impact_parry")
                                and not (action in ("guard","bait_guard") and stance=="guard")):
                            reply = stance
                        impact = combat.impact_response(s) if book.round_id==rid else None
                        if (impact in ("counter_di","impact_sa1","impact_sa2","back_throw")
                                or enemy["id"]==combat.JAMIE_ID and impact in ("impact_parry","jump_over_di","sa3")
                                or impact=="jump_over_di" and enemy["id"]==combat.MARISA_ID):
                            reply = impact
                        if reply==action:
                            reply = None
                        if reply and combat.forward(s)==toward:
                            next_phase,next_move = book.context(s)
                            if combat.options(s,next_phase)=={reply:1}:
                                if combat.opener_watch_frames(s,reply,next_phase):
                                    keys.set(combat.recovery_guard(s))
                                    interrupt = True
                                    break
                                follow = None
                                if reply=="walk_throw":
                                    follow_throw = combat.WalkThrow(s)
                                    opener = follow_throw.step(s)
                                elif escape or reply==impact or reply in ("throw","back_throw","guard","stand_guard","bait_guard","anti_air","counter_di","impact_sa1","impact_sa2","jump_over_di","timed_parry","timed_parry_low"):
                                    response_steps = combat.inputs(reply,toward,s)
                                    opener = response_steps[0][0]
                                    steps = iter(response_steps)
                                else:
                                    follow = combat.AssistRoute(reply,s,next_phase,rush_damage=book.rush_damage,recipe_picker=book.pick_recipe)
                                    opener = follow.step(s)
                                if opener:
                                    keys.set(opener)
                                    if follow is not None:
                                        follow.prefer_drive = book.prefer_extension(s,reply,next_phase)
                                    note(s,final=True)
                                    if started:
                                        book.record(rid,start,s,action,phase,move,events,route,sa3_input,throw_input)
                                    action,phase,move,start,route = reply,next_phase,next_move,s,follow
                                    fan_cast = None
                                    walk_throw = follow_throw if reply=="walk_throw" else None
                                    events = []
                                    note(s)
                                    started,sa3_input,throw_input = True,False,"throw" in opener
                                    break
                        if (book.round_id==rid and (stance and action=="retreat"
                                or action in ("walk","corner_advance") and
                                (combat.guile_retreat_watch(s) or s["p2"]["id"]==combat.GUILE_ID
                                 and s["p2"]["move"]==621 and stance))):
                            # Restore back during the current movement step.
                            keys.set(combat.recovery_guard(s))
                            interrupt = True
                            break
                        interrupt = (book.round_id != rid or
                                     (action=="walk" and combat.pressure_walk_window(start)
                                      and not combat.pressure_walk_window(s)) or
                                     (action in ("walk","corner_advance") and combat.open_ground(start)
                                      and (not combat.open_ground(s) or combat.gap(s)<=combat.POKE_RANGE)) or
                                     (action=="stand_guard" and combat.hold_ground(s)) or
                                     (action=="corner_advance" and combat.marisa_retreat_space(start)
                                      and not combat.marisa_retreat_space(s)) or
                                     (action in ("bait_guard","guard") and combat.jump_warning(s)
                                      and not combat.jump_warning(start)) or
                                     (s.get("rush_path")!=start.get("rush_path")
                                      and (defense or action=="walk_throw" or action in combat.RUSH_OPENERS or fan_cast is not None)
                                      and not (route and route.pressed is not None)) or
                                     (defense and s.get("rush_path") and s.get("rush_path")==start.get("rush_path")
                                      and combat.rush_options(s)!=combat.rush_options(start)) or
                                     (combat.aki_super(s) and combat.aki_super(s) != combat.aki_super(start)
                                      and (route is None or route.confirmed is None)
                                      and action not in ("guard","stand_guard")) or
                                     (combat.forward(s) != toward and route is None) or
                                     (combat.impact_response(s) not in (None,action) and action not in
                                      ("counter_di","impact_parry","jump_over_di","sa3","impact_sa1","impact_sa2")) or
                                     (defense and combat.punish_action(s,s.get("recent_block",False))
                                      and phase != "punish") or
                                     (action == "bait_guard" and s["p2"]["move"] != start["p2"]["move"]) or
                                     (action == "impact_parry" and s["p2"]["move"] != combat.impact_start_motion(s["p2"]["id"])) or
                                     (escape and action!=escape) or
                                     (defense and action!="corner_advance" and (combat.reclaim_space(s) or combat.can_walk_under(s))) or
                                     (action=="walk" and phase in ("fan_follow","fan_hit","fan_pressure")
                                      and book.context(s)[0]!=phase) or
                                     (action=="corner_advance" and not combat.reclaim_space(s)) or
                                     (action=="walk_under" and not combat.can_walk_under(s)) or
                                     (defense and s["p2"]["id"]==13 and s["p2"]["move"] in (480,489)
                                      and combat.throw_open(s) and not combat.throw_open(start)) or
                                     ((action=="walk" or action in combat.RUSH_OPENERS) and not (route and route.pressed is not None)
                                      and (combat.ground_threat(s,phase) or combat.jump_threat(s) or combat.jump_warning(s))) or
                                     (defense and combat.jump_threat(s) != combat.jump_threat(start)) or
                                     (defense and combat.sa3_window(s,phase) and not combat.sa3_window(start,phase)) or
                                     (defense and combat.sa2_finish_window(s) and not combat.sa2_finish_window(start)) or
                                     (defense and combat.jab_window(s) and not combat.jab_window(start)) or
                                     (defense and combat.poke_window(s,phase) and
                                      (not combat.poke_window(start,phase) or
                                       s.get("approaching") and not start.get("approaching"))) or
                                     (action == "parry" and not combat.ground_threat(s,phase)) or
                                     (defense and s["p1"]["blocks"] > start["p1"]["blocks"]) or
                                     (defense and combat.defending(start) and not combat.defending(s)) or
                                     (action == "walk" and (combat.gap(s) <= combat.CLOSE or
                                      combat.forward(s) != toward or s["p2"]["move"] != start["p2"]["move"])))
                        if interrupt:
                            if (action in ("corner_advance","walk_under")
                                    or book.round_id==rid and action=="stand_guard" and combat.forward(s)!=toward):
                                keys.set(combat.recovery_guard(s))
                            break
                    if interrupt or finishing:
                        break
                # Keep delayed damage from a throw, knockdown or committed dash
                # with the decision that led to it. Yield immediately for a tech.
                # The animation buffer can open while hitstun still connects the opponent's next hit.
                while (started and book.round_id == rid
                       and (combat.locked(s) or (s["p1"].get("hitstun",0)>0 and s["p2"]["combo"]>0)
                            # Jamie's air juggle can report zero hitstun between
                            # hits while Mai is still in the same hurt sequence.
                            or (s["p2"]["id"]==combat.JAMIE_ID and s["p2"]["combo"]>0
                                and 200<=s["p1"]["move"]<300 and s["p1"]["lost"]>start["p1"]["lost"])
                            # Between the two hits, Mai's airborne hurt motion
                            # briefly reports zero hitstun at height .10.
                            or ((s["p2"]["id"],s["p2"]["move"])==(combat.MANON_ID,1008)
                                and s["p2"]["combo"]>0 and 0<=s["p2"]["move_frame"]<16
                                and s["p1"]["move"] in (230,244,251))
                            or route and (route.awaiting_rush_input(s) or route.awaiting_block_punish(s))
                            or (action=="jump_grab" and s["p2"]["id"]==combat.ZANGIEF_ID
                             and s["p2"]["move"]==start["p2"]["move"] and 32<=s["p1"]["move"]<=38
                             and 0<=s["p2"]["move_frame"]<(25 if s["p2"]["move"]==combat.ZANGIEF_RUNNING_GRAB else 10))
                            or (action=="jump_grab" and s["p2"]["id"]==combat.HONDA_ID
                             and s["p2"]["move"] in combat.OICHO_START and 32<=s["p1"]["move"]<=38
                             and 0<=s["p2"]["move_frame"]<9 and s["frame"]-start["frame"]<=12)
                            or (action=="jump_grab" and s["p2"]["id"]==combat.MANON_ID
                                and s["p2"]["move"] in combat.MANON_GRABS and 32<=s["p1"]["move"]<=38
                                and 0<=s["p2"]["move_frame"]<combat.MANON_GRABS[s["p2"]["move"]][0]+3))
                       and (not combat.throw_response(s) or action=="break_throw" and
                            combat.connected_normal_throw(s["p1"]["move"],s["p2"]["move"],s["p2"]["id"]))
                       and not combat.impact_response(s)):
                    if hotkeys.poll() or user32.GetForegroundWindow() != hwnd:
                        raise Pause
                    keys.set(combat.recovery_guard(s))
                    time.sleep(0.008)
                    s = feed.snapshot()
                    book.observe(s)
                    note(s)
                if (started and (book.round_id==rid or book.round_id is None and min(s["p1"]["life"],s["p2"]["life"])==0)
                        and s["session"] == start["session"] and s["round"] == start["round"]
                        and s["mode"] == start["mode"] and s["p2"]["id"] == start["p2"]["id"]):
                    note(s, final=True)
                    dealt,taken = book.record(rid,start,s,action,phase,move,events,route,sa3_input,throw_input)
                    if action != "walk" or dealt or taken:
                        extra = f" | {route.outcome} {route.peak} 段 {route.hit_damage} HP" if route else ""
                        if route and route.recipe:
                            extra += f" | {route.recipe} 追加 {max(0,route.hit_damage-route.opener_damage)} HP"
                        if route and route.branch == "drive":
                            extra += " | 確認綠衝取消" if route.rush_started else " | 綠衝路線未確認取消"
                        if sa3_input:
                            extra += " | SA3 已發動" if combat.sa3_started(events) else " | SA3 已輸入，未確認發動"
                        if action in combat.THROW_ACTIONS or action=="rush_throw":
                            extra += " | " + combat.throw_result(events,throw_input,s["p2"]["id"])
                        elif action in ("jump_grab","break_throw"):
                            extra += " | " + combat.throw_defense_result(action,events,start["p2"]["id"])
                        print(f"對手 {combat.fighter_label(s['p2']['id'])} 招式 {move} | {phase} {action} | 打出 {dealt} HP，吃傷 {taken} HP{extra}", flush=True)
                keys.set(combat.recovery_guard(s) if book.round_id == rid else ())
            except (Pause, FeedUnavailable) as exc:
                running = False
                keys.set()
                book.pause()
                print(f"已暫停。{exc} 回到遊戲按 F8 繼續。", flush=True)
    finally:
        keys.set()
        book.pause()
        book.db.close()


def combo_drill(profile,hotkeys,feed,seconds):
    """Run confirmed ground starters against the training dummy for a bounded session."""
    keys=Keyboard(MODERN_KEYS | profile["keys"])
    book=combat.Notebook(ROOT / "mai_training.sqlite3")
    deadline=time.monotonic()+seconds
    route=None
    last_frame=None
    attempts=0
    endings={}
    def practice_ending(s,context,candidates):
        groups={}
        for recipe in candidates:
            if recipe.startswith(("drc_","double_drc_","fan_pc_","od_bee_")):
                ender="no_sa" if recipe.endswith("no_sa") else recipe.rsplit("_",1)[-1]
                groups.setdefault(ender,[]).append(recipe)
        if not groups:
            return book.pick_recipe(s,context,candidates,practice=True)
        order=("ca","sa3","no_sa","sa2","sa1")
        ender=min((e for e in order if e in groups),key=lambda e:endings.get(e,0))
        endings[ender]=endings.get(ender,0)+1
        return book.pick_recipe(s,context,groups[ender],practice=True)
    # Keep this timed training session awake without changing the Windows power plan.
    kernel.SetThreadExecutionState(0x80000001)
    try:
        while time.monotonic()<deadline and not hotkeys.poll():
            hwnd=game_window()
            if not hwnd:
                keys.set()
                if book.round_id:
                    book.pause()
                route=None
                time.sleep(.25)
                continue
            try:
                s=feed.snapshot()
            except FeedUnavailable:
                keys.set()
                if book.round_id:
                    book.pause()
                route=None
                time.sleep(.25)
                continue
            if s["mode"]!=2:
                break
            if s["frame"]==last_frame:
                time.sleep(.002)
                continue
            last_frame=s["frame"]
            book.observe(s)
            a,b=s["p1"],s["p2"]
            if route is not None and rid!=book.round_id and b["life"]>0:
                keys.set()
                route=None
            if route is None:
                if (not book.round_id or not (0<a["move"]<20 or a["move"] in (511,512,516))
                        or not 0<b["move"]<20 or a["combo"] or b.get("hitstun",0)):
                    keys.set()
                    continue
                if combat.gap(s)>1.0:
                    keys.set((combat.forward(s),))
                    continue
                action=("heavy","medium","intercept")[(attempts//4)%3]
                route=combat.AssistRoute(action,s,"combo_drill",recipe_picker=practice_ending)
                rid,start,events=book.round_id,s,[]
            detail={"gap":round(combat.gap(s),3),"target_y":b["y"],"target_stun":b.get("hitstun",0),
                    "mai_frame":a["move_frame"],"target_frame":b["move_frame"],"keys":sorted(keys.held)}
            events.append([s["frame"],a["move"],b["move"],a["drive"],a["sa"],a["life"],b["life"],
                           a["blocks"],b["blocks"],a["combo"],a.get("flames"),detail])
            controls=route.step(s)
            if controls is None:
                keys.set()
                if route.pressed is not None:
                    book.record(rid,start,s,action,"combo_drill",start["p2"]["move"],events,route)
                    attempts+=1
                    print(f"#{attempts} {action} {route.recipe or route.branch} {route.peak} hits {route.hit_damage} HP",flush=True)
                route=None
            elif game_window()==hwnd:
                keys.set(controls)
            else:
                keys.set()
                route=None
    finally:
        kernel.SetThreadExecutionState(0x80000000)
        keys.set()
        book.pause()
        if attempts:
            for group,(hp,hits,eid,_,action,_) in combat.combo_bests(book.db,round_id=rid).items():
                print(f"{group} {hp} HP / {hits} hits / {action} / #{eid}",flush=True)
        book.db.close()
        print(f"訓練場實測結束，完整嘗試 {attempts} 次。",flush=True)


def main():
    parser = argparse.ArgumentParser(description="SF6 現代舞離線訓練")
    parser.add_argument("mode", choices=["setup", "train", "stats"], nargs="?", default="train")
    parser.add_argument("--custom-keys", action="store_true", help="校正時自行指定訓練用按鍵")
    parser.add_argument("--screen", action="store_true", help="使用畫面辨識模式")
    parser.add_argument("--game-dir", type=Path, default=GAME_DIR, help="SF6 安裝資料夾")
    parser.add_argument("--seat", type=int, choices=(1,2), default=1, help="離線對戰中舞的玩家席位")
    parser.add_argument("--combo-drill",type=int,metavar="SECONDS",help="在訓練場對木樁限時實測連段")
    parser.add_argument("--fighter", type=int, help="統計篩選對手角色 ID")
    parser.add_argument("--move", type=int, help="統計篩選對手動作 ID")
    args = parser.parse_args()
    mode = args.mode
    if args.combo_drill is not None and (args.combo_drill<=0 or mode!="train" or args.screen or args.custom_keys):
        parser.error("--combo-drill 需要正整數秒數和預設逐招訓練模式")
    if mode == "stats":
        combat.report(ROOT / "mai_training.sqlite3", args.fighter, args.move)
        return
    if args.seat==2 and (mode!="train" or args.screen or args.custom_keys):
        parser.error("P2 訓練請使用預設的逐招模式。")
    hotkeys = Hotkeys()
    if mode == "train" and not args.screen and not args.custom_keys:
        profile = read(PROFILE) if PROFILE.exists() else {"keys": MODERN_KEYS}
        print(f"鍵盤操作 P{args.seat} 現代舞，P{3-args.seat} 為對手。", flush=True)
        feed=MemoryFeed(args.game_dir,args.seat)
        if args.combo_drill is not None:
            combo_drill(profile,hotkeys,feed,args.combo_drill)
        else:
            train_combat(profile, hotkeys, feed)
        return
    with mss.mss() as camera:
        if mode == "setup" or args.custom_keys or not PROFILE.exists():
            print("P1 現代舞、雙方滿血、站在普通投距離內，切回 SF6 按 F8 擷取；F10 離開。", flush=True)
            while True:
                if hotkeys.poll():
                    hwnd = game_window()
                    if hwnd:
                        calibrate(capture(camera, hwnd), args.custom_keys)
                        break
                    print("請先切回 SF6 視窗。", flush=True)
                time.sleep(0.015)
        if mode == "train" and PROFILE.exists():
            train(camera, read(PROFILE), hotkeys)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("訓練已結束。")
