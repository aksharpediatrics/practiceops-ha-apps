"""One-time setup for the Patriot robot, run on a Windows PC with a screen.

Opens a visible browser at Patriot and a small control window. You do the clicking; this program
  1. records the sign-in steps (passwords, codes and usernames are never recorded),
  2. reads the authenticator QR code when you add "Authenticator App" in Patriot, shows the
     current 6-digit code, and keeps the secret key in Windows Credential Manager for this Windows
     user (never printed, never written to a plain file). See it again any time with --show-key.
  3. records the clicks you make to download each report and keeps a copy of each file.

Everything is saved to Documents\\PatriotRobotSetup\\<date-time>\\ on this PC only:
  recording.json  - the steps (no passwords, codes or session cookies)
  reports\\        - the downloaded reports (these contain payroll data: keep them on this PC)
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import tkinter as tk
import urllib.parse
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

START_URL = "https://www.patriotsoftware.com/"
KEYRING_SERVICE = "PracticeOps Patriot robot"
KEYRING_USER = "authenticator-key"
OUT = Path.home() / "Documents" / "PatriotRobotSetup" / datetime.now().strftime("%Y-%m-%d_%H%M")

# Injected into every page and frame. Sends a description of each click/change to Python.
RECORDER_JS = r"""
(() => {
  if (window.__patriotRecorder) return;
  window.__patriotRecorder = true;
  const SECRET = /pass|user|email|login|otp|code|mfa|token|secret|ssn|account|routing/i;
  const clip = (s, n = 80) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const cssPath = (el) => {
    const parts = [];
    for (let e = el; e && e.nodeType === 1 && parts.length < 6; e = e.parentElement) {
      if (e.id) { parts.unshift("#" + CSS.escape(e.id)); break; }
      let i = 1;
      for (let s = e.previousElementSibling; s; s = s.previousElementSibling)
        if (s.tagName === e.tagName) i++;
      parts.unshift(e.tagName.toLowerCase() + ":nth-of-type(" + i + ")");
    }
    return parts.join(" > ");
  };
  const label = (el) => {
    if (el.labels && el.labels[0]) return clip(el.labels[0].innerText);
    const by = el.getAttribute("aria-labelledby");
    const ref = by && document.getElementById(by);
    return ref ? clip(ref.innerText) : "";
  };
  const describe = (el) => ({
    tag: el.tagName.toLowerCase(),
    id: el.id || null,
    name: el.getAttribute("name"),
    type: el.getAttribute("type"),
    role: el.getAttribute("role"),
    aria_label: el.getAttribute("aria-label"),
    title: el.getAttribute("title"),
    label: label(el) || null,
    placeholder: el.getAttribute("placeholder"),
    text: el.tagName === "INPUT" || el.tagName === "TEXTAREA" ? null : clip(el.innerText) || null,
    href: el.getAttribute("href"),
    test_id: el.getAttribute("data-testid") || el.getAttribute("data-test") || el.getAttribute("data-qa"),
    css: cssPath(el),
    url: location.href,
  });
  const send = (ev) => { try { window.__patriotRec(ev); } catch (e) {} };
  const CLICKABLE = "a,button,input,select,textarea,label,summary,[role=button],[role=link]," +
    "[role=menuitem],[role=tab],[role=option],[role=checkbox],[onclick],[tabindex]";
  document.addEventListener("click", (e) => {
    const el = (e.target.closest && e.target.closest(CLICKABLE)) || e.target;
    if (el && el.nodeType === 1) send({ kind: "click", ...describe(el) });
  }, true);
  document.addEventListener("change", (e) => {
    const el = e.target;
    if (!el || el.nodeType !== 1) return;
    const d = describe(el);
    let value = el.value;
    if (el.type === "checkbox" || el.type === "radio") value = el.checked;
    else if (el.type === "password" || SECRET.test([d.name, d.id, d.label, d.placeholder,
             el.getAttribute("autocomplete")].join(" ")) || /^\d{4,8}$/.test(String(value)))
      value = "[not recorded]";
    else if (el.tagName === "SELECT")
      value = { value: el.value, text: clip(el.options[el.selectedIndex]?.text) };
    send({ kind: "change", ...d, value });
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter") send({ kind: "enter", ...describe(e.target) });
  }, true);
})();
"""

PHASES = {
    "signin": "1. Sign in",
    "totp": "2. Add the authenticator",
    "resignin": "3. Sign in again with the authenticator",
    "reports": "4. Download each report",
}


class Robot(threading.Thread):
    """Owns the browser. Playwright's sync API must stay on one thread, so the window talks to
    it through a queue."""

    def __init__(self, to_ui: queue.Queue):
        super().__init__(daemon=True)
        self.cmds: queue.Queue = queue.Queue()
        self.to_ui = to_ui
        self.phase = "signin"
        self.paused = False
        self.steps: list[dict] = []
        self.downloads: list = []
        self.saved = 0

    # ---- events from the browser (run on this thread while it pumps) ----
    def _record(self, source, ev):
        if self.paused or not isinstance(ev, dict):
            return
        ev["phase"] = self.phase
        ev["t"] = round(time.time(), 2)
        ev["frame_url"] = source["frame"].url if source.get("frame") else None
        self.steps.append(ev)
        self.to_ui.put(("count", len(self.steps)))

    def _nav(self, frame):
        if frame.parent_frame is None and not self.paused:
            self.steps.append({"kind": "nav", "url": frame.url, "phase": self.phase,
                               "t": round(time.time(), 2)})

    def _watch(self, page):
        page.on("download", lambda d: self.downloads.append(d))
        page.on("framenavigated", self._nav)

    def _save_downloads(self):
        while self.downloads:
            d = self.downloads.pop(0)
            self.saved += 1
            name = re.sub(r'[<>:"/\\|?*]', "_", d.suggested_filename or "report")
            target = OUT / "reports" / f"{self.saved:02d}-{name}"
            target.parent.mkdir(parents=True, exist_ok=True)
            d.save_as(target)
            self.steps.append({"kind": "download", "file": target.name, "url": d.url,
                               "suggested_filename": d.suggested_filename,
                               "phase": self.phase, "t": round(time.time(), 2)})
            self.to_ui.put(("download", target.name))

    def _read_qr(self) -> str | None:
        import cv2
        import numpy as np

        detector = cv2.QRCodeDetector()
        shots = []
        for page in self.ctx.pages:
            shots.append(page.screenshot())
            for frame in page.frames:
                for el in frame.locator("img, canvas, svg").all()[:40]:
                    try:
                        box = el.bounding_box()
                        if box and box["width"] >= 60 and box["height"] >= 60:
                            shots.append(el.screenshot())
                    except Exception:
                        pass
        for png in shots:
            img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            for scale in (1, 2):
                im = img if scale == 1 else cv2.resize(img, None, fx=2, fy=2,
                                                        interpolation=cv2.INTER_NEAREST)
                text, _, _ = detector.detectAndDecode(im)
                if text.startswith("otpauth://"):
                    secret = urllib.parse.parse_qs(urllib.parse.urlparse(text).query).get("secret")
                    if secret:
                        return secret[0]
        return None

    def run(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False, args=["--start-maximized"])
            self.ctx = browser.new_context(accept_downloads=True, no_viewport=True)
            self.ctx.expose_binding("__patriotRec", self._record)
            self.ctx.add_init_script(RECORDER_JS)
            self.ctx.on("page", self._watch)
            page = self.ctx.new_page()
            page.goto(START_URL)
            self.to_ui.put(("ready", None))
            while True:
                try:
                    cmd, arg = self.cmds.get_nowait()
                except queue.Empty:
                    cmd = None
                if cmd == "phase":
                    self.phase = arg
                    self.steps.append({"kind": "phase", "phase": arg, "t": round(time.time(), 2)})
                elif cmd == "pause":
                    self.paused = arg
                elif cmd == "qr":
                    try:
                        self.to_ui.put(("qr", self._read_qr()))
                    except Exception as e:  # noqa: BLE001 - shown to the person
                        self.to_ui.put(("qr_error", str(e)))
                elif cmd == "finish":
                    self._save_downloads()
                    OUT.mkdir(parents=True, exist_ok=True)
                    (OUT / "recording.json").write_text(json.dumps(
                        {"recorded_at": datetime.now().isoformat(timespec="seconds"),
                         "start_url": START_URL, "steps": self.steps}, indent=2),
                        encoding="utf-8")
                    browser.close()
                    self.to_ui.put(("finished", str(OUT)))
                    return
                self._save_downloads()
                pages = self.ctx.pages
                if pages:
                    pages[0].wait_for_timeout(200)
                else:
                    page = self.ctx.new_page()


class Window:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Patriot robot setup")
        self.root.attributes("-topmost", True)
        self.root.geometry("+30+30")
        self.events: queue.Queue = queue.Queue()
        self.robot = Robot(self.events)
        self.secret: str | None = None
        self.shown = False

        f = ttk.Frame(self.root, padding=14)
        f.pack(fill="both", expand=True)
        self.title = ttk.Label(f, text="Opening the browser…", font=("Segoe UI", 13, "bold"))
        self.title.pack(anchor="w")
        self.text = ttk.Label(f, text="", wraplength=430, justify="left", font=("Segoe UI", 10))
        self.text.pack(anchor="w", pady=(6, 10))
        self.code_box = ttk.Frame(f)
        self.code = ttk.Label(self.code_box, text="", font=("Consolas", 30, "bold"))
        self.code.pack(anchor="w")
        self.code_left = ttk.Label(self.code_box, text="")
        self.code_left.pack(anchor="w")
        row = ttk.Frame(self.code_box)
        row.pack(anchor="w", pady=(8, 0))
        self.key = ttk.Label(row, text="", font=("Consolas", 11))
        self.key.pack(side="left")
        ttk.Button(row, text="Show / hide key", command=self.toggle_key).pack(side="left", padx=6)
        ttk.Button(row, text="Copy key", command=self.copy_key).pack(side="left")
        self.status = ttk.Label(f, text="", foreground="#555")
        self.status.pack(anchor="w", pady=(8, 0))
        buttons = ttk.Frame(f)
        buttons.pack(fill="x", pady=(10, 0))
        self.btn = ttk.Button(buttons, text="", command=self.next)
        self.btn.pack(side="right")
        self.later = ttk.Button(buttons, text="Finish for now (reports later)",
                                command=self.finish_now)
        self.step = "wait"
        self.counts = {"steps": 0, "files": 0}

    # ---- steps ----
    def show(self, title, text, button):
        self.title.config(text=title)
        self.text.config(text=text)
        self.btn.config(text=button, state="normal")

    def next(self):
        s = self.step
        if s == "signin":
            self.robot.cmds.put(("phase", "totp"))
            self.robot.cmds.put(("pause", True))  # nothing typed while adding the app is kept
            self.step = "totp"
            self.show(PHASES["totp"],
                      "In Patriot go to Settings › Manage Login Info › Manage MFA and add "
                      "Authenticator App (TOTP).\n\nWhen the QR code is on the screen, scan it with "
                      "the authenticator app on your phone (your backup), then click the button "
                      "below. Don't type a code into Patriot yet.",
                      "The QR code is showing")
        elif s == "totp":
            self.btn.config(state="disabled")
            self.status.config(text="Reading the QR code…")
            self.robot.cmds.put(("qr", None))
        elif s == "confirm":
            self.robot.cmds.put(("phase", "resignin"))
            self.robot.cmds.put(("pause", False))
            self.step = "resignin"
            self.show(PHASES["resignin"],
                      "Now sign out of Patriot and sign back in as the robot user. When Patriot asks "
                      "how to verify, choose Authenticator App and type the code shown above.\n\n"
                      "This shows the robot exactly how to sign in. The code you type is not "
                      "recorded.\n\nClick the button once you're signed in.",
                      "I'm signed in again")
        elif s == "resignin":
            self.robot.cmds.put(("phase", "reports"))
            self.step = "reports"
            self.show(PHASES["reports"],
                      "Download each report the robot should fetch every day, one after another, "
                      "as a spreadsheet (CSV or Excel) when Patriot offers it:\n"
                      "  • time cards / hours worked\n  • PTO balances and time-off requests\n"
                      "  • payroll register / payroll details\n  • employee list\n\n"
                      "Pick the date range you'd want (for example the current pay period). "
                      "Click the button when you've downloaded them all.",
                      "I've downloaded every report")
        elif s == "reports":
            if self.counts["files"] == 0 and not messagebox.askyesno(
                    "No reports yet", "No downloads were seen. Finish anyway?"):
                return
            self.btn.config(state="disabled")
            self.status.config(text="Saving…")
            self.robot.cmds.put(("finish", None))
        elif s == "done":
            self.root.destroy()

    def finish_now(self):
        self.later.pack_forget()
        self.btn.config(state="disabled")
        self.status.config(text="Saving…")
        self.robot.cmds.put(("finish", None))

    def toggle_key(self):
        self.shown = not self.shown
        self.render_key()

    def render_key(self):
        if self.secret:
            self.key.config(text=self.secret if self.shown else "•" * 16)

    def copy_key(self):
        if self.secret:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.secret)
            self.status.config(text="Key copied. Paste it into the Patriot Sync app's "
                                    "Configuration tab (TOTP secret).")

    def ask_key(self):
        win = tk.Toplevel(self.root)
        win.title("Enter the key")
        win.attributes("-topmost", True)
        ttk.Label(win, padding=10, wraplength=380,
                  text="I couldn't read the QR code. In Patriot, click the link to enter the key "
                       "manually (e.g. \"Can't scan?\") and paste or type that key here.").pack()
        entry = ttk.Entry(win, show="•", width=40)
        entry.pack(padx=10)
        entry.focus()

        def ok():
            key = re.sub(r"\s+", "", entry.get()).upper()
            win.destroy()
            if key:
                self.got_secret(key)
            else:
                self.btn.config(state="normal")

        ttk.Button(win, text="OK", command=ok).pack(pady=10)

    def got_secret(self, secret):
        import pyotp

        try:
            pyotp.TOTP(secret).now()
        except Exception:  # noqa: BLE001
            messagebox.showerror("Not a key", "That doesn't look like an authenticator key.")
            self.btn.config(state="normal")
            return
        self.secret = secret
        saved = save_key(secret)
        self.render_key()
        self.code_box.pack(anchor="w", before=self.status)
        self.later.pack(side="right", padx=8)
        self.step = "confirm"
        self.status.config(text="")
        self.show("Type this code into Patriot",
                  "Type the code below into Patriot to finish adding the authenticator.\n\n"
                  + ("The key is saved in Windows Credential Manager on this PC, so you don't need "
                     "to copy it now. When the Pi app is ready, run this setup with --show-key to "
                     "copy it from there." if saved else
                     "Couldn't save the key in Windows Credential Manager. Click Copy key and keep "
                     "it in a private note until the Pi app is ready."),
                  "Patriot accepted the code")
        self.tick()

    def tick(self):
        import pyotp

        if self.secret and self.root.winfo_exists():
            totp = pyotp.TOTP(self.secret)
            self.code.config(text=totp.now())
            self.code_left.config(text=f"changes in {30 - int(time.time()) % 30} s")
            self.root.after(500, self.tick)

    # ---- events from the browser thread ----
    def poll(self):
        try:
            while True:
                kind, arg = self.events.get_nowait()
                if kind == "ready":
                    self.step = "signin"
                    self.show(PHASES["signin"],
                              "In the browser, click LOGIN and sign in as the robot user. When "
                              "Patriot asks for a code, use the email option (the shared mailbox).\n\n"
                              "Your password and codes are never recorded.\n\nClick the button once "
                              "you see Patriot's home page.",
                              "I'm signed in")
                elif kind == "count":
                    self.counts["steps"] = arg
                elif kind == "download":
                    self.counts["files"] += 1
                elif kind == "qr":
                    if arg:
                        self.got_secret(arg)
                    else:
                        self.ask_key()
                elif kind == "qr_error":
                    self.status.config(text=f"QR reader problem: {arg}")
                    self.ask_key()
                elif kind == "finished":
                    self.step = "done"
                    self.later.pack_forget()
                    self.code_box.pack_forget()
                    self.secret = None
                    self.show("All done", f"Saved to:\n{arg}\n\nTell Claude it's finished. The "
                                          "reports folder contains payroll data; keep it on this "
                                          "PC.", "Close")
                    self.status.config(text="")
                if self.step in ("signin", "resignin", "reports"):
                    self.status.config(text=f"{self.counts['steps']} steps recorded · "
                                            f"{self.counts['files']} reports saved")
        except queue.Empty:
            pass
        if self.step != "done" and not self.robot.is_alive() and self.step != "wait":
            self.show("The browser closed", "Start the setup again.", "Close")
            self.step = "done"
        self.root.after(200, self.poll)

    def run(self):
        self.robot.start()
        self.poll()
        self.root.mainloop()


def save_key(secret: str) -> bool:
    try:
        import keyring

        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, secret)
        return keyring.get_password(KEYRING_SERVICE, KEYRING_USER) == secret
    except Exception:  # noqa: BLE001 - the window falls back to "copy it now"
        return False


def show_key():
    """Small window with the saved key (hidden until asked) and the current code. No browser."""
    import keyring
    import pyotp

    secret = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
    root = tk.Tk()
    root.title("Patriot robot key")
    root.attributes("-topmost", True)
    f = ttk.Frame(root, padding=14)
    f.pack()
    if not secret:
        ttk.Label(f, text="No key saved on this PC. Run the setup and add the authenticator again.",
                  wraplength=360).pack()
        root.mainloop()
        return
    code = ttk.Label(f, font=("Consolas", 30, "bold"))
    code.pack(anchor="w")
    left = ttk.Label(f)
    left.pack(anchor="w")
    key = ttk.Label(f, text="•" * 16, font=("Consolas", 11))
    key.pack(anchor="w", pady=(8, 0))
    state = {"shown": False}

    def toggle():
        state["shown"] = not state["shown"]
        key.config(text=secret if state["shown"] else "•" * 16)

    def copy():
        root.clipboard_clear()
        root.clipboard_append(secret)
        msg.config(text="Copied. Paste it into the Patriot Sync app's Configuration tab.")

    row = ttk.Frame(f)
    row.pack(anchor="w", pady=6)
    ttk.Button(row, text="Show / hide key", command=toggle).pack(side="left")
    ttk.Button(row, text="Copy key", command=copy).pack(side="left", padx=6)
    msg = ttk.Label(f, foreground="#555")
    msg.pack(anchor="w")

    def tick():
        code.config(text=pyotp.TOTP(secret).now())
        left.config(text=f"changes in {30 - int(time.time()) % 30} s")
        root.after(500, tick)

    tick()
    root.mainloop()


if __name__ == "__main__":
    import sys

    show_key() if "--show-key" in sys.argv else Window().run()
