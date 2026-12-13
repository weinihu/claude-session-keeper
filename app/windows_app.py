#!/usr/bin/env python3
"""Claude 换号助手 / Session Keeper for Claude — Windows front end.

Same pages as the macOS app (Overview, Usage, Chats, Settings), built with tkinter so it ships
as a single .exe. All the work is done by the shared core, claude_sessions.py.
"""
import importlib
import datetime as dt
import json
import locale
import os
from pathlib import Path
import subprocess
import sys
import queue
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
APPDATA = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
SETTINGS_DIR = APPDATA / "SessionKeeper"
PATHS_FILE = SETTINGS_DIR / "paths.json"
INSTALL_FILE = SETTINGS_DIR / "install.json"
VERSION = "1.4.0"
GITHUB_URL = "https://github.com/weinihu/claude-session-keeper"
AD_URL = "https://tutu8.shop"

# ------------------------------------------------------------------ look & feel
# Same scale as the macOS app: spacing 4/8/12/16/20/24/32; type 20 page / 12 section / 10 body / 8-9 caption.
SP_S, SP_M, SP_L, SP_XL, SP_XXL, SP_PAGE = 8, 12, 16, 20, 24, 32
BG = "#F7F5F2"
SIDEBAR = "#EFEAE5"
CARD = "#FFFFFF"
BORDER = "#E8E2DC"
TEXT = "#211D1A"
MUTED = "#7B726B"
FAINT = "#ADA49C"
BRAND = "#E5764A"
BRAND_SOFT = "#FBE7DD"
TRACK = "#EEEAE6"
AVATAR_COLORS = ["#E5764A", "#5C8CD9", "#6BAE73", "#9E73CC", "#D99E40", "#4DA6B3"]


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def is_zh():
    lang = (os.environ.get("CSV_LANG") or locale.getlocale()[0] or "").lower()
    return lang.startswith(("zh", "chinese"))


def tr(zh, en):
    return zh if is_zh() else en


def font(size=10, weight="normal"):
    family = "Microsoft YaHei UI" if is_zh() else "Segoe UI"
    if os.name != "nt":
        family = "PingFang SC" if is_zh() else "Helvetica Neue"
    return (family, size, weight)


def usage_color(v):
    v = v or 0
    return "#E0483E" if v >= 90 else ("#EE9334" if v >= 60 else "#4CB561")


def short_time(ms):
    if not ms:
        return "—"
    t = time.localtime(ms / 1000)
    if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d"):
        return time.strftime("%H:%M", t)
    return time.strftime(tr("%m月%d日 %H:%M", "%b %d, %H:%M"), t)


# ------------------------------------------------------------------ bootstrap (from the preview by Codex)
def bootstrap():
    settings = load_json(PATHS_FILE, {}) or {}
    if settings.get("app_dir"):
        os.environ.setdefault("CSV_APP_DIR", settings["app_dir"])
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    vault = Path(os.environ.get("CSV_VAULT") or claude_home / "session-vault")
    os.environ.setdefault("CSV_VAULT", str(vault))
    os.environ.setdefault("CSV_TOOL_CONFIG", str(vault / "config.json"))
    os.environ.setdefault("CSV_LANG", "zh" if is_zh() else "en")

    if getattr(sys, "frozen", False):
        core_exe = Path(sys.executable).with_name("SessionKeeperCore.exe")
        os.environ.setdefault("CSV_CORE_EXE", str(core_exe))
        gui_command = [sys.executable]
    else:
        core_exe = ROOT_DIR / "claude_sessions.py"
        gui_command = [sys.executable, str(Path(__file__).resolve())]

    vault.mkdir(parents=True, exist_ok=True)
    config_path = vault / "config.json"
    if not config_path.exists():
        bundled = Path(getattr(sys, "_MEIPASS", ROOT_DIR)) / "config.default.json"
        if bundled.exists():
            config_path.write_bytes(bundled.read_bytes())

    if os.name == "nt":
        SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
        INSTALL_FILE.write_text(json.dumps({
            "gui_command": gui_command,
            "gui_executable": gui_command[0],
            "core_executable": str(core_exe),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return vault, core_exe


VAULT_DIR = None
CORE_EXE = None


def command_for_core(args):
    if getattr(sys, "frozen", False):
        return [str(CORE_EXE)] + list(args)
    return [sys.executable, str(CORE_EXE)] + list(args)


def run_core(args, timeout=180, input=None):
    """Run the core and return (returncode, output)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run(command_for_core(args), input=input, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    out = (r.stdout or "").strip()
    if (r.stderr or "").strip():
        out = (out + "\n" + r.stderr.strip()).strip()
    return r.returncode, out


def core_json(args):
    code, out = run_core(args, timeout=60)
    if code != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


# ------------------------------------------------------------------ Claude process (Windows)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def claude_running():
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq claude.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "claude.exe" in out.lower()


def claude_exe_path():
    """Where the running Claude lives, so we can reopen the same one afterwards."""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-Process claude -ErrorAction SilentlyContinue | Select-Object -First 1).Path"],
                             capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout.strip()
        if out and os.path.isfile(out):
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    for cand in (os.path.join(local, "AnthropicClaude", "claude.exe"), os.path.join(local, "Programs", "Claude", "Claude.exe")):
        if os.path.isfile(cand):
            return cand
    return None


def stop_claude(force=False, wait=12):
    """Ask Claude to close (force=True ends it). Returns True once it's gone."""
    args = ["taskkill", "/IM", "claude.exe", "/T"] + (["/F"] if force else [])
    try:
        subprocess.run(args, capture_output=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass
    end = time.time() + wait
    while time.time() < end:
        if not claude_running():
            time.sleep(1.5)                     # let it finish writing its files
            return True
        time.sleep(0.5)
    return not claude_running()


# ------------------------------------------------------------------ small widgets
def card(parent, **kw):
    f = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, **kw)
    return f


def label(parent, text, size=10, weight="normal", color=TEXT, bg=CARD, **kw):
    return tk.Label(parent, text=text, font=font(size, weight), fg=color, bg=bg, anchor="w", justify="left", **kw)


def avatar(parent, text, size=32, bg=CARD):
    c = tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
    letter = "?" if not text else text[:1].upper()
    color = AVATAR_COLORS[sum(ord(ch) for ch in (text or "?")) % len(AVATAR_COLORS)] if text != "?" else "#9E73CC"
    c.create_oval(1, 1, size - 1, size - 1, fill=color, outline=color)
    c.create_text(size / 2, size / 2, text=letter, fill="white", font=font(int(size * 0.36), "bold"))
    return c


def ring(parent, value, size=56, width=6, estimated=False, bg=CARD):
    c = tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
    pad = width / 2 + 1
    c.create_oval(pad, pad, size - pad, size - pad, outline=TRACK, width=width)
    v = max(0, min(100, value or 0))
    if value is not None and v > 0:
        c.create_arc(pad, pad, size - pad, size - pad, start=90, extent=-3.6 * v if v < 100 else -359.9,
                     style="arc", outline=usage_color(v), width=width)
    c.create_text(size / 2, size / 2, text="—" if value is None else f"{value}%",
                  fill=MUTED if estimated else TEXT, font=font(int(size * 0.2), "bold"))
    return c


def bar(parent, value, width=90, estimated=False, bg=CARD):
    h = 6
    c = tk.Canvas(parent, width=width, height=h, bg=bg, highlightthickness=0)

    def pill(x1, color):
        c.create_rectangle(h / 2, 0, max(h / 2, x1 - h / 2), h, fill=color, outline=color)
        c.create_oval(0, 0, h, h, fill=color, outline=color)
        c.create_oval(x1 - h, 0, x1, h, fill=color, outline=color)

    pill(width, TRACK)
    if value is not None:
        v = max(0, min(100, value))
        color = usage_color(v) if not estimated else "#C9C2BB"
        pill(max(h, width * v / 100), color)
    return c


def button(parent, text, command, primary=False, bg=CARD, state="normal"):
    b = tk.Button(parent, text=text, command=command, font=font(10, "bold" if primary else "normal"),
                  fg="white" if primary else TEXT, bg=BRAND if primary else "#F1EDE9",
                  activebackground="#D4653B" if primary else "#E6E0DA",
                  activeforeground="white" if primary else TEXT,
                  relief="flat", bd=0, padx=14, pady=6, cursor="hand2", state=state,
                  disabledforeground=FAINT, highlightthickness=0)
    return b


def tag(parent, text, bg=CARD):
    return tk.Label(parent, text=text, font=font(8, "bold"), fg=BRAND, bg=BRAND_SOFT, padx=6, pady=1)


class Scrollable(tk.Frame):
    """A vertically scrolling page."""

    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        self.sb = tk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sb.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._center)
        self.canvas.bind_all("<MouseWheel>", lambda e: self.canvas.yview_scroll(int(-e.delta / 120), "units"))

    def _center(self, e):
        w = min(e.width, 880)
        self.canvas.itemconfigure(self.win, width=w)
        self.canvas.coords(self.win, max(0, (e.width - w) // 2), 0)


# ------------------------------------------------------------------ main window
PAGES = [("overview", "概览", "Overview", "▦"), ("usage", "额度", "Usage", "◔"),
         ("chats", "对话", "Chats", "☰"), ("guide", "使用指南", "Guide", "?"), ("settings", "设置", "Settings", "⚙")]


class App:
    def __init__(self, root):
        self.root = root
        self.status, self.usage, self.rules = {}, {}, {}
        self.page = os.environ.get("CSV_PAGE") or "overview"
        self.busy = False
        self.refreshed_at = None
        self.ticks = 0
        self.log_lines = []
        self.inbox = queue.Queue()          # results from worker threads, applied on the Tk thread
        root.title(tr("Claude 换号助手", "Session Keeper for Claude"))
        root.geometry("1000x700")
        root.minsize(900, 600)
        root.configure(bg=BG)
        icon = Path(getattr(sys, "_MEIPASS", ROOT_DIR / "app")) / "icon.png"
        if not icon.exists():
            icon = ROOT_DIR / "docs" / "icon.png"
        self.icon_img = None
        if icon.exists():
            try:
                self.icon_img = tk.PhotoImage(file=str(icon)).subsample(8, 8)
                root.iconphoto(True, tk.PhotoImage(file=str(icon)))
            except tk.TclError:
                self.icon_img = None

        self.sidebar = tk.Frame(root, bg=SIDEBAR, width=230)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self.content = tk.Frame(root, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)
        self.build_sidebar()
        self.root.after(50, self.pump)
        self.refresh()
        self.root.after(4000, self.poll)
        root.bind_all("<Control-v>", lambda e: self.paste_usage() if self.page in ("overview", "usage") else None)
        root.bind_all("<Control-V>", lambda e: self.paste_usage() if self.page in ("overview", "usage") else None)
        if os.name == "nt" and not os.environ.get("CSV_VAULT"):
            # an older background task only looked once a minute; swap in the one that watches every few seconds
            threading.Thread(target=lambda: run_core(["upgrade-agent"], timeout=60), daemon=True).start()

    def pump(self):
        """Run callbacks queued by worker threads (Tk may only be touched from its own thread)."""
        try:
            while True:
                self.inbox.get_nowait()()
        except queue.Empty:
            pass
        self.root.after(50, self.pump)

    def later(self, fn):
        self.inbox.put(fn)

    # ---------------------------------------------------------------- data
    def refresh(self, rerender=True):
        def work():
            st = core_json(["status", "--json"]) or {}
            us = core_json(["usage", "--json"]) or {}
            vault = Path(os.environ.get("CSV_VAULT", ""))
            cfg = load_json(vault / "config.json", {}) or {}
            self.later(lambda: self._apply(st, us, cfg.get("keep_rules") or {}, rerender))
        threading.Thread(target=work, daemon=True).start()

    def _apply(self, st, us, rules, rerender):
        self.status, self.usage, self.rules = st, us, rules
        self.refreshed_at = time.strftime("%H:%M:%S")
        self.build_sidebar()
        if rerender:
            self.render()
        self.check_pending_switch()

    def poll(self):
        self.check_pending_switch()
        self.ticks += 1
        if self.ticks % 8 == 0 and not self.busy:      # every ~30 s
            self.refresh()
        self.root.after(4000, self.poll)

    def run_action(self, args, after=None):
        if self.busy:
            return
        self.busy = True
        self.build_sidebar()

        def work():
            code, out = run_core(args)
            def done():
                self.busy = False
                if out:
                    self.log_lines.append(out)
                if code != 0:
                    messagebox.showerror(tr("操作没有完成", "Didn't finish"), out or str(code))
                if after:
                    after()
                self.refresh()
            self.later(done)
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- sidebar
    def build_sidebar(self):
        for w in self.sidebar.winfo_children():
            w.destroy()
        head = tk.Frame(self.sidebar, bg=SIDEBAR)
        head.pack(fill="x", padx=14, pady=(18, 14))
        if self.icon_img:
            tk.Label(head, image=self.icon_img, bg=SIDEBAR).pack(side="left", padx=(0, 10))
        t = tk.Frame(head, bg=SIDEBAR)
        t.pack(side="left")
        label(t, tr("Claude 换号助手", "Session Keeper"), 10, "bold", bg=SIDEBAR).pack(anchor="w")
        label(t, tr("对话不丢 · 额度清楚", "for Claude"), 8, color=MUTED, bg=SIDEBAR).pack(anchor="w")

        for key, zh, en, glyph in PAGES:
            sel = key == self.page
            row = tk.Frame(self.sidebar, bg=BRAND_SOFT if sel else SIDEBAR, cursor="hand2")
            row.pack(fill="x", padx=10, pady=1)
            for w in (tk.Label(row, text=glyph, font=font(11), fg=BRAND if sel else MUTED,
                               bg=row["bg"], width=2),
                      tk.Label(row, text=tr(zh, en), font=font(10, "bold" if sel else "normal"),
                               fg=BRAND if sel else TEXT, bg=row["bg"], anchor="w")):
                w.pack(side="left", padx=(8, 4), pady=7)
                w.bind("<Button-1>", lambda e, k=key: self.go(k))
            row.bind("<Button-1>", lambda e, k=key: self.go(k))

        foot = tk.Frame(self.sidebar, bg="#E7E1DB")
        foot.pack(side="bottom", fill="x", padx=12, pady=12)
        cur = next((a for a in self.accounts() if a.get("current")), None)
        if cur:
            box = tk.Frame(foot, bg=foot["bg"])
            box.pack(fill="x", padx=10, pady=(10, 0))
            label(box, tr("当前账号", "Signed in"), 8, "bold", color=MUTED, bg=foot["bg"]).pack(anchor="w")
            name = self.title_of(cur)
            label(box, name if len(name) <= 26 else name[:12] + "…" + name[-12:], 9, bg=foot["bg"]).pack(anchor="w")
            bars = tk.Frame(box, bg=foot["bg"])
            bars.pack(anchor="w", pady=(3, 0))
            label(bars, tr("本周", "Week"), 8, color=MUTED, bg=foot["bg"]).pack(side="left", padx=(0, 4))
            bar(bars, cur.get("weekly"), 110, cur.get("weeklyEstimated"), bg=foot["bg"]).pack(side="left")
            tk.Frame(foot, bg=BORDER, height=1).pack(fill="x", padx=10, pady=(8, 0))
        st = tk.Frame(foot, bg=foot["bg"])
        st.pack(fill="x")
        on = bool(self.status.get("autoBackup"))
        dot = tk.Canvas(st, width=8, height=8, bg=foot["bg"], highlightthickness=0)
        dot.create_oval(0, 0, 8, 8, fill="#4CB561" if on else FAINT, outline="")
        dot.pack(side="left", padx=(10, 6), pady=10)
        txt = tr("自动备份 · 换号提醒开启", "Backup & reminders on") if on else tr("后台任务已关闭", "Background job off")
        if self.busy:
            txt = tr("处理中…", "Working…")
        label(st, txt, 9, bg=foot["bg"]).pack(side="left", pady=10)

    def go(self, key):
        self.page = key
        self.build_sidebar()
        self.render()

    # ---------------------------------------------------------------- pages
    def render(self):
        for w in self.content.winfo_children():
            w.destroy()
        page = Scrollable(self.content)
        page.pack(fill="both", expand=True)
        body = tk.Frame(page.inner, bg=BG)
        body.pack(fill="both", expand=True, padx=SP_PAGE, pady=SP_PAGE)
        if not self.status.get("dataPathReady", True):
            self.data_missing_banner(body)
        getattr(self, "page_" + self.page)(body)

    def header(self, parent, title, subtitle, action=None, extra=None):
        h = tk.Frame(parent, bg=BG)
        h.pack(fill="x", pady=(0, SP_XXL))
        t = tk.Frame(h, bg=BG)
        t.pack(side="left")
        label(t, title, 20, "bold", bg=BG).pack(anchor="w")
        label(t, subtitle, 10, color=MUTED, bg=BG).pack(anchor="w", pady=(4, 0))
        if action:
            button(h, action[0], action[1], bg=BG).pack(side="right")
            if extra:
                button(h, extra[0], extra[1], primary=True, bg=BG).pack(side="right", padx=(0, 8))
            if self.refreshed_at:
                label(h, tr("已刷新 ", "Refreshed ") + self.refreshed_at, 9, color=MUTED, bg=BG).pack(side="right", padx=10)

    def data_missing_banner(self, parent):
        b = tk.Frame(parent, bg="#FDF0E1")
        b.pack(fill="x", pady=(0, 14))
        label(b, tr("没找到 Claude 的数据文件夹。请在「设置」里选择包含 claude-code-sessions 和 config.json 的文件夹。",
                    "Claude's data folder wasn't found. Choose the folder containing claude-code-sessions and config.json in Settings."),
              10, bg="#FDF0E1", wraplength=620).pack(side="left", padx=12, pady=10)
        button(b, tr("去选择", "Choose"), lambda: self.go("settings"), bg="#FDF0E1").pack(side="right", padx=10)

    def accounts(self):
        return self.usage.get("accounts") or []

    @staticmethod
    def title_of(a):
        """Email first; the note only stands in while the email is unknown."""
        return a.get("email") or a.get("name") or "?"

    @staticmethod
    def sub_of(a):
        if not a.get("email"):
            return tr("邮箱待识别，登录一次即可", "Email unknown — sign in once")
        if a.get("named"):
            return tr("备注：", "Note: ") + a.get("name") + tr("（点 ✎ 修改或删除）", " (click ✎ to edit or delete)")
        return tr("点 ✎ 添加备注", "Click ✎ to add a note")

    def page_overview(self, p):
        self.header(p, tr("概览", "Overview"),
                    tr("换号不丢对话，每个号的额度一眼看清", "Switch accounts without losing chats — see every account's usage"),
                    (tr("⟳ 刷新", "⟳ Refresh"), self.refresh))
        cur = next((a for a in self.accounts() if a.get("current")), None)

        # signed-in account
        c = card(p)
        c.pack(fill="x")
        top = tk.Frame(c, bg=CARD)
        top.pack(fill="x", padx=20, pady=(18, 10))
        avatar(top, "?" if not cur or (not cur.get("email") and not cur.get("named")) else self.title_of(cur), 52).pack(side="left")
        info = tk.Frame(top, bg=CARD)
        info.pack(side="left", padx=14)
        label(info, tr("当前登录", "Signed in"), 9, "bold", color=BRAND).pack(anchor="w")
        label(info, self.title_of(cur) if cur else (str(self.status.get("currentAccount") or "—")[:8]), 15, "bold").pack(anchor="w")
        if cur:
            note = label(info, ("🏷 " + cur["name"]) if cur.get("named") else tr("＋ 备注", "＋ Note"), 9,
                         color=BRAND if cur.get("named") else MUTED, cursor="hand2")
            note.pack(anchor="w", pady=(2, 0))
            note.bind("<Button-1>", lambda e, acc=cur: self.rename(acc))
        else:
            label(info, tr("登录后会自动记录邮箱", "Email is recorded after you sign in"), 10, color=MUTED).pack(anchor="w")
        if cur:
            for lab, v, est in ((tr("本周已用", "This week"), cur.get("weekly"), cur.get("weeklyEstimated")),):
                g = tk.Frame(top, bg=CARD)
                g.pack(side="right", padx=6)
                ring(g, v, 58, 6, est).pack()
                label(g, lab, 8, color=MUTED).pack()
            resets = tk.Frame(c, bg=CARD)
            resets.pack(fill="x", padx=20, pady=(0, 14))
            for lab, r, idle in ((tr("每周", "Weekly"), cur.get("weeklyReset"),
                                  tr("重置时间未知 · 去「额度」页填一下", "reset unknown · set it on the Usage page")),):
                line = tk.Frame(resets, bg=CARD)
                line.pack(anchor="w")
                label(line, "↻ " + lab, 9, "bold", color=TEXT).pack(side="left")
                txt = (f"{r['when']} · {r['week']} · {r['in']}" + ("" if r.get("exact") else tr("（估计）", " (est.)"))) if r else idle
                label(line, "  " + txt, 9, color=MUTED).pack(side="left")
        foot = tk.Frame(c, bg="#FAF8F6")
        foot.pack(fill="x")
        tk.Frame(foot, bg=BORDER, height=1).pack(fill="x")
        fr = tk.Frame(foot, bg="#FAF8F6")
        fr.pack(fill="x", padx=20, pady=12)
        n = next((x.get("sessions", 0) for x in self.status.get("accounts", []) if x.get("current")), 0)
        size = self.status.get("vaultBytes", 0)
        human = f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{size / 1e3:.0f} KB"
        for val, lab in ((n, tr("侧边栏对话", "in sidebar")), (self.status.get("vaultSessions", 0), tr("已备份", "backed up")),
                         (human, tr("占用", "on disk"))):
            label(fr, str(val), 11, "bold", bg="#FAF8F6").pack(side="left")
            label(fr, " " + lab, 9, color=MUTED, bg="#FAF8F6").pack(side="left", padx=(0, 18))
        button(fr, tr("⬇ 恢复所有对话", "⬇ Restore all chats"), self.restore, primary=True, bg="#FAF8F6").pack(side="right")

        tk.Frame(p, bg=BG, height=SP_L).pack(fill="x")
        self.paste_card(p)

        # every account
        h = tk.Frame(p, bg=BG)
        h.pack(fill="x", pady=(SP_L, SP_M))
        label(h, tr("所有账号", "All accounts"), 12, "bold", bg=BG).pack(side="left")
        lk = label(h, tr("额度详情 →", "Usage details →"), 10, color=BRAND, bg=BG, cursor="hand2")
        lk.pack(side="right")
        lk.bind("<Button-1>", lambda e: self.go("usage"))
        lst = card(p)
        lst.pack(fill="x")
        if not self.accounts():
            label(lst, tr("还没有额度记录。在 Claude 里打开一次 Code 标签页后再看。", "No usage yet. Open the Code tab in Claude once."),
                  10, color=MUTED).pack(anchor="w", padx=16, pady=14)
        else:
            hd = tk.Frame(lst, bg=CARD)
            hd.pack(fill="x", padx=16, pady=(10, 4))
            self._account_grid(hd)
            label(hd, tr("账号", "Account"), 8, "bold", color=MUTED).grid(row=0, column=1, sticky="w")
            label(hd, tr("本周已用", "This week"), 8, "bold", color=MUTED).grid(row=0, column=3, sticky="w")
            tk.Frame(lst, bg=BORDER, height=1).pack(fill="x")
        for i, a in enumerate(self.accounts()):
            if i:
                tk.Frame(lst, bg=BORDER, height=1).pack(fill="x", padx=(58, 0))
            rowbg = "#FEF6F2" if a.get("current") else CARD
            r = tk.Frame(lst, bg=rowbg)
            r.pack(fill="x")
            g = tk.Frame(r, bg=rowbg)
            g.pack(fill="x", padx=16, pady=9)
            self._account_grid(g)
            avatar(g, "?" if not a.get("email") and not a.get("named") else self.title_of(a), 30, bg=rowbg).grid(row=0, column=0, rowspan=2, sticky="w")
            line = tk.Frame(g, bg=rowbg)
            line.grid(row=0, column=1, sticky="w")
            label(line, self.title_of(a), 10, "bold", bg=rowbg).pack(side="left")
            if a.get("current"):
                tag(line, tr("当前", "Current")).pack(side="left", padx=6)
            sub = []
            if a.get("named") and a.get("email"):
                sub.append(a["name"])
            r_w = a.get("weeklyReset")
            sub.append(self.sub_of(a) if not a.get("email") else
                       (tr(f"每周 {r_w['when']} 重置", f"weekly resets {r_w['when']}") if r_w else tr("每周重置时间未知", "weekly reset unknown")))
            label(g, " · ".join(sub), 9, color=MUTED, bg=rowbg).grid(row=1, column=1, sticky="w")
            for col, (v, est) in ((3, (a.get("weekly"), a.get("weeklyEstimated"))),):
                f = tk.Frame(g, bg=rowbg)
                f.grid(row=0, column=col, rowspan=2, sticky="w")
                bar(f, v, 60, est, bg=rowbg).pack(side="left")
                label(f, "—" if v is None else f"{v}%", 9, bg=rowbg, color=MUTED if (v is None or est) else TEXT).pack(side="left", padx=(6, 0))
            sw = tk.Frame(g, bg=rowbg)
            sw.grid(row=0, column=4, rowspan=2, sticky="e")
            if a.get("current"):
                label(sw, "✓", 12, "bold", color=BRAND, bg=rowbg).pack()
            else:
                button(sw, tr("切换", "Switch"), lambda acc=a: self.switch_to(acc), bg=rowbg).pack()

        self.ad_card(p)
        if self.log_lines:
            lg = card(p)
            lg.pack(fill="x", pady=(SP_L, 0))
            label(lg, tr("活动记录", "Activity"), 11, "bold").pack(anchor="w", padx=16, pady=(12, 4))
            label(lg, "\n".join(self.log_lines[-8:]), 9, color=MUTED, wraplength=640).pack(anchor="w", padx=16, pady=(0, 12))

    @staticmethod
    def _account_grid(g):
        """Same column widths for the header and every row, so the bars line up."""
        g.columnconfigure(0, minsize=42)
        g.columnconfigure(1, weight=1)
        g.columnconfigure(2, minsize=0)
        g.columnconfigure(3, minsize=120)
        g.columnconfigure(4, minsize=70)

    def usage_card(self, parent, a):
        cur = a.get("current")
        c = tk.Frame(parent, bg=CARD, highlightbackground=BRAND if cur else BORDER, highlightthickness=2 if cur else 1)
        top = tk.Frame(c, bg=CARD)
        top.pack(fill="x", padx=14, pady=(12, 8))
        avatar(top, "?" if not a.get("email") and not a.get("named") else self.title_of(a), 34).pack(side="left", anchor="n")
        t = tk.Frame(top, bg=CARD)
        t.pack(side="left", padx=10, fill="x", expand=True)
        tl = tk.Frame(t, bg=CARD)
        tl.pack(anchor="w")
        label(tl, self.title_of(a), 10, "bold").pack(side="left")
        if a.get("email") and a.get("emailSource") in (None, "guess"):
            tk.Label(tl, text=tr("推测", "guess"), font=font(7, "bold"), fg="#C9772E", bg="#FBEBD9", padx=4).pack(side="left", padx=6)
        chips = tk.Frame(t, bg=CARD)
        chips.pack(anchor="w", pady=(2, 0))
        if cur:
            tag(chips, tr("当前登录", "Signed in")).pack(side="left", padx=(0, 6))
        note = tk.Label(chips, text=("🏷 " + a["name"]) if a.get("named") else tr("＋ 资料", "＋ Details"), font=font(8),
                        fg=BRAND if a.get("named") else MUTED, bg=BRAND_SOFT if a.get("named") else "#F1EDE9",
                        padx=6, pady=1, cursor="hand2")
        note.pack(side="left")
        note.bind("<Button-1>", lambda e, acc=a: self.rename(acc))
        specs = [
            (tr("每周额度", "Weekly limit"), a.get("weekly"), a.get("weeklyEstimated"), a.get("weeklyReset"),
             tr("下次重置", "Resets"),
             tr("重置时间未知 · 碰到一次每周限额后就能算准", "Unknown until the weekly limit is hit once")
             if a.get("weekly") is not None else tr("暂无数据", "no data")),
        ]
        for title, v, est, r, word, idle in specs:
            b = tk.Frame(c, bg="#F8F6F4")
            b.pack(fill="x", padx=14, pady=(0, 8))
            head = tk.Frame(b, bg="#F8F6F4")
            head.pack(fill="x", padx=10, pady=(8, 4))
            label(head, title, 9, "bold", bg="#F8F6F4").pack(side="left")
            label(head, "—" if v is None else f"{v}%", 14, "bold", bg="#F8F6F4",
                  color=MUTED if (v is None or est) else usage_color(v)).pack(side="right")
            bar(b, v, 300, est, bg="#F8F6F4").pack(anchor="w", padx=10)
            if r:
                line = tk.Frame(b, bg="#F8F6F4")
                line.pack(anchor="w", padx=10, pady=(5, 0))
                label(line, f"{word} {r['when']}", 9, "bold", bg="#F8F6F4").pack(side="left")
                ok = r.get("exact")
                tk.Label(line, text=tr("精确", "exact") if ok else tr("估计", "est."), font=font(7, "bold"),
                         fg="#3E9B52" if ok else MUTED, bg="#E3F3E6" if ok else "#ECE8E4", padx=4).pack(side="left", padx=6)
                label(b, f"{r['week']} · {r['in']}", 8, color=MUTED, bg="#F8F6F4").pack(anchor="w", padx=10, pady=(1, 8))
            else:
                label(b, idle, 8, color=MUTED, bg="#F8F6F4", wraplength=300).pack(anchor="w", padx=10, pady=(5, 8))
        mine = a.get("weeklyResetMine")
        link = tk.Label(c, text=("📅 " + (tr("重置时间来自 Claude 用量页 · 修改", "Reset time from Claude's usage page · Edit") if mine else
                                         tr("重置时间不准？手动设置", "Reset time wrong? Set it"))),
                        font=font(8), fg=BRAND, bg=CARD, cursor="hand2")
        link.pack(anchor="w", padx=14, pady=(0, 6))
        link.bind("<Button-1>", lambda e, acc=a: self.set_weekly(acc))
        bl = self.billing_line(a)
        soon = ((a.get("billing") or {}).get("nextChargeDays") if (a.get("billing") or {}).get("nextChargeDays") is not None else 99) <= 3
        bill = tk.Label(c, text="💳 " + (bl or tr("添加订阅信息：渠道、扣费日、扣费卡", "Add billing: channel, charge date, card")),
                        font=font(8, "bold" if soon else "normal"), fg="#C9772E" if soon else (TEXT if bl else MUTED),
                        bg=CARD, cursor="hand2", wraplength=320, justify="left")
        bill.pack(anchor="w", padx=14, pady=(0, 6))
        bill.bind("<Button-1>", lambda e, acc=a: self.rename(acc))
        foot = tk.Frame(c, bg=CARD)
        foot.pack(fill="x", padx=14, pady=(0, 10))
        label(foot, (tr("Claude 记录于 ", "Recorded ") + short_time(a.get("updatedAt"))) if a.get("updatedAt")
              else tr("暂无用量记录", "No usage yet"), 8, color=FAINT).pack(side="left")
        if not cur:
            button(foot, tr("⇄ 切换到这个号", "⇄ Switch to this"), lambda acc=a: self.switch_to(acc)).pack(side="right")
            rm = tk.Label(foot, text=tr("移除", "Remove"), font=font(8), fg=MUTED, bg=CARD, cursor="hand2", padx=8)
            rm.pack(side="right")
            rm.bind("<Button-1>", lambda e, acc=a: self.remove_account(acc))
        return c

    def page_usage(self, p):
        self.header(p, tr("额度", "Usage"),
                    tr("每个账号本周用了多少、什么时候重置", "How much of each account's week is used, and when it resets"),
                    (tr("⟳ 刷新", "⟳ Refresh"), self.refresh))
        self.paste_card(p)
        if not self.accounts():
            c = card(p)
            c.pack(fill="x")
            label(c, tr("还没有额度记录。在 Claude 里打开一次 Code 标签页后点刷新。",
                        "No usage recorded yet. Open the Code tab in Claude once, then Refresh."),
                  10, color=MUTED).pack(anchor="w", padx=16, pady=14)
        grid = tk.Frame(p, bg=BG)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1, uniform="u")
        grid.columnconfigure(1, weight=1, uniform="u")
        for i, a in enumerate(self.accounts()):
            self.usage_card(grid, a).grid(row=i // 2, column=i % 2, sticky="nsew",
                                          padx=(0, SP_S) if i % 2 == 0 else (SP_S, 0), pady=(0, SP_L))
        label(p, "ⓘ " + tr("数据来自 Claude 在本机的记录，不联网、不读取 token：用量来自 Claude App，邮箱和精确的重置时间来自 Claude Code 的对话记录。标「精确」的是 Claude 自己给出的时间，标「估计」的是推算的。",
                          "Everything comes from Claude's own records on this computer — no network, no tokens. \"Exact\" times were reported by Claude; \"est.\" ones are inferred."),
              9, color=MUTED, bg=BG, wraplength=640).pack(anchor="w", pady=(4, 0))

    def page_chats(self, p):
        self.header(p, tr("对话", "Chats"), tr("备份、恢复和整理 Claude Code 的对话列表", "Back up, restore and tidy your Claude Code chats"))
        lst = card(p)
        lst.pack(fill="x")
        rules_on = bool(self.rules.get("enabled"))
        rows = [
            ("⬇", tr("恢复到当前账号", "Restore to this account"), tr("把所有账号的对话加进当前账号的侧边栏。", "Add chats from every account to this account's sidebar."),
             tr("恢复", "Restore"), self.restore, True, True),
            ("⛁", tr("立即备份", "Back up now"), tr("后台每分钟会自动备份，这里可以手动再来一次。", "Runs every minute in the background; run it now by hand."),
             tr("备份", "Back up"), lambda: self.run_action(["backup"]), False, True),
            ("✦", tr("清理旧对话", "Clean up old chats"),
             tr("按下面的保留规则，从所有账号里移除旧对话。", "Remove old chats from every account using the rule below.") if rules_on
             else tr("先打开下面的保留规则。", "Turn on the keep rule below first."),
             tr("清理…", "Clean up…"), self.prune, False, rules_on),
            ("↶", tr("撤销上次操作", "Undo last action"), tr("撤销上一次「恢复」或「清理」。", "Undo the last restore or cleanup."),
             tr("撤销", "Undo"), self.undo, False, bool(self.status.get("canUndo"))),
        ]
        for i, (glyph, title, detail, btn, cmd, primary, enabled) in enumerate(rows):
            if i:
                tk.Frame(lst, bg=BORDER, height=1).pack(fill="x", padx=(56, 0))
            r = tk.Frame(lst, bg=CARD)
            r.pack(fill="x", padx=14, pady=11)
            tk.Label(r, text=glyph, font=font(12), fg=BRAND, bg=BRAND_SOFT, width=3, height=1).pack(side="left")
            t = tk.Frame(r, bg=CARD)
            t.pack(side="left", padx=12)
            label(t, title, 10, "bold").pack(anchor="w")
            label(t, detail, 9, color=MUTED).pack(anchor="w")
            button(r, btn, cmd, primary=primary, state="normal" if enabled and not self.busy else "disabled").pack(side="right")

        label(p, tr("保留规则", "Keep rule"), 12, "bold", bg=BG).pack(anchor="w", pady=(SP_XXL, SP_M))
        k = card(p)
        k.pack(fill="x")
        self.keep_on = tk.BooleanVar(value=rules_on)
        self.keep_days = tk.IntVar(value=int(self.rules.get("max_age_days") or 3))
        self.keep_per = tk.IntVar(value=int(self.rules.get("max_per_project") or 2))
        top = tk.Frame(k, bg=CARD)
        top.pack(fill="x", padx=16, pady=12)
        t = tk.Frame(top, bg=CARD)
        t.pack(side="left")
        label(t, tr("只保留最近的对话", "Keep only recent chats"), 10, "bold").pack(anchor="w")
        label(t, tr("恢复时只带这些对话过去，「清理旧对话」也按这个规则。", "Restore brings only these; Clean up uses the same rule."),
              9, color=MUTED).pack(anchor="w")
        tk.Checkbutton(top, variable=self.keep_on, command=self.save_rules, bg=CARD, activebackground=CARD,
                       text=tr("开启", "On"), font=font(10)).pack(side="right")
        if rules_on:
            tk.Frame(k, bg=BORDER, height=1).pack(fill="x", padx=16)
            sp = tk.Frame(k, bg=CARD)
            sp.pack(fill="x", padx=16, pady=12)
            label(sp, tr("最近", "Last"), 10).pack(side="left")
            tk.Spinbox(sp, from_=1, to=90, width=4, textvariable=self.keep_days, command=self.save_rules,
                       font=font(10)).pack(side="left", padx=6)
            label(sp, tr("天，每个项目最多", "days, up to"), 10).pack(side="left")
            tk.Spinbox(sp, from_=1, to=20, width=4, textvariable=self.keep_per, command=self.save_rules,
                       font=font(10)).pack(side="left", padx=6)
            label(sp, tr("个对话", "chats per project"), 10).pack(side="left")

    def page_guide(self, p):
        self.header(p, tr("使用指南", "Guide"), tr("三分钟看懂怎么用", "Everything in three minutes"))
        sections = [
            (tr("平时：什么都不用做", "Day to day: nothing to do"), [
                tr("后台每分钟自动备份一次对话列表和额度记录，只在有变化时才写入。", "A background job backs up chat lists and usage every minute."),
                tr("页面每 30 秒自动刷新；想马上看最新的，点右上角「刷新」。", "Pages refresh every 30 s; press Refresh for the latest.")]),
            (tr("换号：三步", "Switching accounts: three steps"), [
                tr("在「额度」或「概览」里，对要换的号点「切换」，邮箱会自动复制。", "Click Switch on the account you want — its email is copied."),
                tr("在 Claude 左下角点头像 → 退出登录，再用这个邮箱登录，打开一次 Code 标签页。", "In Claude: avatar → Log out, sign in with that email, open the Code tab once."),
                tr("几秒内会弹出系统通知，告诉你换到了哪个号、额度用了多少，然后倒数 10 秒自动恢复对话（Claude 会重启，可以取消）。有对话正在回复时会等它结束。",
                   "Within seconds a notification tells you which account you're on and its usage, then chats are restored after a 10-second countdown (Claude restarts; cancelable). A running chat is never cut off."),
                tr("额度用到 90% 时也会提醒一次，可以在「设置 → 提醒」里调整或关闭。", "You're also told once when a limit reaches 90% — change it in Settings → Reminders.")]),
            (tr("额度怎么看", "Reading the usage"), [
                tr("百分比来自 Claude 自己的记录，「Claude 记录于」就是数据的时间；没登录的号显示上次登录时的情况。",
                   "Percentages come from Claude's own record — \"recorded\" shows how fresh it is."),
                tr("「精确」的重置时间是 Claude 自己报出来的；每周额度每周固定时间重置。「估计」的是推算的。",
                   "\"Exact\" reset times were reported by Claude; weekly resets repeat every week. \"Est.\" ones are inferred.")]),
            (tr("规则和安全", "Rules and safety"), [
                tr("只读写本机文件，不联网，不读取、不保存、不调换任何登录凭证或 token。换号由你自己在 Claude 里登录完成。",
                   "Local files only: never reads, stores or swaps credentials or tokens. You always sign in yourself."),
                tr("不提供「快到限额就自动换号」：用多个账号绕开单个账号的用量限制，可能违反 Anthropic 的使用条款。",
                   "No auto-switch before the limit: using several accounts to get around usage limits may break Anthropic's terms."),
                tr("每次恢复和清理之前都会拍快照，可以一键撤销。", "Every restore and cleanup takes a snapshot first; Undo puts things back.")]),
        ]
        for i, (title, items) in enumerate(sections, 1):
            c = card(p)
            c.pack(fill="x", pady=(0, SP_L))
            r = tk.Frame(c, bg=CARD)
            r.pack(fill="x", padx=16, pady=14)
            tk.Label(r, text=str(i), font=font(11, "bold"), fg="white", bg=BRAND, width=2).pack(side="left", anchor="n")
            t = tk.Frame(r, bg=CARD)
            t.pack(side="left", padx=12, fill="x", expand=True)
            label(t, title, 11, "bold").pack(anchor="w", pady=(0, 6))
            for it in items:
                label(t, "• " + it, 10, color=MUTED, wraplength=560).pack(anchor="w", pady=1)

    def switch_to(self, a):
        email = a.get("email") or ""
        if email:
            self.root.clipboard_clear()
            self.root.clipboard_append(email)
        messagebox.showinfo(tr("切换到 ", "Switch to ") + (email or self.title_of(a)),
                            tr("邮箱已复制到剪贴板。\n\n1. 在 Claude 左下角点头像 → 退出登录\n2. 用这个邮箱登录（粘贴即可）\n3. 打开一次 Code 标签页\n\n本工具会在几秒内提醒你把对话恢复到这个号。\n\n为了你的账号安全，本工具不保存、不调换任何登录凭证。",
                               "The email is on your clipboard.\n\n1. In Claude: avatar (bottom left) → Log out\n2. Sign in with this email (paste it)\n3. Open the Code tab once\n\nWithin seconds this app will offer to restore your chats.\n\nThis app never stores or swaps sign-in credentials."))

    def page_settings(self, p):
        self.header(p, tr("设置", "Settings"), tr("后台任务、数据位置和关于", "Background job, data folders and about"))
        a = card(p)
        a.pack(fill="x")
        r = tk.Frame(a, bg=CARD)
        r.pack(fill="x", padx=16, pady=12)
        t = tk.Frame(r, bg=CARD)
        t.pack(side="left")
        label(t, tr("后台任务（自动备份 + 换号检测）", "Background job (backup + switch detection)"), 10, "bold").pack(anchor="w")
        label(t, tr("每分钟备份一次对话列表和额度记录，换号几秒内就会发现。关掉后不会自动恢复，也不会有提醒。",
                    "Backs up chats and usage every minute and notices a switch within seconds. Off: no automatic restore, no reminders."), 9, color=MUTED).pack(anchor="w")
        on = bool(self.status.get("autoBackup"))
        button(r, tr("关闭", "Turn off") if on else tr("开启", "Turn on"),
               lambda: self.run_action(["uninstall-agent" if on else "install-agent"]), primary=not on).pack(side="right")

        cfg_path = Path(os.environ.get("CSV_VAULT", "")) / "config.json"
        cfg = load_json(cfg_path, {}) or {}
        ar = cfg.get("auto_restore", True)
        tk.Frame(a, bg=BORDER, height=1).pack(fill="x", padx=16)
        r2 = tk.Frame(a, bg=CARD)
        r2.pack(fill="x", padx=16, pady=12)
        t2 = tk.Frame(r2, bg=CARD)
        t2.pack(side="left")
        label(t2, tr("换号后自动恢复对话", "Restore chats automatically after a switch"), 10, "bold").pack(anchor="w")
        label(t2, tr("检测到换号后倒数 10 秒自动恢复，期间可以取消。关掉后改为弹窗询问。",
                     "After a switch, restores after a 10-second countdown (cancelable). Off: ask first."), 9, color=MUTED).pack(anchor="w")

        def toggle_ar():
            c = load_json(cfg_path, {}) or {}
            c["auto_restore"] = not c.get("auto_restore", True)
            cfg_path.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
            self.render()
        button(r2, tr("关闭", "Turn off") if ar else tr("开启", "Turn on"), toggle_ar, primary=not ar).pack(side="right")

        gone = (self.usage or {}).get("removed") or []
        if gone:
            label(p, tr("已移除的账号", "Removed accounts"), 12, "bold", bg=BG).pack(anchor="w", pady=(SP_XL, SP_S))
            g = card(p)
            g.pack(fill="x")
            for i, r in enumerate(gone):
                if i:
                    tk.Frame(g, bg=BORDER, height=1).pack(fill="x", padx=16)
                row = tk.Frame(g, bg=CARD)
                row.pack(fill="x", padx=16, pady=10)
                label(row, r.get("email") or r.get("name") or r["org"][:8], 10).pack(side="left")
                button(row, tr("加回来", "Add back"),
                       lambda org=r["org"]: self.run_action(["usage", "--unremove", org])).pack(side="right")

        self.reminders_card(p, cfg_path)

        d = card(p)
        d.pack(fill="x", pady=(SP_L, 0))
        for title, path, btn, cmd in (
                (tr("Claude 数据文件夹", "Claude data folder"), self.status.get("dataRoot") or tr("未找到", "not found"),
                 tr("选择…", "Choose…"), self.choose_data_folder),
                (tr("保险库（备份）", "Vault (backups)"), str(VAULT_DIR or ""), tr("打开", "Open"), self.open_vault)):
            r = tk.Frame(d, bg=CARD)
            r.pack(fill="x", padx=16, pady=10)
            t = tk.Frame(r, bg=CARD)
            t.pack(side="left")
            label(t, title, 10, "bold").pack(anchor="w")
            label(t, path, 9, color=MUTED).pack(anchor="w")
            button(r, btn, cmd).pack(side="right")

        ab = card(p)
        ab.pack(fill="x", pady=(SP_L, 0))
        r = tk.Frame(ab, bg=CARD)
        r.pack(fill="x", padx=16, pady=12)
        if self.icon_img:
            tk.Label(r, image=self.icon_img, bg=CARD).pack(side="left", padx=(0, 10))
        t = tk.Frame(r, bg=CARD)
        t.pack(side="left")
        label(t, tr("Claude 换号助手", "Session Keeper for Claude"), 11, "bold").pack(anchor="w")
        label(t, tr("版本 ", "Version ") + VERSION, 9, color=MUTED).pack(anchor="w")
        gh = label(r, "GitHub ›", 10, color=BRAND, cursor="hand2")
        gh.pack(side="right")
        gh.bind("<Button-1>", lambda e: webbrowser.open(GITHUB_URL))
        label(ab, tr("只读写本机文件，不碰登录信息、token 和账号设置；除了你主动打开的广告，本工具不联网。恢复和清理前都会自动拍快照，可以一键撤销。\n与 Anthropic 无关。Claude 是 Anthropic, PBC 的商标。",
                     "Local files only: no network, never touches sign-in, tokens or account settings. Every restore and cleanup takes a snapshot first.\nNot affiliated with Anthropic. Claude is a trademark of Anthropic, PBC."),
              9, color=MUTED, wraplength=600).pack(anchor="w", padx=16, pady=(0, 12))
        self.ad_card(p)

    def reminders_card(self, p, cfg_path):
        label(p, tr("提醒", "Reminders"), 12, "bold", bg=BG).pack(anchor="w", pady=(SP_XXL, SP_M))
        cfg = load_json(cfg_path, {}) or {}
        c = card(p)
        c.pack(fill="x")

        def save(key, value):
            d = load_json(cfg_path, {}) or {}
            d[key] = value
            cfg_path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
            self.render()

        limit = int(cfg.get("quota_alert_at") or 90)
        rows = [("notify_switch", tr("换号提醒", "Account switch reminder"),
                 tr("一换号就弹系统通知：现在是哪个邮箱、对话要不要恢复、这个号的额度用了多少。",
                    "A notification as soon as you switch: which email, whether chats need restoring, how much is used.")),
                ("notify_quota", tr("额度提醒", "Usage reminder"),
                 tr(f"当前账号的每周额度用到 {limit}% 时提醒一次，并告诉你什么时候重置。",
                    f"Tells you once when the signed-in account reaches {limit}% of a limit, and when it resets."))]
        for i, (key, title, detail) in enumerate(rows):
            if i:
                tk.Frame(c, bg=BORDER, height=1).pack(fill="x", padx=16)
            r = tk.Frame(c, bg=CARD)
            r.pack(fill="x", padx=16, pady=12)
            t = tk.Frame(r, bg=CARD)
            t.pack(side="left", fill="x", expand=True)
            label(t, title, 10, "bold").pack(anchor="w")
            label(t, detail, 9, color=MUTED, wraplength=480).pack(anchor="w")
            on = cfg.get(key, True)
            button(r, tr("关闭", "Turn off") if on else tr("开启", "Turn on"), lambda k=key, v=on: save(k, not v),
                   primary=not on).pack(side="right")
        tk.Frame(c, bg=BORDER, height=1).pack(fill="x", padx=16)
        r = tk.Frame(c, bg=CARD)
        r.pack(fill="x", padx=16, pady=12)
        label(r, tr("提醒阈值", "Remind at"), 10).pack(side="left")
        for v in (80, 90, 95):
            tk.Button(r, text=f"{v}%", command=lambda v=v: save("quota_alert_at", v), font=font(9, "bold" if v == limit else "normal"),
                      fg="white" if v == limit else TEXT, bg=BRAND if v == limit else "#F1EDE9", relief="flat", bd=0,
                      padx=10, pady=3, cursor="hand2").pack(side="left", padx=(8, 0))
        button(r, tr("发一条试试", "Send a test"), lambda: self.run_action(["notify-test"])).pack(side="right")
        label(c, tr("提醒由后台任务发出，换号助手不用开着。", "The background job sends them — this app doesn't need to be open."),
              8, color=FAINT).pack(anchor="w", padx=16, pady=(0, 12))

    def ad_card(self, p):
        """Sponsor banner, clearly labelled. Nothing is loaded until you open it."""
        bg = "#FFF3EC"
        ad = tk.Frame(p, bg=bg, highlightbackground="#F4CDB8", highlightthickness=1)
        ad.pack(fill="x", pady=(SP_L, 0))
        r = tk.Frame(ad, bg=bg)
        r.pack(fill="x", padx=18, pady=16)
        logo = tk.Canvas(r, width=60, height=60, bg=bg, highlightthickness=0)
        logo.create_oval(2, 2, 58, 58, fill=BRAND, outline=BRAND)
        logo.create_text(30, 31, text="⚡", fill="white", font=font(20, "bold"))
        logo.pack(side="left")
        t = tk.Frame(r, bg=bg)
        t.pack(side="left", padx=14)
        top = tk.Frame(t, bg=bg)
        top.pack(anchor="w")
        tk.Label(top, text=tr("广告", "Ad"), font=font(8, "bold"), fg="white", bg=BRAND, padx=6).pack(side="left")
        label(top, "  tutu8.shop", 13, "bold", bg=bg).pack(side="left")
        label(t, tr("AI 会员代充值 —— 作者自营的充值网站", "AI subscription top-ups — the author's own shop"), 10, color=MUTED, bg=bg).pack(anchor="w", pady=(2, 6))
        chips = tk.Frame(t, bg=bg)
        chips.pack(anchor="w")
        for c in (tr("AI 会员代充", "AI subscription top-up"), tr("作者自营", "Run by the author"), tr("非 Anthropic 官方", "Not affiliated with Anthropic")):
            tk.Label(chips, text=c, font=font(8), fg=BRAND, bg="#FBE0D2", padx=6, pady=1).pack(side="left", padx=(0, 6))
        btns = tk.Frame(r, bg=bg)
        btns.pack(side="right")
        button(btns, tr("去看看 ↗", "Visit ↗"), lambda: webbrowser.open(AD_URL), primary=True, bg=bg).pack(fill="x")
        button(btns, tr("预览", "Preview"), lambda: webbrowser.open(AD_URL), bg=bg).pack(fill="x", pady=(6, 0))

    # ---------------------------------------------------------------- actions
    def run_with_claude_closed(self, args):
        """Quit Claude → run → reopen Claude (what the macOS app does)."""
        if self.busy:
            return
        if not claude_running():
            self.run_action(args)
            return
        self.busy = True
        self.build_sidebar()
        self.log_lines.append(tr("正在退出 Claude…", "Quitting Claude…"))

        def first_try():
            path = claude_exe_path()
            gone = stop_claude(force=False)
            self.later(lambda: after_try(path, gone))

        def after_try(path, gone):
            if not gone:
                if not messagebox.askyesno(tr("Claude 没有退出", "Claude didn't quit"),
                                           tr("Claude 还在运行（可能缩到了右下角托盘）。要强制结束它再继续吗？\n正在进行的对话会被打断。",
                                              "Claude is still running (maybe in the tray). End it and continue?\nA chat in progress will be interrupted.")):
                    self.busy = False
                    self.log_lines.append(tr("已取消：Claude 还在运行。", "Canceled: Claude is still running."))
                    self.refresh()
                    return
                threading.Thread(target=lambda: self.later(lambda: forced(path, stop_claude(force=True))), daemon=True).start()
                return
            go(path)

        def forced(path, gone):
            if not gone:
                self.busy = False
                messagebox.showerror(tr("无法退出 Claude", "Couldn't quit Claude"),
                                     tr("请手动完全退出 Claude（含托盘图标）后再试。", "Quit Claude completely (including the tray icon) and try again."))
                self.refresh()
                return
            go(path)

        def go(path):
            self.busy = False
            def reopen():
                if path:
                    try:
                        subprocess.Popen([path], close_fds=True,
                                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
                        self.log_lines.append(tr("已重新打开 Claude。", "Reopened Claude."))
                    except OSError:
                        pass
            self.run_action(args, after=reopen)

        threading.Thread(target=first_try, daemon=True).start()

    def restore(self, confirm=True):
        if confirm and not messagebox.askyesno(
                tr("恢复对话？", "Restore chats?"),
                tr("会先退出 Claude（正在进行的对话会中断），把所有账号的对话恢复到当前账号，完成后自动重新打开。",
                   "Claude quits (a running chat is interrupted), every chat is restored to this account, then Claude reopens.")):
            return
        self.run_with_claude_closed(["sync", "--all"])

    def undo(self):
        if messagebox.askyesno(tr("撤销上次操作？", "Undo the last action?"),
                               tr("会先退出 Claude，撤销上一次「恢复」或「清理」，再重新打开。", "Claude quits, the last restore or cleanup is undone, then Claude reopens.")):
            self.run_with_claude_closed(["rollback"])

    def prune(self):
        data = core_json(["prune", "--json"]) or {}
        n = data.get("count", 0)
        if not n:
            messagebox.showinfo(tr("不需要清理", "Nothing to clean up"), tr("所有对话都符合保留规则。", "Every chat matches the keep rule."))
            return
        items = "\n".join(f"· {x.get('project')} | {x.get('title')}" for x in (data.get("items") or [])[:12])
        if messagebox.askyesno(tr(f"清理 {n} 个旧对话？", f"Clean up {n} old chats?"),
                               tr("将从所有账号的列表里移除：\n", "Will be removed from every account:\n") + items +
                               tr("\n\n之后可以点「撤销」找回。", "\n\nYou can Undo afterwards.")):
            self.run_with_claude_closed(["prune"])

    def save_rules(self):
        vault = Path(os.environ.get("CSV_VAULT", ""))
        path = vault / "config.json"
        cfg = load_json(path, {}) or {}
        kr = cfg.get("keep_rules") or {}
        try:
            kr.update({"enabled": bool(self.keep_on.get()), "max_age_days": int(self.keep_days.get()),
                       "max_per_project": int(self.keep_per.get())})
        except (tk.TclError, ValueError):
            return
        cfg["keep_rules"] = kr
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self.rules = kr
        self.render()

    def rename(self, a):
        """Account details: note name, email (to correct a guess) and how it is paid for."""
        b = a.get("billing") or {}
        sug = b.get("suggest") or {}
        win = tk.Toplevel(self.root)
        win.title(tr("账号资料", "Account details"))
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)
        label(win, tr("账号资料", "Account details"), 13, "bold").grid(row=0, column=0, columnspan=2, sticky="w", padx=20, pady=(16, 2))
        label(win, tr("只保存在这台电脑上，不上传。扣费卡只写银行和尾号。", "Kept on this computer only. For the card, just the bank and last 4 digits."),
              9, color=MUTED).grid(row=1, column=0, columnspan=2, sticky="w", padx=20, pady=(0, 10))
        fields = [
            ("name", tr("备注名", "Name"), a.get("name") if a.get("named") else ""),
            ("email", tr("邮箱", "Email"), a.get("email") or ""),
            ("channel", tr("订阅渠道", "Paid via"), b.get("channel") or sug.get("channel") or ""),
            ("plan", tr("套餐", "Plan"), b.get("plan") or ""),
            ("since", tr("订阅日期", "Subscribed"), b.get("since") or sug.get("since") or ""),
            ("renews", tr("下次扣费", "Next charge"), b.get("renews") or ""),
            ("card", tr("扣费卡", "Card"), b.get("card") or ""),
            ("note", tr("其它", "Notes"), b.get("note") or ""),
        ]
        hints = {"channel": tr("Apple / Google Play / 官网 / 代充", "Apple / Google Play / claude.ai / reseller"),
                 "plan": "Pro / Max 5x / Max 20x", "since": tr("2026-10-18", "2026-10-18"),
                 "renews": tr("2026-12-18（之后每月同一天）", "2026-12-18 (then monthly)"), "card": tr("招行 1234", "Chase 1234")}
        entries = {}
        for r, (key, title, value) in enumerate(fields, start=2):
            label(win, title, 10, color=MUTED).grid(row=r, column=0, sticky="e", padx=(20, 8), pady=3)
            e = tk.Entry(win, width=34, font=font(10))
            e.insert(0, value)
            e.grid(row=r, column=1, sticky="w", padx=(0, 20), pady=3)
            entries[key] = e
            if key in hints:
                label(win, hints[key], 8, color=FAINT).grid(row=r, column=2, sticky="w", padx=(0, 20))
        if a.get("email") and a.get("emailSource") in (None, "guess"):
            label(win, tr("邮箱是推测的：不对就改掉，或者登录一次这个号会自动确认。", "The email is a guess: fix it, or sign in to this account once."),
                  8, color="#C9772E").grid(row=len(fields) + 2, column=1, columnspan=2, sticky="w")
        btns = tk.Frame(win, bg=CARD)
        btns.grid(row=len(fields) + 3, column=0, columnspan=3, sticky="e", padx=20, pady=(10, 16))

        def save():
            v = {k: e.get().strip() for k, e in entries.items()}
            for k in ("since", "renews"):
                if v[k]:
                    try:
                        dt.date.fromisoformat(v[k])
                    except ValueError:
                        messagebox.showerror(tr("日期格式不对", "Date format"), tr("请用 2026-12-18 这样的格式。", "Use a date like 2026-12-18."), parent=win)
                        return
            win.destroy()
            payload = {k: v[k] for k in ("channel", "plan", "since", "renews", "card", "note")}
            if v["email"] and v["email"].lower() != (a.get("email") or "").lower():
                payload["email"] = v["email"]

            def work():
                run_core(["usage", "--rename", a["org"], v["name"]], timeout=60)
                run_core(["usage", "--set-billing", a["org"]], timeout=60, input=json.dumps(payload, ensure_ascii=False))
                self.later(self.refresh)
            threading.Thread(target=work, daemon=True).start()
        button(btns, tr("保存", "Save"), save, primary=True).pack(side="right")
        button(btns, tr("取消", "Cancel"), win.destroy).pack(side="right", padx=8)

    def billing_line(self, a):
        b = a.get("billing") or {}
        parts = [x for x in (b.get("channel"), b.get("plan")) if x]
        if b.get("nextCharge") and b.get("nextChargeDays") is not None:
            d = b["nextChargeDays"]
            day = int(b["nextCharge"][-2:])
            when = tr("今天", "today") if d == 0 else tr("明天", "tomorrow") if d == 1 else tr(f"还有 {d} 天", f"in {d} days")
            parts.append(tr(f"每月 {day} 日扣费（{when}）", f"charges on the {day}th ({when})"))
        if b.get("card"):
            parts.append(b["card"])
        return " · ".join(parts)

    def paste_card(self, p):
        """Big, obvious place to paste Claude's usage page."""
        z = tk.Frame(p, bg=BRAND_SOFT, highlightbackground=BRAND, highlightthickness=1)
        z.pack(fill="x", pady=(0, SP_L))
        label(z, "📋", 26, bg=BRAND_SOFT).pack(side="left", padx=(SP_L, SP_M), pady=SP_L)
        t = tk.Frame(z, bg=BRAND_SOFT)
        t.pack(side="left", fill="x", expand=True, pady=SP_M)
        label(t, tr("粘贴 Claude 用量", "Paste Claude's usage"), 13, "bold", bg=BRAND_SOFT).pack(anchor="w")
        label(t, tr("在 Claude「设置 → 用量」全选复制（Ctrl+A、Ctrl+C），回到这里按 Ctrl+V 或点右边的按钮。",
                    "In Claude's Settings → Usage, copy the page (Ctrl+A, Ctrl+C), then press Ctrl+V here or click the button."),
              9, color=MUTED, bg=BRAND_SOFT, wraplength=440).pack(anchor="w", pady=(2, 0))
        cur = next((a for a in self.accounts() if a.get("current")), None)
        label(t, tr("记到：", "Saved to: ") + (self.title_of(cur) if cur else tr("当前登录的号", "the signed-in account"))
              + tr(" · 每周重置时间以后自动顺延", " · the weekly reset repeats on its own"),
              8, color=FAINT, bg=BRAND_SOFT).pack(anchor="w", pady=(2, 0))
        b = tk.Button(z, text=tr("  粘贴  Ctrl+V  ", "  Paste  Ctrl+V  "), command=self.paste_usage, font=font(12, "bold"),
                      fg="white", bg=BRAND, activebackground=BRAND, activeforeground="white", relief="flat",
                      cursor="hand2", padx=14, pady=8, bd=0)
        b.pack(side="right", padx=SP_L)

    def paste_usage(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        if not text.strip():
            messagebox.showinfo(tr("粘贴用量", "Paste usage"),
                                tr("剪贴板里没有文字。\n\n在 Claude 里打开「设置 → 用量」，全选复制页面文字（Ctrl+A、Ctrl+C），再点一次「粘贴用量」。",
                                   "No text on the clipboard.\n\nIn Claude, open Settings → Usage, copy the page text (Ctrl+A, Ctrl+C), then click Paste usage again."),
                                parent=self.root)
            return

        def work():
            code, out = run_core(["usage", "--paste"], timeout=60, input=text)
            def done():
                messagebox.showinfo(tr("粘贴用量", "Paste usage"), out or str(code), parent=self.root)
                self.refresh()
            self.later(done)
        threading.Thread(target=work, daemon=True).start()

    def set_weekly(self, a):
        """Weekday + time copied from Claude's Settings → Usage; repeats every week."""
        days = [tr(d_zh, d_en) for d_zh, d_en in (("周一", "Monday"), ("周二", "Tuesday"), ("周三", "Wednesday"),
                ("周四", "Thursday"), ("周五", "Friday"), ("周六", "Saturday"), ("周日", "Sunday"))]
        mine = a.get("weeklyResetMine") or {}
        win = tk.Toplevel(self.root)
        win.title(tr("每周重置时间", "Weekly reset"))
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)
        label(win, a.get("email") or self.title_of(a), 10, "bold").pack(anchor="w", padx=20, pady=(16, 4))
        label(win, tr("用这个号登录 Claude，打开「设置 → 用量」，把每周额度下面写的重置时间照着填进来。之后每周自动顺延。",
                      "Signed in with this account, open Claude's Settings → Usage and copy the weekly reset time. It repeats every week."),
              9, color=MUTED, wraplength=360).pack(anchor="w", padx=20)
        row = tk.Frame(win, bg=CARD)
        row.pack(anchor="w", padx=20, pady=12)
        day = tk.StringVar(value=days[int(mine.get("dow", 0))])
        tk.OptionMenu(row, day, *days).pack(side="left")
        hh, mm = (mine.get("hm") or "12:00").split(":")
        h = tk.Spinbox(row, from_=0, to=23, width=3, format="%02.0f")
        h.delete(0, "end"); h.insert(0, hh)
        h.pack(side="left", padx=(10, 2))
        label(row, ":", 10).pack(side="left")
        m = tk.Spinbox(row, from_=0, to=59, width=3, format="%02.0f")
        m.delete(0, "end"); m.insert(0, mm)
        m.pack(side="left", padx=(2, 0))
        btns = tk.Frame(win, bg=CARD)
        btns.pack(fill="x", padx=20, pady=(0, 16))

        def save():
            try:
                hm = f"{int(h.get()):02d}:{int(m.get()):02d}"
            except ValueError:
                return
            win.destroy()
            self.run_action(["usage", "--set-weekly", a["org"], str(days.index(day.get())), hm])

        def clear():
            win.destroy()
            self.run_action(["usage", "--clear-weekly", a["org"]])
        button(btns, tr("保存", "Save"), save, primary=True).pack(side="right")
        button(btns, tr("取消", "Cancel"), win.destroy).pack(side="right", padx=8)
        if mine:
            button(btns, tr("清除", "Clear"), clear).pack(side="left")

    def remove_account(self, a):
        who = a.get("email") or self.title_of(a)
        if messagebox.askyesno(tr("移除 ", "Remove ") + who + "?",
                               tr("它会从总览和额度页消失，也不会再收到它的额度提醒。\n\n对话不会删除，Claude 里的账号也不受影响。以后再登录这个号，或在「设置 → 已移除的账号」里点「加回来」，就会重新显示。",
                                  "It disappears from Overview and Usage, and you won't get usage reminders for it.\n\nNo chats are deleted and nothing changes in Claude. Sign in with it again, or use Settings → Removed accounts → Add back, to show it again."),
                               parent=self.root):
            self.run_action(["usage", "--remove", a["org"]])

    def choose_data_folder(self):
        folder = filedialog.askdirectory(title=tr("选择 Claude 数据文件夹", "Choose Claude data folder"))
        if not folder:
            return
        if os.path.basename(folder).lower() == "claude-code-sessions":
            folder = os.path.dirname(folder)
        if not os.path.isfile(os.path.join(folder, "config.json")) or \
                not os.path.isdir(os.path.join(folder, "claude-code-sessions")):
            messagebox.showwarning(tr("文件夹不对", "Wrong folder"),
                                   tr("所选文件夹需要同时包含 config.json 和 claude-code-sessions。",
                                      "The folder must contain config.json and claude-code-sessions."))
            return
        PATHS_FILE.parent.mkdir(parents=True, exist_ok=True)
        PATHS_FILE.write_text(json.dumps({"app_dir": folder}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.environ["CSV_APP_DIR"] = folder
        self.log_lines.append(tr("已保存 Claude 数据文件夹。", "Claude data folder saved."))
        self.refresh()

    def open_vault(self):
        try:
            if os.name == "nt":
                os.startfile(str(VAULT_DIR))
            else:
                subprocess.run(["open", str(VAULT_DIR)])
        except OSError as exc:
            messagebox.showerror(tr("无法打开文件夹", "Couldn't open folder"), str(exc))

    def check_pending_switch(self):
        path = Path(os.environ.get("CSV_VAULT", "")) / "pending-switch.json"
        pending = load_json(path)
        if not pending or self.busy:
            return
        try:
            os.remove(path)
        except OSError:
            pass
        count = pending.get("missing", 0)
        self.root.deiconify()
        self.root.lift()
        cfg = load_json(Path(os.environ.get("CSV_VAULT", "")) / "config.json", {}) or {}
        if cfg.get("auto_restore", True):
            self.auto_restore_countdown(count)
        elif messagebox.askyesno(tr("检测到你换了账号", "You switched accounts"),
                                 tr(f"当前账号里缺少 {count} 个之前的对话。现在恢复吗？",
                                    f"This account is missing {count} of your chats. Restore now?")):
            self.restore()

    def auto_restore_countdown(self, count, seconds=10):
        """Restore by itself after a short countdown; the user can cancel or go now."""
        win = tk.Toplevel(self.root, bg=BRAND)
        win.title(tr("检测到你换了账号", "You switched accounts"))
        win.attributes("-topmost", True)
        win.resizable(False, False)
        box = tk.Frame(win, bg=BRAND)
        box.pack(padx=22, pady=18)
        label(box, tr("检测到你换了账号", "You switched accounts"), 13, "bold", color="white", bg=BRAND).pack(anchor="w")
        msg = label(box, "", 10, color="white", bg=BRAND)
        msg.pack(anchor="w", pady=(4, 12))
        row = tk.Frame(box, bg=BRAND)
        row.pack(anchor="e")
        state = {"left": seconds, "done": False}

        def finish(go):
            if state["done"]:
                return
            state["done"] = True
            win.destroy()
            if go:
                self.restore(confirm=False)
            else:
                self.log_lines.append(tr("已取消自动恢复。需要时可以在「概览」点「恢复所有对话」。",
                                         "Automatic restore canceled."))
                self.render()

        tk.Button(row, text=tr("取消", "Cancel"), command=lambda: finish(False), font=font(10), relief="flat",
                  bg="#F3A47F", fg="white", activebackground="#F0B394", bd=0, padx=14, pady=5).pack(side="left", padx=(0, 8))
        tk.Button(row, text=tr("立即恢复", "Restore now"), command=lambda: finish(True), font=font(10, "bold"), relief="flat",
                  bg="white", fg=BRAND, activebackground="#FFF1EA", bd=0, padx=14, pady=5).pack(side="left")

        def tick():
            if state["done"]:
                return
            msg.configure(text=tr(f"{state['left']} 秒后自动把 {count} 个对话恢复到这个号，Claude 会重启一下。",
                                  f"Restoring {count} chats to this account in {state['left']} s — Claude will restart."))
            if state["left"] <= 0:
                finish(True)
                return
            state["left"] -= 1
            win.after(1000, tick)
        tick()


def main():
    if os.name != "nt" and not os.environ.get("CSV_ALLOW_NON_WINDOWS"):
        raise SystemExit("The Windows UI must be run on Windows.")
    global VAULT_DIR, CORE_EXE
    VAULT_DIR, CORE_EXE = bootstrap()
    importlib.import_module("claude_sessions")
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
