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
        hd = a.ktv.winfo_rootx(); print("scale", a.scale, "status:", a.status.get())
        from unittest import mock
        with mock.patch("tkinter.messagebox.askyesno", return_value=True), mock.patch("tkinter.messagebox.showerror", side_effect=lambda *x, **k: print("ERR", x)):
            a.apply(); print("apply:", a.status.get()); 
            fh = open(next(os.path.join(d, f) for d, _, fs in os.walk(os.path.join(a.cfg["db"], "Effects")) for f in fs if f.endswith(".fst")), "rb")
            before = sorted(os.path.join(d, f) for d, _, fs in os.walk(a.cfg["db"]) for f in fs)
            a.apply(); after = sorted(os.path.join(d, f) for d, _, fs in os.walk(a.cfg["db"]) for f in fs)
            print("apply while a menu file is open -> menus intact:", before == after, len(after)); fh.close()
        self.destroy()
    self.after(500, wait); orig(self)
tkinter.Tk.mainloop = ml
F.run_gui()
