import ctypes
import datetime
import json
import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from pynput import keyboard

# Make Windows render everything sharp instead of blurry-scaled.
# Must run BEFORE any Tk window is created.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# ---------- Settings ----------
WINDOW = 10           # seconds used to calculate live WPM
IDLE_CUTOFF = 2.0     # seconds without typing before it counts as "idle"
ALPHA = 0.96          # 1.0 = solid, lower = more see-through
SAVE_EVERY = 5        # seconds between saves to the daily stats file
UPDATE_MS = 250       # UI refresh interval in milliseconds
DEFAULT_GOAL_WPM = 75

DEFAULT_SIZE = (200, 115)
MIN_SIZE = (150, 90)
MAX_SIZE = (420, 240)

# Gradient colors (RGB): crisp white core around WPM -> soft sky blue -> deep blue edges
GRAD_CENTER = (255, 255, 255)
GRAD_MID = (147, 197, 253)
GRAD_EDGE = (29, 78, 216)

TEXT_MAIN = "#0b2a6f"     # big WPM number
TEXT_SOFT = "#1e3a8a"     # labels
ICON = "#dbeafe"          # close + resize icons
ICON_HOVER = "#fecaca"

# ---------- Daily stats storage (numbers only, never what you type) ----------
DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "TypingTracker")
DATA_FILE = os.path.join(DATA_DIR, "stats.json")
ERROR_LOG = os.path.join(DATA_DIR, "widget_error.log")


def log_error(message):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def load_raw_data():
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
            return raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_raw_data(raw):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2)
    os.replace(tmp, DATA_FILE)


def get_today_record(raw=None):
    if raw is None:
        raw = load_raw_data()
    key = datetime.date.today().isoformat()
    rec = raw.get(key)
    if not isinstance(rec, dict):
        return {"chars": 0, "active_seconds": 0.0, "peak": 0}
    return {
        "chars": int(rec.get("chars", 0)),
        "active_seconds": float(rec.get("active_seconds", 0.0)),
        "peak": int(rec.get("peak", 0)),
    }


def add_to_today(chars, active_seconds, peak):
    raw = load_raw_data()
    if "_goal_wpm" not in raw:
        raw["_goal_wpm"] = DEFAULT_GOAL_WPM
    key = datetime.date.today().isoformat()
    existing = raw.get(key)
    rec = existing if isinstance(existing, dict) else {"chars": 0, "active_seconds": 0.0, "peak": 0}
    rec["chars"] = int(rec.get("chars", 0)) + int(chars)
    rec["active_seconds"] = round(float(rec.get("active_seconds", 0.0)) + float(active_seconds), 1)
    rec["peak"] = max(int(rec.get("peak", 0)), int(peak))
    raw[key] = rec
    save_raw_data(raw)


# ---------- Gradient helpers ----------
def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient_color(f):
    """f = 0 at the WPM focal point, 1 at the outer edge."""
    f = max(0.0, min(1.0, f))
    if f < 0.45:
        c = lerp(GRAD_CENTER, GRAD_MID, f / 0.45)
    else:
        c = lerp(GRAD_MID, GRAD_EDGE, (f - 0.45) / 0.55)
    return "#%02x%02x%02x" % c


# ---------- Widget ----------
class TypingWidget:
    def __init__(self):
        today_rec = get_today_record()
        self.lock = threading.Lock()
        self.io_lock = threading.Lock()

        # Queued keystrokes captured by listener thread and drained on UI tick
        self.pending_presses = deque()
        self.pending_releases = deque()
        self.held = set()

        self.timestamps = deque()
        self.total_chars = today_rec["chars"]
        self.last_key_time = 0.0
        self.peak = today_rec["peak"]
        self.active_seconds = today_rec["active_seconds"]

        self.unsaved_chars = 0
        self.unsaved_active = 0.0
        self.unsaved_peak = today_rec["peak"]
        self.last_save = time.time()
        self._after_job = None
        self._quitting = False
        self._last_grad_size = None
        self._last_listener_restart = 0.0

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", ALPHA)

        self.S = self.root.winfo_fpixels("1i") / 96.0
        self.min_w, self.min_h = [int(v * self.S) for v in MIN_SIZE]
        self.max_w, self.max_h = [int(v * self.S) for v in MAX_SIZE]
        self.w, self.h = [int(v * self.S) for v in DEFAULT_SIZE]

        sw = self.root.winfo_screenwidth()
        self.root.geometry(f"{self.w}x{self.h}+{sw - self.w - 30}+30")

        self.canvas = tk.Canvas(
            self.root, width=self.w, height=self.h,
            bg=gradient_color(1.0), highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        self.f_big = tkfont.Font(family="Segoe UI", weight="bold", size=-40)
        self.f_label = tkfont.Font(family="Segoe UI", weight="bold", size=-12)
        self.f_stats = tkfont.Font(family="Segoe UI", size=-12)
        self.f_icon = tkfont.Font(family="Segoe UI", size=-14)

        self.t_wpm = self.canvas.create_text(0, 0, text="0", font=self.f_big, fill=TEXT_MAIN)
        self.t_label = self.canvas.create_text(0, 0, text="WPM", font=self.f_label, fill=TEXT_SOFT)
        self.t_stats = self.canvas.create_text(
            0, 0, text="peak 0  \u2022  avg 0", font=self.f_stats, fill=TEXT_SOFT
        )
        self.t_close = self.canvas.create_text(0, 0, text="\u2715", font=self.f_icon, fill=ICON, anchor="ne")
        self.t_grip = self.canvas.create_text(0, 0, text="\u25e2", font=self.f_icon, fill=ICON, anchor="se")

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_motion)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Motion>", self.on_hover)
        self.canvas.bind("<Button-3>", self.show_menu)

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Reset session stats", command=self.reset)
        self.menu.add_command(label="Reset size", command=self.reset_size)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.quit)

        self.mode = None
        self._drag_x = self._drag_y = 0
        self._rs_x = self._rs_y = self._rs_w = self._rs_h = 0
        self._pin_x = self._pin_y = 0
        self._last_tick = time.time()

        self.listener = None
        self._start_listener(force=True)

        self.relayout(force_bg=True)
        self._schedule_update()

    def _start_listener(self, force=False):
        if self._quitting:
            return
        now = time.time()
        if not force and (now - self._last_listener_restart < 3.0):
            return
        self._last_listener_restart = now

        if self.listener is not None:
            try:
                self.listener.stop()
            except Exception:
                pass

        try:
            listener = keyboard.Listener(
                on_press=self.on_key_press,
                on_release=self.on_key_release,
                suppress=False,
            )
            listener.daemon = True
            listener.start()
            self.listener = listener
        except Exception as e:
            self.listener = None
            log_error(f"Failed to start keyboard listener: {e}")

    def _schedule_update(self):
        if not self._quitting:
            try:
                self._after_job = self.root.after(UPDATE_MS, self.update)
            except tk.TclError:
                self._after_job = None

    def on_key_press(self, key):
        try:
            now = time.time()
            is_char = (
                isinstance(key, keyboard.KeyCode)
                and key.char is not None
                and key.char.isprintable()
            )
            counted = bool(is_char or key == keyboard.Key.space)
            with self.lock:
                self.pending_presses.append((key, counted, now))
        except Exception as e:
            log_error(f"on_key_press error: {e}")

    def on_key_release(self, key):
        try:
            with self.lock:
                self.pending_releases.append(key)
        except Exception as e:
            log_error(f"on_key_release error: {e}")

    def _drain_key_events(self):
        with self.lock:
            presses = list(self.pending_presses)
            releases = list(self.pending_releases)
            self.pending_presses.clear()
            self.pending_releases.clear()

            for key in releases:
                self.held.discard(key)

            for key, counted, ts in presses:
                if key in self.held:
                    continue
                self.held.add(key)
                if counted:
                    self.timestamps.append(ts)
                    self.total_chars += 1
                    self.unsaved_chars += 1
                    if ts > self.last_key_time:
                        self.last_key_time = ts

    def draw_gradient(self, force=False):
        size_key = (self.w, self.h)
        if not force and size_key == self._last_grad_size:
            return
        self._last_grad_size = size_key

        c = self.canvas
        c.delete("bg")
        cx, cy = self.w * 0.5, self.h * 0.42
        steps = 40
        for i in range(steps, 0, -1):
            f = i / steps
            curved = f ** 1.25
            rx = curved * self.w * 0.92
            ry = curved * self.h * 0.92
            col = gradient_color(f)
            c.create_oval(cx - rx, cy - ry, cx + rx, cy + ry, fill=col, outline=col, tags="bg")
        c.tag_lower("bg")

    def relayout(self, force_bg=False):
        k = min(self.w / (DEFAULT_SIZE[0] * self.S), self.h / (DEFAULT_SIZE[1] * self.S))
        px = lambda base: -max(8, int(base * k * self.S))
        self.f_big.configure(size=px(46))
        self.f_label.configure(size=px(12))
        self.f_stats.configure(size=px(12))

        self.draw_gradient(force=force_bg)
        c, w, h, S = self.canvas, self.w, self.h, self.S
        c.coords(self.t_wpm, w / 2, h * 0.40)
        c.coords(self.t_label, w / 2, h * 0.67)
        c.coords(self.t_stats, w / 2, h * 0.86)
        c.coords(self.t_close, w - 8 * S, 4 * S)
        c.coords(self.t_grip, w - 3 * S, h - 2 * S)

    def zone(self, x, y):
        g = 30 * self.S
        if x > self.w - g and y > self.h - g:
            return "grip"
        if x > self.w - g and y < g:
            return "close"
        return "move"

    def on_hover(self, e):
        z = self.zone(e.x, e.y)
        self.canvas.config(cursor={"grip": "size_nw_se", "close": "hand2"}.get(z, ""))
        self.canvas.itemconfig(self.t_close, fill=ICON_HOVER if z == "close" else ICON)

    def on_press(self, e):
        self.mode = self.zone(e.x, e.y)
        if self.mode == "move":
            self._drag_x = e.x_root - self.root.winfo_x()
            self._drag_y = e.y_root - self.root.winfo_y()
        elif self.mode == "grip":
            self._rs_x, self._rs_y = e.x_root, e.y_root
            self._rs_w, self._rs_h = self.root.winfo_width(), self.root.winfo_height()
            self._pin_x, self._pin_y = self.root.winfo_x(), self.root.winfo_y()

    def on_motion(self, e):
        if self.mode == "move":
            self.root.geometry(f"+{e.x_root - self._drag_x}+{e.y_root - self._drag_y}")
        elif self.mode == "grip":
            w = self._rs_w + (e.x_root - self._rs_x)
            h = self._rs_h + (e.y_root - self._rs_y)
            self.w = max(self.min_w, min(self.max_w, w))
            self.h = max(self.min_h, min(self.max_h, h))
            self.root.geometry(f"{self.w}x{self.h}+{self._pin_x}+{self._pin_y}")
            self.relayout()

    def on_release(self, e):
        if self.mode == "close" and self.zone(e.x, e.y) == "close":
            self.quit()
        self.mode = None

    def show_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def reset_size(self):
        self.w, self.h = [int(v * self.S) for v in DEFAULT_SIZE]
        self.root.geometry(f"{self.w}x{self.h}")
        self.relayout()

    def reset(self):
        self.flush(async_write=False)
        with self.lock:
            self.pending_presses.clear()
            self.pending_releases.clear()
            self.held.clear()
            self.peak = 0
            self.active_seconds = 0.0
            self.total_chars = 0
            self.unsaved_chars = 0
            self.unsaved_active = 0.0
            self.unsaved_peak = 0
            self.timestamps.clear()
            self.last_save = time.time()

    def calc_wpm(self, now):
        with self.lock:
            while self.timestamps and now - self.timestamps[0] > WINDOW:
                self.timestamps.popleft()
            n = len(self.timestamps)
            first = self.timestamps[0] if n else now
            last = self.last_key_time
        if n < 2 or now - last > IDLE_CUTOFF * 2:
            return 0
        elapsed = min(WINDOW, max(now - first, 3))
        return (n / 5) / (elapsed / 60)

    def _write_batch(self, chars, active, peak):
        with self.io_lock:
            try:
                add_to_today(chars, active, peak)
            except OSError as e:
                log_error(f"flush error: {e}")

    def flush(self, async_write=True):
        with self.lock:
            chars, active, peak = self.unsaved_chars, self.unsaved_active, self.unsaved_peak
            self.unsaved_chars = 0
            self.unsaved_active = 0.0
            self.unsaved_peak = 0
        if chars == 0 and active == 0 and peak == 0:
            return
        if async_write:
            threading.Thread(
                target=self._write_batch,
                args=(chars, active, peak),
                daemon=True,
            ).start()
        else:
            self._write_batch(chars, active, peak)

    def update(self):
        if self._quitting:
            return

        if self.listener is None or not self.listener.is_alive():
            self._start_listener(force=False)

        self._drain_key_events()

        now = time.time()
        dt = max(0.0, min(1.0, now - self._last_tick))
        self._last_tick = now

        wpm = self.calc_wpm(now)

        with self.lock:
            last_key = self.last_key_time
            if last_key > 0 and (now - last_key < IDLE_CUTOFF):
                self.active_seconds += dt
                self.unsaved_active += dt

            if wpm > self.peak:
                self.peak = wpm
            if wpm > self.unsaved_peak:
                self.unsaved_peak = wpm

            total_chars = self.total_chars
            active_secs = self.active_seconds
            peak_val = int(self.peak)

        avg = 0
        if active_secs > 1 and total_chars > 0:
            avg = (total_chars / 5) / (active_secs / 60)

        try:
            self.canvas.itemconfig(self.t_wpm, text=str(int(wpm)))
            self.canvas.itemconfig(self.t_stats, text=f"peak {peak_val}  \u2022  avg {int(avg)}")
        except tk.TclError:
            return

        if now - self.last_save >= SAVE_EVERY:
            self.flush(async_write=True)
            self.last_save = now

        self._schedule_update()

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        if self._after_job is not None:
            try:
                self.root.after_cancel(self._after_job)
            except tk.TclError:
                pass
            self._after_job = None
        self.flush(async_write=False)
        if self.listener is not None:
            try:
                self.listener.stop()
            except Exception:
                pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self):
        self.root.mainloop()


_mutex = None


def run_widget():
    global _mutex
    try:
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "TypingTrackerWidget_Single")
        if ctypes.windll.kernel32.GetLastError() == 183:
            log_error("Skipped launch: another TypingTrackerWidget_Single instance is already running.")
            return
    except Exception as e:
        log_error(f"Mutex setup warning: {e}")

    try:
        TypingWidget().run()
    except Exception as e:
        log_error(f"Fatal widget error: {e}")
        raise


if __name__ == "__main__":
    run_widget()