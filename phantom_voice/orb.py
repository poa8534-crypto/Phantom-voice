"""The little window: a glowing orb that shows whether it is waiting, listening, thinking or speaking."""
import time

COLORS = {"wait": "#2a2748", "listen": "#4aa8ff", "think": "#ffb454", "speak": "#9d8cff"}
HIDE_AFTER = 2.5  # seconds back in "wait" before the window goes away


class NoOrb:
    def show(self, state, caption=""): pass
    def pulse(self, level): pass
    def sources(self, urls): pass
    def quit(self): self.done = True
    done = False

    def run(self, tick):
        while not self.done:
            tick()
            time.sleep(0.03)


class Orb:
    W, H = 320, 250

    def __init__(self) -> None:
        import tkinter as tk
        self.tk = tk
        self.root = tk.Tk()
        self.root.title("Phantom Voice")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#0b0a1c")
        self.canvas = tk.Canvas(self.root, width=self.W, height=170, bg="#0b0a1c", highlightthickness=0)
        self.canvas.pack()
        self.caption = tk.Label(self.root, text="", fg="#d9d4ff", bg="#0b0a1c", wraplength=self.W - 24, font=("Sans", 11))
        self.caption.pack(fill="x", padx=12)
        self.links = tk.Label(self.root, text="", fg="#8a85b8", bg="#0b0a1c", wraplength=self.W - 24, font=("Sans", 8), justify="left")
        self.links.pack(fill="x", padx=12, pady=(2, 8))
        self.state, self.level, self.visible, self.wait_since = "wait", 0.0, False, time.monotonic()
        self.root.withdraw()
        self.root.bind("<Button-1>", lambda e: self.root.withdraw())
        self.disc = self.glow = None
        self.phase = 0.0

    def show(self, state, caption=""):
        self.state = state
        if state == "wait":
            self.wait_since = time.monotonic()
        else:
            if not self.visible:
                x = (self.root.winfo_screenwidth() - self.W) // 2
                y = self.root.winfo_screenheight() - self.H - 70
                self.root.geometry(f"{self.W}x{self.H}+{x}+{y}")
                self.root.deiconify()
                self.root.lift()
                self.visible = True
            if state == "listen" and not caption:
                self.links.config(text="")
        if caption:
            self.caption.config(text=caption[:140])
        elif state == "listen":
            self.caption.config(text="Listening...")

    def pulse(self, level):
        self.level = max(self.level * 0.6, min(1.0, level * 2.2))

    def sources(self, urls):
        self.links.config(text="\n".join(urls[:4]))

    def quit(self):
        self.root.quit()

    def draw(self):
        c, color = self.canvas, COLORS.get(self.state, "#2a2748")
        self.phase += 0.12
        breathe = 4 * (1 + __import__("math").sin(self.phase)) if self.state in ("think", "wait") else 0
        r = 34 + 26 * self.level + breathe
        cx, cy = self.W / 2, 85
        c.delete("all")
        for k, a in ((2.2, "#15122e"), (1.7, "#1d1940"), (1.35, "#2a2360")):
            if self.state != "wait":
                g = min(r * k, 82)  # never past the window's edge
                c.create_oval(cx - g, cy - g, cx + g, cy + g, fill=a, outline="")
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
        self.level *= 0.88

    def run(self, tick):
        def loop():
            tick()
            if self.visible:
                self.draw()
                if self.state == "wait" and time.monotonic() - self.wait_since > HIDE_AFTER:
                    self.root.withdraw()
                    self.visible = False
            self.root.after(33, loop)
        self.root.after(33, loop)
        self.root.mainloop()
