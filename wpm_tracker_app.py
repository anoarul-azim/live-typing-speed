import ctypes
import datetime
import json
import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "TypingTracker")
DATA_FILE = os.path.join(DATA_DIR, "stats.json")
AUTO_REFRESH_MS = 5_000  # 5 seconds
DEFAULT_GOAL_WPM = 75

# Palette (matches widget white -> sky -> royal blue theme)
BG_MAIN = "#eef4ff"
CARD_BG = "#ffffff"
CARD_HOVER = "#f8faff"
TEXT_DARK = "#0b2a6f"
TEXT_MUTED = "#475569"
ACCENT_BLUE = "#1d4ed8"


def lerp_rgb(c1, c2, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


def rgb_to_hex(rgb):
    return "#%02x%02x%02x" % rgb


def load_data():
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
            if not isinstance(raw, dict):
                return {"goal_wpm": DEFAULT_GOAL_WPM, "days": {}}
            goal = int(raw.get("_goal_wpm", DEFAULT_GOAL_WPM))
            days = {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
            return {"goal_wpm": max(10, goal), "days": days}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {"goal_wpm": DEFAULT_GOAL_WPM, "days": {}}


def save_raw(raw):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2)
    os.replace(tmp, DATA_FILE)


def save_goal_wpm(goal_wpm):
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
            if not isinstance(raw, dict):
                raw = {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        raw = {}
    raw["_goal_wpm"] = int(goal_wpm)
    save_raw(raw)


def clear_day_records():
    goal = load_data()["goal_wpm"]
    save_raw({"_goal_wpm": goal})


def format_duration(seconds):
    sec = int(max(0, seconds))
    mins, rem = divmod(sec, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m"
    if mins > 0:
        return f"{mins}m {rem}s"
    return f"{rem}s"


def calc_avg_wpm(chars, active_seconds):
    if active_seconds <= 1 or chars <= 0:
        return 0
    return int((chars / 5) / (active_seconds / 60))


class WPMTrackerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Daily WPM Tracker")
        self.root.geometry("760x520")
        self.root.minsize(740, 480)
        self.root.configure(bg=BG_MAIN)

        self._refresh_job = None
        self._last_banner_size = None
        self._launch_note = ""
        self.goal_wpm = DEFAULT_GOAL_WPM

        self._setup_styles()
        self._build_ui()
        self.refresh_stats()
        self._schedule_auto_refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")

        style.configure("TFrame", background=BG_MAIN)
        style.configure(
            "Sub.TLabel",
            background=BG_MAIN,
            foreground="#2b4c8c",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "GoalText.TLabel",
            background=BG_MAIN,
            foreground=TEXT_DARK,
            font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Launch.TButton",
            background=ACCENT_BLUE,
            foreground="#ffffff",
            font=("Segoe UI", 10, "bold"),
            padding=(14, 8),
            borderwidth=0,
        )
        style.map("Launch.TButton", background=[("active", "#1e40af")])

        style.configure(
            "Secondary.TButton",
            background="#dbeafe",
            foreground=TEXT_DARK,
            font=("Segoe UI", 9, "bold"),
            padding=(10, 5),
            borderwidth=0,
        )
        style.map("Secondary.TButton", background=[("active", "#bfdbfe")])

        style.configure(
            "Goal.Horizontal.TProgressbar",
            troughcolor="#dbeafe",
            background=ACCENT_BLUE,
            bordercolor="#bfdbfe",
            lightcolor="#60a5fa",
            darkcolor=ACCENT_BLUE,
            thickness=12,
        )

        style.configure(
            "Treeview",
            background=CARD_BG,
            foreground="#0f172a",
            rowheight=28,
            fieldbackground=CARD_BG,
            font=("Segoe UI", 10),
            borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", "#bfdbfe")],
            foreground=[("selected", TEXT_DARK)],
        )
        style.configure(
            "Treeview.Heading",
            background="#dbeafe",
            foreground=TEXT_DARK,
            font=("Segoe UI", 10, "bold"),
            relief="flat",
        )

    def _build_ui(self):
        pad = ttk.Frame(self.root, padding=16)
        pad.pack(fill="both", expand=True)

        refresh_sec = max(1, AUTO_REFRESH_MS // 1000)

        # 1. Gradient Header Banner
        self.banner = tk.Canvas(pad, height=88, highlightthickness=0, bd=0, bg=ACCENT_BLUE)
        self.banner.pack(fill="x", pady=(0, 14))
        self.banner.bind("<Configure>", lambda _e: self._draw_banner(force=True))

        self.banner_title = self.banner.create_text(
            18, 22, text="Daily WPM Tracker", anchor="nw",
            fill=TEXT_DARK, font=("Segoe UI", 18, "bold"),
        )
        self.banner_sub = self.banner.create_text(
            18, 56, text=f"Auto-refreshes every {refresh_sec}s", anchor="nw",
            fill="#1e3a8a", font=("Segoe UI", 9),
        )

        self.btn_holder = tk.Frame(self.banner, bg="#ffffff")
        self.banner_btn = ttk.Button(
            self.btn_holder,
            text="⚡ Launch WPM Widget",
            style="Launch.TButton",
            command=self.launch_widget,
        )
        self.banner_btn.pack()
        self.banner_btn_win = self.banner.create_window(0, 44, window=self.btn_holder, anchor="e")

        # 2. Summary Cards with Accent Bars & Hover States
        cards = ttk.Frame(pad)
        cards.pack(fill="x", pady=(0, 12))
        cards.columnconfigure((0, 1, 2, 3), weight=1, uniform="cards")

        self.lbl_today_peak, self.lbl_peak_badge = self._make_card(
            cards, 0, "TODAY PEAK WPM", "0", "#1d4ed8", show_badge=True
        )
        self.lbl_today_avg, _ = self._make_card(
            cards, 1, "TODAY AVG WPM", "0", "#2563eb"
        )
        self.lbl_today_chars, _ = self._make_card(
            cards, 2, "TODAY CHARS", "0", "#3b82f6"
        )
        self.lbl_today_time, _ = self._make_card(
            cards, 3, "ACTIVE TIME", "0s", "#60a5fa"
        )

        # 3. Daily Peak WPM Goal Bar
        goal_box = ttk.Frame(pad)
        goal_box.pack(fill="x", pady=(0, 14))

        goal_top = ttk.Frame(goal_box)
        goal_top.pack(fill="x", pady=(0, 4))

        self.lbl_goal = ttk.Label(
            goal_top,
            text=f"Daily Peak WPM Goal: 0 / {self.goal_wpm} WPM (0%)",
            style="GoalText.TLabel",
        )
        self.lbl_goal.pack(side="left")

        ttk.Button(
            goal_top,
            text="Set Goal",
            style="Secondary.TButton",
            command=self.set_goal,
        ).pack(side="right")

        self.goal_bar = ttk.Progressbar(
            goal_box,
            style="Goal.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
            value=0,
        )
        self.goal_bar.pack(fill="x")

        # 4. History Controls & Zebra-Striped Table
        bar = ttk.Frame(pad)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="Daily History", style="Sub.TLabel").pack(side="left")

        ttk.Button(bar, text="Clear History", style="Secondary.TButton", command=self.clear_stats).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(bar, text="Refresh Now", style="Secondary.TButton", command=self.refresh_stats).pack(
            side="right"
        )

        table_wrap = ttk.Frame(pad)
        table_wrap.pack(fill="both", expand=True)

        cols = ("date", "peak", "avg", "chars", "active")
        self.tree = ttk.Treeview(table_wrap, columns=cols, show="headings", height=7)
        self.tree.heading("date", text="Date")
        self.tree.heading("peak", text="Peak WPM")
        self.tree.heading("avg", text="Avg WPM")
        self.tree.heading("chars", text="Characters")
        self.tree.heading("active", text="Active Time")

        for col, w in [("date", 125), ("peak", 95), ("avg", 95), ("chars", 125), ("active", 125)]:
            self.tree.column(col, width=w, minwidth=75, anchor="center", stretch=True)

        self.tree.tag_configure("even", background="#ffffff")
        self.tree.tag_configure("odd", background="#f3f7ff")

        scrollbar = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def _draw_banner(self, force=False):
        self.root.update_idletasks()
        w = max(1, self.banner.winfo_width())
        right_pad = 16
        left_pad = 18
        gap_between_text_and_btn = 24

        btn_w = max(self.btn_holder.winfo_reqwidth(), self.banner_btn.winfo_reqwidth())
        avail_text_w = max(80, w - left_pad - right_pad - btn_w - gap_between_text_and_btn)

        self.banner.itemconfig(self.banner_title, width=avail_text_w)
        self.banner.itemconfig(self.banner_sub, width=avail_text_w)

        title_bbox = self.banner.bbox(self.banner_title)
        title_bottom = title_bbox[3] if title_bbox else 54
        sub_y = max(54, title_bottom + 4)
        self.banner.coords(self.banner_sub, left_pad, sub_y)

        sub_bbox = self.banner.bbox(self.banner_sub)
        sub_bottom = sub_bbox[3] if sub_bbox else (sub_y + 18)
        h = max(88, sub_bottom + 16)

        size_key = (w, h)
        if not force and size_key == self._last_banner_size:
            return
        self._last_banner_size = size_key

        self.banner.config(height=h)
        self.banner.delete("grad")
        steps = 40
        for i in range(steps):
            t = i / steps
            if t < 0.45:
                rgb = lerp_rgb((255, 255, 255), (147, 197, 253), t / 0.45)
            else:
                rgb = lerp_rgb((147, 197, 253), (29, 78, 216), (t - 0.45) / 0.55)
            x0 = int(w * (i / steps))
            x1 = int(w * ((i + 1) / steps)) + 1
            self.banner.create_rectangle(x0, 0, x1, h, fill=rgb_to_hex(rgb), outline="", tags="grad")

        self.banner.tag_lower("grad")
        self.banner.coords(self.banner_btn_win, w - right_pad, h / 2)

    def _make_card(self, parent, col, title, initial, accent_hex, show_badge=False):
        outer = tk.Frame(parent, bg=CARD_BG, highlightthickness=1, highlightbackground="#dbeafe")
        outer.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0))

        tk.Frame(outer, bg=accent_hex, height=4).pack(fill="x")

        body = tk.Frame(outer, bg=CARD_BG, padx=12, pady=10)
        body.pack(fill="both", expand=True)

        top_row = tk.Frame(body, bg=CARD_BG)
        top_row.pack(fill="x")

        title_lbl = tk.Label(
            top_row, text=title, bg=CARD_BG, fg=TEXT_MUTED,
            font=("Segoe UI", 8, "bold"), wraplength=100, justify="left",
        )
        title_lbl.pack(side="left", fill="x", expand=True)

        badge_lbl = None
        if show_badge:
            badge_lbl = tk.Label(
                top_row, text="", bg="#dbeafe", fg=ACCENT_BLUE,
                font=("Segoe UI", 8, "bold"), padx=5, pady=1,
            )
            badge_lbl.pack(side="right", padx=(4, 0))

        val_lbl = tk.Label(
            body, text=initial, bg=CARD_BG, fg=TEXT_DARK,
            font=("Segoe UI", 18, "bold"), wraplength=120, justify="left",
        )
        val_lbl.pack(anchor="w", pady=(4, 0))

        def on_body_resize(e):
            inner_w = max(50, e.width - 24)
            badge_w = (badge_lbl.winfo_reqwidth() + 8) if (badge_lbl and badge_lbl.cget("text")) else 0
            title_lbl.configure(wraplength=max(40, inner_w - badge_w))
            val_lbl.configure(wraplength=inner_w)

        body.bind("<Configure>", on_body_resize)

        widgets = [outer, body, top_row, title_lbl, val_lbl] + ([badge_lbl] if badge_lbl else [])

        def on_enter(_e):
            for w in widgets:
                try:
                    w.configure(bg=CARD_HOVER)
                except tk.TclError:
                    pass
            if badge_lbl and badge_lbl.cget("text"):
                badge_lbl.configure(bg="#bfdbfe")
            outer.configure(highlightbackground="#93c5fd")

        def on_leave(_e):
            for w in widgets:
                try:
                    w.configure(bg=CARD_BG)
                except tk.TclError:
                    pass
            if badge_lbl and badge_lbl.cget("text"):
                badge_lbl.configure(bg="#dbeafe")
            outer.configure(highlightbackground="#dbeafe")

        for w in widgets:
            w.bind("<Enter>", on_enter)
            w.bind("<Leave>", on_leave)

        return val_lbl, badge_lbl

    def set_goal(self):
        new_goal = simpledialog.askinteger(
            "Daily Peak WPM Goal",
            "Enter your target peak WPM:",
            initialvalue=self.goal_wpm,
            minvalue=10,
            maxvalue=300,
            parent=self.root,
        )
        if new_goal is not None:
            self.goal_wpm = int(new_goal)
            save_goal_wpm(self.goal_wpm)
            self.refresh_stats()

    def _schedule_auto_refresh(self):
        self._refresh_job = self.root.after(AUTO_REFRESH_MS, self._auto_refresh_tick)

    def _auto_refresh_tick(self):
        self.refresh_stats()
        self._schedule_auto_refresh()

    def refresh_stats(self):
        bundle = load_data()
        self.goal_wpm = bundle["goal_wpm"]
        days = bundle["days"]

        today_key = datetime.date.today().isoformat()
        today_rec = days.get(today_key, {"chars": 0, "active_seconds": 0.0, "peak": 0})

        peak = int(today_rec.get("peak", 0))
        chars = int(today_rec.get("chars", 0))
        active = float(today_rec.get("active_seconds", 0.0))
        avg = calc_avg_wpm(chars, active)

        all_time_peak = max([peak] + [int(r.get("peak", 0)) for r in days.values()])

        self.lbl_today_peak.config(text=str(peak))
        self.lbl_today_avg.config(text=str(avg))
        self.lbl_today_chars.config(text=f"{chars:,}")
        self.lbl_today_time.config(text=format_duration(active))

        if self.lbl_peak_badge is not None:
            if peak > 0 and peak >= all_time_peak:
                self.lbl_peak_badge.config(text="BEST")
            else:
                self.lbl_peak_badge.config(text="")

        pct = min(100.0, (peak / self.goal_wpm) * 100) if self.goal_wpm > 0 else 0.0
        self.goal_bar["value"] = pct
        self.lbl_goal.config(
            text=f"Daily Peak WPM Goal: {peak} / {self.goal_wpm} WPM ({int(pct)}%)"
        )

        for row in self.tree.get_children():
            self.tree.delete(row)

        for idx, day in enumerate(sorted(days.keys(), reverse=True)):
            rec = days[day]
            d_chars = int(rec.get("chars", 0))
            d_active = float(rec.get("active_seconds", 0.0))
            d_peak = int(rec.get("peak", 0))
            d_avg = calc_avg_wpm(d_chars, d_active)
            tag = "even" if idx % 2 == 0 else "odd"
            self.tree.insert(
                "",
                "end",
                values=(day, d_peak, d_avg, f"{d_chars:,}", format_duration(d_active)),
                tags=(tag,),
            )

        refresh_sec = max(1, AUTO_REFRESH_MS // 1000)
        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        note_part = f"  •  {self._launch_note}" if self._launch_note else ""
        self.banner.itemconfig(
            self.banner_sub,
            text=f"Auto-refreshes every {refresh_sec}s  •  Synced at {now_str}{note_part}",
        )
        self._draw_banner(force=False)

    def clear_stats(self):
        if not messagebox.askyesno("Clear History", "Delete all saved daily WPM history?"):
            return
        clear_day_records()
        self.refresh_stats()

    def _spawn_detached(self, args, cwd):
        kwargs = {"cwd": cwd, "close_fds": True}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(args, **kwargs)

    def launch_widget(self):
        script_dir = os.path.dirname(os.path.abspath(__file__))
        argv_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        cwd_dir = os.path.abspath(os.getcwd())

        candidate_dirs = []
        for folder in (argv_dir, script_dir, os.path.dirname(argv_dir), os.path.dirname(script_dir), cwd_dir):
            if folder and os.path.isdir(folder) and folder not in candidate_dirs:
                candidate_dirs.append(folder)

        exe_names = ["WPMWidget.exe", "widget.exe"]
        script_names = ["main.py", "wpm_widget.py", "widget.py"]

        try:
            for folder in candidate_dirs:
                for exe_name in exe_names:
                    exe_path = os.path.join(folder, exe_name)
                    if os.path.exists(exe_path):
                        self._spawn_detached([exe_path], folder)
                        self._launch_note = f"Launched {exe_name}"
                        self.refresh_stats()
                        return

            for folder in candidate_dirs:
                for script_name in script_names:
                    script_path = os.path.join(folder, script_name)
                    if os.path.exists(script_path):
                        python_exe = sys.executable.replace("python.exe", "pythonw.exe")
                        runner = python_exe if os.path.exists(python_exe) else sys.executable
                        self._spawn_detached([runner, script_path], folder)
                        self._launch_note = f"Launched {script_name}"
                        self.refresh_stats()
                        return

            messagebox.showerror(
                "Widget Not Found",
                "Could not find WPMWidget.exe, widget.exe, main.py, wpm_widget.py, or widget.py.",
            )
        except OSError as e:
            messagebox.showerror("Launch Error", f"Failed to launch widget:\n{e}")

    def on_close(self):
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except tk.TclError:
                pass
            self._refresh_job = None
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    WPMTrackerApp(root)
    root.mainloop()