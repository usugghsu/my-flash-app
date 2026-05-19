"""
ERP System - Smart Launcher
Run: python launcher.py
"""

import tkinter as tk
from tkinter import font as tkfont
import threading, subprocess, socket, webbrowser
import os, sys, time, requests, hashlib, uuid

# ──────────────────────────────────────────
APP_SCRIPT  = "app.exe"          # <-- app.exe (compiled)
APP_PORT    = 5001
APP_TITLE   = "ERP System"
APP_VERSION = "v2.0"
STATUS_URL  = f"http://127.0.0.1:{APP_PORT}/internal/status"
# ──────────────────────────────────────────

# ── LIGHT THEME COLORS ────────────────────
BG        = "#F7F8FC"
CARD      = "#FFFFFF"
BORDER    = "#E2E6F0"
BORDER2   = "#CBD3E8"

ACCENT    = "#2563EB"
ACCENT_H  = "#1D4ED8"
GREEN     = "#16A34A"
GREEN_BG  = "#DCFCE7"
YELLOW    = "#D97706"
YELLOW_BG = "#FEF3C7"
RED       = "#DC2626"
RED_BG    = "#FEE2E2"

TEXT      = "#0F172A"
TEXT2     = "#374151"
DIM       = "#6B7280"
MUTED     = "#9CA3AF"
WHITE     = "#FFFFFF"

F_TITLE   = ("Segoe UI", 18, "bold")
F_SUB     = ("Segoe UI", 9)
F_CARD_H  = ("Segoe UI", 8, "bold")
F_URL     = ("Consolas", 10, "bold")
F_BTN     = ("Segoe UI", 9, "bold")
F_LOG_H   = ("Segoe UI", 8, "bold")
F_LOG     = ("Consolas", 8)
F_HWID    = ("Consolas", 8)
F_STATUS  = ("Segoe UI", 9, "bold")
F_DOT     = ("Segoe UI", 14)
# ──────────────────────────────────────────


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80)); ip = s.getsockname()[0]; s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def short_hwid():
    try:
        return hashlib.sha256(hex(uuid.getnode()).encode()).hexdigest()[:16].upper()
    except Exception:
        return "N/A"


class Launcher:
    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_TITLE} -- Launcher")
        self.root.geometry("580x640")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.flask_proc = None
        self.local_url  = f"http://{get_local_ip()}:{APP_PORT}"
        self.ngrok_url  = ""
        self.polling    = True

        self._build_ui()
        threading.Thread(target=self._start_flask, daemon=True).start()

    # ====== UI ==============================
    def _build_ui(self):
        r = self.root

        # TOP HEADER BAR
        header = tk.Frame(r, bg=WHITE, height=72)
        header.pack(fill="x")
        header.pack_propagate(False)

        left = tk.Frame(header, bg=WHITE)
        left.pack(side="left", padx=22, pady=0)
        left.pack_configure(anchor="center")

        icon_box = tk.Frame(left, bg=ACCENT, width=40, height=40)
        icon_box.pack(side="left", pady=16)
        icon_box.pack_propagate(False)
        tk.Label(icon_box, text="E", font=("Segoe UI", 18, "bold"),
                 fg=WHITE, bg=ACCENT).place(relx=0.5, rely=0.5, anchor="center")

        title_frame = tk.Frame(left, bg=WHITE)
        title_frame.pack(side="left", padx=12, pady=16)
        tk.Label(title_frame, text=APP_TITLE, font=F_TITLE,
                 fg=TEXT, bg=WHITE).pack(anchor="w")
        tk.Label(title_frame, text=f"Smart Launcher  {APP_VERSION}",
                 font=F_SUB, fg=MUTED, bg=WHITE).pack(anchor="w")

        right = tk.Frame(header, bg=WHITE)
        right.pack(side="right", padx=22)
        self._pill = tk.Frame(right, bg=YELLOW_BG, padx=10, pady=4)
        self._pill.pack(pady=24)
        self._sdot = tk.Label(self._pill, text="*", font=F_DOT,
                              fg=YELLOW, bg=YELLOW_BG)
        self._sdot.pack(side="left")
        self._slbl = tk.Label(self._pill, text=" Starting...",
                              font=F_STATUS, fg=YELLOW, bg=YELLOW_BG)
        self._slbl.pack(side="left")

        # DIVIDER
        tk.Frame(r, bg=BORDER, height=1).pack(fill="x")

        # BODY
        body = tk.Frame(r, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=16)

        # URL CARDS
        self._local_var, self._local_btn = self._url_card(
            body,
            "[LOCAL]  LAN Connection",
            "Use from any device on the same network",
            ACCENT, "#EFF6FF"
        )
        self._online_var, self._online_btn = self._url_card(
            body,
            "[ONLINE]  Ngrok Tunnel",
            "Add Ngrok Token in Settings to access from anywhere",
            GREEN, GREEN_BG
        )

        self._local_var.set(self.local_url)
        self._online_var.set("Connecting to Ngrok...")

        # ACTION BUTTONS
        btn_row = tk.Frame(body, bg=BG)
        btn_row.pack(fill="x", pady=(4, 0))

        self._mk_btn(
            btn_row, "Open Browser",
            self._open_browser,
            bg=ACCENT, fg=WHITE, hover=ACCENT_H
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        self._mk_btn(
            btn_row, "Ngrok Settings",
            self._open_settings,
            bg=WHITE, fg=TEXT2, hover=BORDER, border=BORDER2
        ).pack(side="left", fill="x", expand=True, padx=(6, 0))

        # LOG BOX
        log_header = tk.Frame(body, bg=BG)
        log_header.pack(fill="x", pady=(16, 6))
        tk.Label(log_header, text="SERVER LOG", font=F_LOG_H,
                 fg=DIM, bg=BG).pack(side="left")

        log_wrap = tk.Frame(body, bg=WHITE,
                            highlightbackground=BORDER2,
                            highlightthickness=1)
        log_wrap.pack(fill="both", expand=True)

        self._log = tk.Text(
            log_wrap, bg=WHITE, fg=TEXT2,
            font=F_LOG, relief="flat", bd=0,
            state="disabled", wrap="word",
            selectbackground=ACCENT,
            selectforeground=WHITE,
            padx=12, pady=10
        )
        self._log.pack(fill="both", expand=True)

        self._log.tag_config("ok",   foreground=GREEN)
        self._log.tag_config("warn", foreground=YELLOW)
        self._log.tag_config("err",  foreground=RED)
        self._log.tag_config("info", foreground=ACCENT)
        self._log.tag_config("dim",  foreground=DIM)
        self._log.tag_config("ts",   foreground=MUTED)

        # FOOTER
        footer = tk.Frame(r, bg=WHITE, height=34)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Frame(r, bg=BORDER, height=1).pack(fill="x", side="bottom")

        tk.Label(footer,
                 text=f"HWID: {short_hwid()}",
                 font=F_HWID, fg=MUTED, bg=WHITE
                 ).pack(side="left", padx=16, pady=8)
        tk.Label(footer,
                 text=f"Port: {APP_PORT}",
                 font=F_HWID, fg=MUTED, bg=WHITE
                 ).pack(side="right", padx=16, pady=8)

    # ── URL CARD ────────────────────────────
    def _url_card(self, parent, title, subtitle, accent_color, accent_bg):
        card = tk.Frame(parent, bg=WHITE,
                        highlightbackground=BORDER2,
                        highlightthickness=1)
        card.pack(fill="x", pady=(0, 10))

        stripe = tk.Frame(card, bg=accent_color, width=4)
        stripe.pack(side="left", fill="y")

        inner = tk.Frame(card, bg=WHITE)
        inner.pack(fill="x", padx=14, pady=10, expand=True)

        tk.Label(inner, text=title, font=F_CARD_H,
                 fg=accent_color, bg=WHITE).pack(anchor="w")
        tk.Label(inner, text=subtitle, font=F_SUB,
                 fg=DIM, bg=WHITE).pack(anchor="w", pady=(1, 6))

        url_row = tk.Frame(inner, bg=WHITE)
        url_row.pack(fill="x")

        url_bg = tk.Frame(url_row, bg=BG,
                          highlightbackground=BORDER,
                          highlightthickness=1)
        url_bg.pack(side="left", fill="x", expand=True)

        var = tk.StringVar(value="Loading...")
        entry = tk.Entry(
            url_bg, textvariable=var,
            font=F_URL, fg=TEXT, bg=BG,
            relief="flat", bd=0,
            readonlybackground=BG,
            state="readonly"
        )
        entry.pack(fill="x", ipady=7, ipadx=8)

        btn = tk.Button(
            url_row, text="Copy",
            font=("Segoe UI", 8, "bold"),
            bg=WHITE, fg=accent_color,
            activebackground=accent_bg,
            activeforeground=accent_color,
            relief="flat", bd=0,
            cursor="hand2", padx=14, pady=8,
            highlightbackground=accent_color,
            highlightthickness=1
        )
        btn.config(command=lambda v=var, b=btn, ac=accent_color, abg=accent_bg:
                   self._copy(v, b, ac, abg))
        btn.pack(side="left", padx=(8, 0))

        return var, btn

    def _mk_btn(self, parent, text, cmd, bg, fg, hover=None, border=None):
        btn = tk.Button(
            parent, text=text, command=cmd,
            bg=bg, fg=fg,
            activebackground=hover or bg,
            activeforeground=fg,
            relief="flat", bd=0,
            font=F_BTN, cursor="hand2",
            pady=10, padx=16
        )
        if border:
            btn.config(highlightbackground=border, highlightthickness=1)
        return btn

    # ====== FLASK ===========================
    def _get_base_dir(self):
        """
        Launcher er actual folder ber koro.
        Nuitka onefile e sys.argv[0] temp dir point korte pare —
        tai NUITKA_ONEFILE_PARENT ke priority dewa holo.
        """
        parent = os.environ.get('NUITKA_ONEFILE_PARENT', '')
        if parent and os.path.isfile(parent):
            return os.path.dirname(os.path.abspath(parent))
        return os.path.dirname(os.path.abspath(sys.argv[0]))

    def _is_port_in_use(self, port):
        """Port already use hoye ache kina check koro"""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(1)
                return s.connect_ex(('127.0.0.1', port)) == 0
        except Exception:
            return False

    def _monitor_process(self):
        """app.exe band hoye gele launcher ke notify koro"""
        if not self.flask_proc:
            return
        self.flask_proc.wait()
        if not self.polling:
            return  # user intentionally closed
        code = self.flask_proc.returncode
        self._msg(f"[ERROR] app.exe unexpectedly stopped! (exit code: {code})", "err")
        self._status("Crashed", RED, RED_BG)

    def _start_flask(self):
        self._msg("[INFO] Flask app starting...", "info")
        try:
            # ── Port busy check ──
            if self._is_port_in_use(APP_PORT):
                self._msg(f"[WARN] Port {APP_PORT} already in use — another instance running?", "warn")
                self._msg(f"[INFO] Connecting to existing server...", "info")
                self._wait_then_poll()
                return

            # ── app.exe khojo — Nuitka safe path ──
            base_dir = self._get_base_dir()
            script_path = os.path.join(base_dir, APP_SCRIPT)
            self._msg(f"[INFO] Looking for: {script_path}", "dim")

            if not os.path.exists(script_path):
                fallback = os.path.join(base_dir, "app.py")
                if os.path.exists(fallback):
                    script_path = fallback
                    self._msg("[WARN] app.exe not found, using app.py", "warn")
                else:
                    raise FileNotFoundError(
                        f"app.exe not found in: {base_dir}\n"
                        f"Make sure app.exe is in the same folder as PaglaERP.exe"
                    )

            cmd = [script_path] if script_path.endswith(".exe") else [sys.executable, script_path]

            self.flask_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
            threading.Thread(target=self._pipe_log, args=(self.flask_proc,), daemon=True).start()
            threading.Thread(target=self._monitor_process, daemon=True).start()
            self._wait_then_poll()
        except FileNotFoundError as e:
            self._msg(f"[ERROR] {e}", "err")
            self._status("Error", RED, RED_BG)
        except Exception as e:
            self._msg(f"[ERROR] {e}", "err")
            self._status("Error", RED, RED_BG)

    def _wait_then_poll(self):
        self._msg("[WAIT] Waiting for Flask to be ready...", "warn")
        self._msg("[INFO] First run may take 60-90s (onefile extracting)...", "dim")
        # 180 x 0.5s = 90 seconds max — enough for first-run onefile extraction
        for i in range(180):
            # Check if process died early
            if self.flask_proc and self.flask_proc.poll() is not None:
                self._msg("[ERROR] app.exe exited before server started!", "err")
                self._status("Failed", RED, RED_BG)
                return
            try:
                r = requests.get(f"http://127.0.0.1:{APP_PORT}", timeout=1)
                break  # any response = server is up
            except Exception:
                if i % 10 == 0 and i > 0:
                    self._msg(f"[WAIT] Still waiting... ({i//2}s)", "dim")
                time.sleep(0.5)
        else:
            self._msg("[ERROR] Flask did not start within 90 seconds.", "err")
            self._status("Failed", RED, RED_BG)
            return

        self._msg(f"[OK] Local server running: {self.local_url}", "ok")
        self._status("Running", GREEN, GREEN_BG)

        self._msg("[INFO] Monitoring Ngrok URL in background...", "info")
        self._online_var.set("Checking Ngrok status...")
        
        while self.polling:
            try:
                d = requests.get(STATUS_URL, timeout=2).json()
                if d.get("ngrok_active") and d.get("ngrok_url"):
                    new_url = d["ngrok_url"].replace("http://", "https://")
                    # লিংক নতুন পেলে আপডেট করবে
                    if self.ngrok_url != new_url:
                        self.ngrok_url = new_url
                        self._online_var.set(self.ngrok_url)
                        self._msg(f"[OK] Online URL: {self.ngrok_url}", "ok")
                else:
                    # ডিসকানেক্ট হয়ে গেলে
                    if self.ngrok_url != "":
                        self.ngrok_url = ""
                        self._online_var.set("Add Ngrok Token in Settings")
                    elif self._online_var.get() == "Checking Ngrok status...":
                        self._online_var.set("Add Ngrok Token in Settings")
            except Exception:
                pass
            
            time.sleep(2)  # প্রতি ২ সেকেন্ড পর পর চেক করবে

    def _pipe_log(self, proc):
        for line in iter(proc.stdout.readline, ""):
            l = line.strip()
            if l:
                tag = "ok" if "running" in l.lower() else "dim"
                self._msg(f"  {l}", tag)

    # ====== ACTIONS ========================
    def _copy(self, var, btn, accent_color, accent_bg):
        url = var.get()
        if any(x in url for x in ["Loading", "Connecting", "Add Ngrok"]):
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.root.update()
        self._msg(f"[COPY] Copied: {url}", "info")
        o_bg, o_fg, o_t = btn.cget("bg"), btn.cget("fg"), btn.cget("text")
        btn.config(bg=accent_bg, fg=accent_color, text="Copied!")
        self.root.after(1500, lambda: btn.config(bg=o_bg, fg=o_fg, text=o_t))

    def _open_browser(self):
        webbrowser.open(self.local_url)
        self._msg(f"[INFO] Browser opened: {self.local_url}", "info")

    def _open_settings(self):
        webbrowser.open(f"{self.local_url}/settings")
        self._msg("[INFO] Settings page opened", "info")

    # ====== HELPERS ========================
    def _status(self, txt, color, bg_color):
        def _do():
            self._pill.config(bg=bg_color)
            self._sdot.config(fg=color, bg=bg_color)
            self._slbl.config(text=f" {txt}", fg=color, bg=bg_color)
        self.root.after(0, _do)

    def _msg(self, msg, tag="dim"):
        ts = time.strftime("%H:%M:%S")
        def _do():
            self._log.config(state="normal")
            self._log.insert("end", f"[{ts}]  ", "ts")
            self._log.insert("end", f"{msg}\n", tag)
            self._log.see("end")
            self._log.config(state="disabled")
        self.root.after(0, _do)

    def _on_close(self):
        import tkinter.messagebox as mb
        if mb.askyesno("Close?", "Closing will stop the server too.\nAre you sure?"):
            self.polling = False
            if self.flask_proc:
                try:
                    # Windows e terminate() শুধু parent kill kore
                    # child process (actual Flask server) alive thake
                    # taskkill /F /T = force kill + entire process tree
                    subprocess.call(
                        ['taskkill', '/F', '/T', '/PID', str(self.flask_proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL
                    )
                except Exception:
                    try:
                        self.flask_proc.terminate()
                    except Exception:
                        pass
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    root.update_idletasks()
    w, h = 580, 640
    x = (root.winfo_screenwidth()  // 2) - (w // 2)
    y = (root.winfo_screenheight() // 2) - (h // 2)
    root.geometry(f"{w}x{h}+{x}+{y}")
    Launcher(root)
    root.mainloop()
