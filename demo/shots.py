import os, sys, tkinter, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["FLKIT_HOME"] = r"C:\demo"
import flkit as F
from PIL import ImageGrab
import ctypes
orig = tkinter.Tk.mainloop
def grab(win, name):
    win.update(); time.sleep(.6); win.update()
    class R(ctypes.Structure): _fields_ = [(c, ctypes.c_long) for c in "ltrb"]
    r = R(); h = ctypes.windll.user32.GetParent(win.winfo_id())
    ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r))
    ImageGrab.grab((r.l, r.t, r.r, r.b), all_screens=True).save(rf"C:\demo\{name}.png"); print(name, r.l, r.t, r.r, r.b)
def ml(self):
    a = F.run_gui.app
    self.geometry("1280x800+20+20"); self.attributes("-topmost", True)
    def wait(n=0):
        if getattr(a, "_scanning", False) and n < 200: return self.after(100, lambda: wait(n + 1))
        self.after(500, go)
    def go():
        a.nb.select(0); grab(self, "app_stats"); a.nb.select(1); grab(self, "app_projects")
        a.nb.select(3); a.ktv.focus(""); grab(self, "app_menus")
        names = list(a.pv_combo["values"]); a.pv_folder.set([n for n in names if "Dynamics" in n and "/" not in n][0]); a.draw_preview(); grab(self, "app_menus2")
        self.destroy()
    self.after(500, wait); orig(self)
tkinter.Tk.mainloop = ml
F.run_gui()
