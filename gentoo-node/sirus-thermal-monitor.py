#!/usr/bin/env python3
"""SirusSofts graphical, read-only Linux hardware monitor (Tk, no root)."""
import argparse
import csv
import json
import math
import os
import queue
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

GIB = 1024 ** 3
PCI_RE = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$")
# PCI device IDs are shared across several retail GPU models. Prefer verified
# subsystem IDs for this SirusSofts machine, with honest generic fallbacks.
GPU_NAMES = {
    ("0x1002", "0x67b1", "0x1462", "0x2015"): "AMD Radeon R9 390",
    ("0x1002", "0x67df", "0x1da2", "0xe387"): "AMD Radeon RX 590",
}
GPU_FALLBACK = {
    "0x67b1": "AMD Radeon R9 290 / 390",
    "0x67df": "AMD Radeon RX 470–590 series",
}
SENSOR_NAMES = {
    "k10temp": "AMD processor", "coretemp": "Intel processor",
    "nct6798": "Motherboard monitoring", "nct6775": "Motherboard monitoring",
    "nct6798d": "Motherboard monitoring", "it87": "Motherboard monitoring",
    "r8169": "Realtek Ethernet", "nvme": "NVMe SSD",
    "acpitz": "ACPI thermal zone", "amdgpu": "AMD graphics",
}

def read(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""

def number(path, scale=1):
    try:
        value = float(read(path)) / scale
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None

def first(*values):
    return next((v for v in values if v is not None), None)

def metric(label, value, unit, maximum=None):
    return {"label": label, "value": value, "unit": unit, "max": maximum}

def device(key, name, kind, subtitle="", state=""):
    return {"id": key, "name": name, "kind": kind, "subtitle": subtitle,
            "state": state, "metrics": {}}

def add(dev, key, label, value, unit, maximum=None):
    dev["metrics"][key] = metric(label, value, unit, maximum)

def pretty_label(name, fallback):
    if name:
        return name.replace("_", " ")
    match = re.match(r"(temp|fan|power|in)(\d+)", fallback)
    if not match:
        return fallback
    return {"temp":"Temperature", "fan":"Fan", "power":"Power",
            "in":"Voltage"}[match[1]] + " " + match[2]

def pci_address(path):
    try:
        return next((p for p in reversed(path.resolve().parts)
                     if PCI_RE.fullmatch(p)), "")
    except (OSError, RuntimeError):
        return ""

class Sampler:
    def __init__(self, sysroot=Path("/sys"), procroot=Path("/proc")):
        self.sys = Path(sysroot)
        self.proc = Path(procroot)
        self.previous_cpu = None

    def cpu_load(self):
        try:
            values = [int(v) for v in read(self.proc/"stat").splitlines()[0].split()[1:9]]
            total, idle = sum(values), values[3]+values[4]
        except (ValueError, IndexError):
            return None
        prev, self.previous_cpu = self.previous_cpu, (total, idle)
        if prev is None or total <= prev[0]:
            return None
        return max(0, min(100, 100*(1-(idle-prev[1])/(total-prev[0]))))

    def scan(self):
        devices = []
        cpuinfo = read(self.proc/"cpuinfo")
        model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
        cpu_name = model[1].strip() if model else "System processor"
        cpu_name = re.sub(r"\s+\d+-Core Processor$", "", cpu_name)
        cpu = device("cpu", cpu_name, "cpu", "Processor")
        add(cpu, "load", "CPU utilization", self.cpu_load(), "%", 100)
        add(cpu, "temperature", "CPU temperature", None, "°C")
        devices.append(cpu)
        boardname = read(self.sys/"class/dmi/id/board_name") or "Motherboard"
        boardvendor = read(self.sys/"class/dmi/id/board_vendor")
        if boardvendor and boardvendor.lower() not in boardname.lower():
            boardname = boardvendor + " " + boardname
        board = device("board", boardname, "board", "Cooling and motherboard sensors")

        mem = {}
        for line in read(self.proc/"meminfo").splitlines():
            try:
                key, val = line.split(":",1)
                mem[key] = int(val.split()[0])*1024
            except (ValueError, IndexError):
                continue
        memory = device("memory", "System memory", "memory", "RAM and swap")
        for key, label, total, free in (
            ("ram", "RAM usage", mem.get("MemTotal"), mem.get("MemAvailable")),
            ("swap", "Swap usage", mem.get("SwapTotal"), mem.get("SwapFree")),
        ):
            used = max(0,total-free)/GIB if total is not None and free is not None else None
            add(memory,key,label,used,"GiB",total/GIB if total is not None else None)

        gpus = {}
        for p in sorted((self.sys/"class/drm").glob("card*")):
            if not re.fullmatch(r"card\d+",p.name):
                continue
            d = p/"device"
            ident = tuple(read(d/f) for f in ("vendor","device","subsystem_vendor","subsystem_device"))
            if not ident[0]:
                continue
            addr = pci_address(d) or p.name
            if addr in gpus:
                continue
            name = GPU_NAMES.get(ident)
            if not name:
                name = GPU_FALLBACK.get(ident[1],"AMD Radeon graphics") if ident[0]=="0x1002" else "Graphics adapter "+ident[0]+":"+ident[1]
            state = read(d/"power/runtime_status")
            suspended = state in ("suspended","suspending")
            gpu = device("gpu:"+addr,name,"gpu","PCI "+addr,state)
            add(gpu,"temperature","GPU temperature",None,"°C")
            add(gpu,"load","GPU utilization",None if suspended else number(d/"gpu_busy_percent"),"%",100)
            add(gpu,"vram","VRAM usage",None if suspended else number(d/"mem_info_vram_used",GIB),"GiB",number(d/"mem_info_vram_total",GIB))
            add(gpu,"power","Board power",None,"W")
            add(gpu,"fan","On-card fan",None,"RPM")
            gpus[addr] = gpu
        devices.extend(gpus.values())

        other = {}
        for h in sorted((self.sys/"class/hwmon").glob("hwmon*")):
            name = read(h/"name") or h.name
            addr = pci_address(h/"device")
            if addr in gpus:
                dev = gpus[addr]
                if dev["state"] in ("suspended","suspending"):
                    continue  # don't wake it simply to obtain a reading
            elif name in ("k10temp","coretemp","zenpower"):
                dev = cpu
            elif name.startswith(("nct","it87","it86","w836","asusec","asus","gigabyte")):
                dev = board
            else:
                try:
                    stable = str((h/"device").resolve())
                except (OSError,RuntimeError):
                    stable = h.name
                key = "sensor:"+name+":"+stable
                title = SENSOR_NAMES.get(name)
                if not title:
                    title = "Realtek Ethernet" if name.startswith("r8169") else name.replace("_"," ").replace("-"," ").title()
                dev = other.setdefault(key,device(key,title,"sensor",addr or "Hardware sensors"))
            prefix = name+":"+str(h.resolve())
            for p in sorted(h.glob("temp*_input")):
                stem=p.name[:-6]
                value=number(p,1000)
                label=pretty_label(read(h/(stem+"_label")),stem)
                add(dev,prefix+":"+stem,label,value,"°C")
                if dev["kind"]=="gpu" and (dev["metrics"]["temperature"]["value"] is None or label.lower()=="edge"):
                    add(dev,"temperature","GPU temperature",value,"°C")
                elif dev["kind"]=="cpu" and (dev["metrics"]["temperature"]["value"] is None or label.lower() in ("tctl","package id 0")):
                    add(dev,"temperature","CPU temperature",value,"°C")
            for pattern,unit,scale in (("fan*_input","RPM",1),("power*_average","W",1000000),("power*_input","W",1000000)):
                for p in sorted(h.glob(pattern)):
                    stem=p.name.rsplit("_",1)[0]
                    value=number(p,scale)
                    label=pretty_label(read(h/(stem+"_label")),stem)
                    add(dev,prefix+":"+p.name,label,value,unit)
                    if dev["kind"]=="gpu" and unit=="RPM" and dev["metrics"]["fan"]["value"] is None:
                        add(dev,"fan","On-card fan",value,"RPM")
                    if dev["kind"]=="gpu" and unit=="W" and dev["metrics"]["power"]["value"] is None:
                        add(dev,"power","Board power",value,"W",number(h/(stem+"_cap"),1000000))
            if dev["kind"]=="gpu":
                for f,label in (("freq1_input","GPU clock"),("freq2_input","Memory clock")):
                    value=number(h/f,1000000)
                    if value is not None:
                        add(dev,f,label,value,"MHz")

        devices.append(memory)
        if board["metrics"]:
            devices.append(board)
        devices.extend(other.values())
        return devices

def fmt(value, unit):
    if value is None:
        return "N/A"
    digits = 0 if unit in ("RPM","MHz","%") else 1
    return f"{value:,.{digits}f} {unit}"

def fraction(value, maximum):
    if value is None or maximum is None or maximum <= 0:
        return 0
    return max(0,min(1,value/maximum))

def temperature_color(value,warn,critical):
    if value is None:
        return "#68798d"
    return "#ff627a" if value>=critical else "#ffbb59" if value>=warn else "#51d8af"

def self_test():
    # No GUI, elevated privileges or hardware writes required.
    import tempfile
    from unittest.mock import patch
    assert fraction(None,100)==0 and fraction(150,100)==1
    assert temperature_color(91,80,90)=="#ff627a"
    assert fmt(None,"°C")=="N/A"
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp); sysroot=base/"sys"; procroot=base/"proc"
        procroot.mkdir()
        def put(p,value):
            p.parent.mkdir(parents=True,exist_ok=True); p.write_text(str(value))
        put(procroot/"cpuinfo","model name : AMD Ryzen 7 5700X 8-Core Processor\n")
        put(procroot/"stat","cpu 100 0 100 800 0 0 0 0\n")
        put(procroot/"meminfo","MemTotal: 33554432 kB\nMemAvailable: 16777216 kB\n")
        gpu=sysroot/"devices/0000:03:00.0"
        for f,v in {"vendor":"0x1002","device":"0x67b1","subsystem_vendor":"0x1462",
                    "subsystem_device":"0x2015","power/runtime_status":"suspended",
                    "gpu_busy_percent":"99","mem_info_vram_total":8*GIB}.items():
            put(gpu/f,v)
        card=sysroot/"class/drm/card0"; card.mkdir(parents=True)
        (card/"device").symlink_to(gpu,target_is_directory=True)
        hw=sysroot/"class/hwmon/hwmon0"; hw.mkdir(parents=True)
        put(hw/"name","amdgpu"); put(hw/"temp1_input",90000)
        (hw/"device").symlink_to(gpu,target_is_directory=True)
        s=Sampler(sysroot,procroot)
        original=read
        def guarded(p):
            if p.resolve()==gpu/"gpu_busy_percent" or p.resolve()==hw/"temp1_input":
                raise AssertionError("Suspended device sensor accessed")
            return original(p)
        with patch(__name__+".read",side_effect=guarded):
            rows=s.scan()
        g=next(d for d in rows if d["kind"]=="gpu")
        assert g["name"]=="AMD Radeon R9 390"
        assert g["metrics"]["temperature"]["value"] is None
        assert g["metrics"]["load"]["value"] is None
        put(gpu/"power/runtime_status","active")
        put(procroot/"stat","cpu 150 0 150 900 0 0 0 0\n")
        rows=s.scan()
        assert rows[0]["name"]=="AMD Ryzen 7 5700X"
        assert rows[0]["metrics"]["load"]["value"]==50
        assert rows[1]["metrics"]["temperature"]["value"]==90
        assert rows[2]["metrics"]["ram"]["value"]==16
    print("PASS: CPU naming/load, GPU identity, suspended-device access guard, memory and gauge helpers")

BG="#101722"; CARD="#192435"; BORDER="#2c3b50"; TEXT="#e8f0fc"
MUTED="#a6b6ca"; TRACK="#304258"; BLUE="#61b6ff"; GREEN="#51d8af"
PURPLE="#a9a0ff"; AMBER="#ffbb59"

class Dashboard:
    def __init__(self,root,tk,ttk,filedialog,messagebox):
        self.root=root; self.tk=tk; self.dialog=filedialog; self.message=messagebox
        self.sampler=Sampler(); self.results=queue.Queue(maxsize=1)
        self.busy=False; self.paused=False; self.closed=False
        self.devices=[]; self.history=defaultdict(lambda:deque(maxlen=600))
        self.peaks={}; self.log=None; self.writer=None; self.last_alarm=0
        self.warn=tk.StringVar(value="80"); self.crit=tk.StringVar(value="90")
        self.interval=tk.StringVar(value="1"); self.status=tk.StringVar(value="Starting…")
        self.record=tk.StringVar(value="Not recording"); self.last_poll=0
        self.draw_pending=False; self.last_error=""; self.metric_count=0
        self.fitted=False; self.fit_signature=None; self.scroll_visible=False
        root.title("SirusSofts | Hardware Dashboard")
        root.configure(bg=BG)
        sw,sh=self.screen_limits()
        root.geometry(f"{min(1250,sw)}x{min(850,sh)}")
        root.minsize(min(800,sw),min(500,sh))
        style=ttk.Style(root); style.theme_use("clam")
        style.configure("TFrame",background=BG)
        style.configure("TLabel",background=BG,foreground=TEXT)
        style.configure("TButton",background=CARD,foreground=TEXT,padding=6)
        style.map("TButton",background=[("active",TRACK)])
        style.configure("TEntry",fieldbackground=CARD,foreground=TEXT,insertcolor=TEXT)
        header=ttk.Frame(root,padding=(20,15)); header.pack(fill="x")
        tk.Label(header,text="SIRUSSOFTS",bg=BG,fg=BLUE,font=("Sans",11,"bold")).pack(anchor="w")
        row=ttk.Frame(header); row.pack(fill="x")
        tk.Label(row,text="Hardware dashboard",bg=BG,fg=TEXT,font=("Sans",24,"bold")).pack(side="left")
        ttk.Label(row,textvariable=self.status).pack(side="right")
        controls=ttk.Frame(root,padding=(20,0,20,10)); controls.pack(fill="x")
        for label,var in (("Warn °C",self.warn),("Critical °C",self.crit),("Refresh (s)",self.interval)):
            ttk.Label(controls,text=label).pack(side="left",padx=(0,5))
            ttk.Entry(controls,textvariable=var,width=5).pack(side="left",padx=(0,12))
        self.pause_button=ttk.Button(controls,text="Pause",command=self.toggle); self.pause_button.pack(side="left")
        ttk.Button(controls,text="Reset peaks",command=self.reset_peaks).pack(side="left",padx=6)
        self.body=ttk.Frame(root); self.body.pack(fill="both",expand=True)
        self.body.columnconfigure(0,weight=1); self.body.rowconfigure(0,weight=1)
        self.canvas=tk.Canvas(self.body,bg=BG,highlightthickness=0)
        self.scroll=ttk.Scrollbar(self.body,orient="vertical",command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.grid(row=0,column=0,sticky="nsew")
        self.body.bind("<Configure>",lambda e:self.schedule_draw())
        self.canvas.bind("<Configure>",lambda e:self.schedule_draw())
        self.canvas.bind("<Button-4>",lambda e:self.wheel(-3))
        self.canvas.bind("<Button-5>",lambda e:self.wheel(3))
        self.canvas.bind("<MouseWheel>",lambda e:self.wheel(-int(e.delta/120) or (-1 if e.delta>0 else 1)))
        footer=ttk.Frame(root,padding=(20,10)); footer.pack(fill="x")
        ttk.Button(footer,text="Record CSV",command=self.start_log).pack(side="left")
        ttk.Button(footer,text="Stop recording",command=self.stop_log).pack(side="left",padx=6)
        ttk.Label(footer,textvariable=self.record).pack(side="left",padx=6)
        ttk.Label(footer,text="Read-only • No clock, voltage or fan changes").pack(side="right")
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.bind("<F11>",self.toggle_fullscreen)
        root.bind("<Escape>",self.leave_fullscreen)
        self.tick()

    def screen_limits(self):
        # Tk's window-manager maximum may already exclude decorations.
        # Keep a little extra space for KDE's panel and title bar.
        mw,mh=self.root.maxsize()
        return (max(1,min(mw,self.root.winfo_screenwidth()-32)),
                max(1,min(mh,self.root.winfo_screenheight()-80)))

    def expanded(self):
        if self.root.state()=="zoomed":
            return True
        for attr in ("-fullscreen","-zoomed"):
            try:
                if self.root.tk.getboolean(self.root.attributes(attr)):
                    return True
            except self.tk.TclError:
                pass
        return False

    def toggle_fullscreen(self,event=None):
        self.root.attributes("-fullscreen",not self.root.tk.getboolean(self.root.attributes("-fullscreen")))

    def leave_fullscreen(self,event=None):
        self.root.attributes("-fullscreen",False)

    def wheel(self,units):
        if self.scroll_visible:
            self.canvas.yview_scroll(units,"units")

    def set_scroll(self,visible):
        if visible==self.scroll_visible:
            return
        self.scroll_visible=visible
        if visible:
            self.scroll.grid(row=0,column=1,sticky="ns")
        else:
            self.scroll.grid_remove()
            self.canvas.yview_moveto(0)

    def layout(self,width):
        pad,gap=18,14
        cols=max(1,min(3,(width-2*pad+gap)//(330+gap)))
        w=(width-2*pad-gap*(cols-1))/cols
        groups=[self.devices[i:i+cols] for i in range(0,len(self.devices),cols)]
        heights=[max(self.panel_height(d) for d in group) for group in groups]
        total=2*pad+sum(heights)+gap*max(0,len(groups)-1)
        return cols,w,groups,heights,total

    def fit_window(self):
        if not self.devices or self.expanded() or self.body.winfo_height()<=1:
            return
        sw,sh=self.screen_limits()
        current_w=self.root.winfo_width()
        width=min(sw,1250 if not self.fitted else max(800,current_w))
        # On wider displays prefer the current three-column arrangement.
        cols,_,_,_,content=self.layout(width)
        chrome=max(0,self.root.winfo_height()-self.body.winfo_height())
        height=min(sh,content+chrome)
        # Re-evaluate when hardware wakes or additional sensors appear.
        signature=(width,content,chrome,sw,sh)
        if signature!=self.fit_signature:
            self.fit_signature=signature
            # Keep all panels visible in normal mode when screen space allows.
            minw=min(sw,36+cols*330+(cols-1)*14)
            self.root.minsize(minw,min(sh,max(400,height)))
            target_h=height if not self.fitted else min(sh,max(height,self.root.winfo_height()))
            self.fitted=True
            if (width,target_h)!=(current_w,self.root.winfo_height()):
                self.root.geometry(f"{width}x{target_h}")

    def settings(self):
        try:
            w,c,i=float(self.warn.get()),float(self.crit.get()),float(self.interval.get())
            if not all(math.isfinite(x) for x in (w,c,i)) or not 0<w<c<150:
                raise ValueError
            return w,c,max(.5,min(60,i))
        except ValueError:
            return 80,90,1

    def toggle(self):
        self.paused=not self.paused
        self.pause_button.configure(text="Resume" if self.paused else "Pause")
        if self.paused:
            self.status.set("Paused • no live alerts")
        else:
            self.last_poll=0

    def reset_peaks(self):
        self.peaks.clear()
        self.schedule_draw()

    def start_log(self):
        if self.log:
            return
        path=self.dialog.asksaveasfilename(defaultextension=".csv",initialfile="thermal-"+datetime.now().strftime("%Y%m%d-%H%M%S")+".csv",filetypes=[("CSV","*.csv")])
        if not path:
            return
        try:
            self.log=open(path,"w",newline="",encoding="utf-8")
            self.writer=csv.writer(self.log)
            self.writer.writerow(["timestamp","device","sensor","value","unit","status"])
            self.record.set("Recording: "+Path(path).name)
        except OSError as exc:
            self.stop_log(); self.message.showerror("Recording failed",str(exc))

    def stop_log(self):
        if self.log:
            try:
                self.log.close()
            except OSError:
                pass
        self.log=None; self.writer=None; self.record.set("Not recording")

    def close(self):
        self.closed=True; self.stop_log(); self.root.destroy()

    def sample_worker(self):
        try:
            self.results.put((self.sampler.scan(),""))
        except Exception as exc:
            self.results.put((None,str(exc)))

    def tick(self):
        if self.closed:
            return
        warn,critical,interval=self.settings()
        now=time.monotonic()
        try:
            data,error=self.results.get_nowait()
            self.busy=False
            if not self.paused:
                if data is None:
                    self.last_error=error; self.devices=[]
                    self.status.set("Sensor read failed: "+error[:90])
                    self.schedule_draw()
                else:
                    self.last_error=""
                    self.accept(data,warn,critical)
        except queue.Empty:
            pass
        if not self.paused and not self.busy and now-self.last_poll>=interval:
            self.last_poll=now; self.busy=True
            threading.Thread(target=self.sample_worker,daemon=True).start()
        if self.busy and not self.paused and now-self.last_poll>10:
            self.status.set("Waiting for hardware sensors • last readings may be stale")
        self.root.after(150,self.tick)

    def accept(self,data,warn,critical):
        self.devices=data; now=time.monotonic(); temperatures=[]
        self.metric_count=0
        try:
            for dev in data:
                for key,m in dev["metrics"].items():
                    val=m["value"]; ident=(dev["id"],key)
                    self.history[ident].append((now,val))
                    if val is not None:
                        self.metric_count+=1
                        self.peaks[ident]=max(val,self.peaks.get(ident,val))
                        if m["unit"]=="°C":
                            temperatures.append(val)
                    if self.writer:
                        self.writer.writerow([datetime.now().isoformat(timespec="seconds"),dev["name"],m["label"],"" if val is None else val,m["unit"],"unavailable" if val is None else "live"])
            if self.log:
                self.log.flush()
        except OSError as exc:
            self.stop_log(); self.message.showerror("Recording failed",str(exc))
        highest=max(temperatures,default=None)
        status="CRITICAL" if highest is not None and highest>=critical else "WARNING" if highest is not None and highest>=warn else "Monitoring"
        self.status.set(f"{status}  •  {len(data)} devices  •  {datetime.now():%H:%M:%S}")
        if status=="CRITICAL" and now-self.last_alarm>=30:
            self.root.bell(); self.last_alarm=now
        self.schedule_draw()

    def schedule_draw(self):
        if not self.draw_pending:
            self.draw_pending=True
            self.root.after_idle(self.draw)

    def text(self,x,y,text,fill=TEXT,size=11,bold=False,anchor="nw",width=0):
        return self.canvas.create_text(x,y,text=text,fill=fill,font=("Sans",size,"bold" if bold else "normal"),anchor=anchor,width=width)

    def bar(self,x,y,w,m,color=BLUE):
        v,maximum=m["value"],m["max"]
        self.text(x,y,m["label"],MUTED,10)
        label=fmt(v,m["unit"])
        if maximum is not None and m["unit"]=="GiB" and v is not None:
            label=f"{v:.1f} / {maximum:.1f} {m['unit']}"
        self.text(x+w,y,label,TEXT,10,True,"ne")
        self.canvas.create_rectangle(x,y+24,x+w,y+32,fill=TRACK,outline="")
        f=fraction(v,maximum)
        if f:
            self.canvas.create_rectangle(x,y+24,x+w*f,y+32,fill=color,outline="")

    def gauge(self,x,y,w,h,value,warn,critical,unit="°C",maximum=110):
        c=self.canvas; cx=x+w/2; cy=y+h/2+4
        radius=min(w/2-9,h/2-9)
        box=(cx-radius,cy-radius,cx+radius,cy+radius)
        c.create_arc(*box,start=225,extent=-270,style="arc",outline=TRACK,width=10)
        color=temperature_color(value,warn,critical) if unit=="°C" else BLUE
        if value is not None and value>0:
            c.create_arc(*box,start=225,extent=-270*fraction(value,maximum),style="arc",outline=color,width=10)
        self.text(cx,cy-5,"—" if value is None else f"{value:.0f}",color,28,True,"center")
        self.text(cx,cy+22,unit if value is not None else "Unavailable",MUTED,10,False,"center")

    def graph(self,x,y,w,h,ident,warn,critical):
        c=self.canvas; c.create_rectangle(x,y,x+w,y+h,fill=BG,outline="")
        for temp in (30,60,90):
            line=y+h-h*temp/110
            c.create_line(x,line,x+w,line,fill=TRACK,dash=(2,4))
        for temp,color in ((warn,AMBER),(critical,"#ff627a")):
            line=y+h-h*fraction(temp,110)
            c.create_line(x,line,x+w,line,fill=color,dash=(3,6))
        points=self.history.get(ident,())
        end=time.monotonic(); start=end-120; coords=[]
        def flush():
            if len(coords)>=4:
                c.create_line(*coords,fill=BLUE,width=2)
            elif len(coords)==2:
                c.create_oval(coords[0]-2,coords[1]-2,coords[0]+2,coords[1]+2,fill=BLUE,outline="")
            coords.clear()
        previous=None
        for t,v in points:
            if t<start:
                continue
            if v is None or (previous is not None and t-previous>max(3,self.settings()[2]*2.5)):
                flush()
            if v is not None:
                coords.extend((x+w*(t-start)/120,y+h*(1-fraction(v,110))))
            previous=t
        flush()
        self.text(x,y+h+5,"−120 s",MUTED,9)
        self.text(x+w,y+h+5,"Now",MUTED,9,False,"ne")

    def extras(self,dev):
        kind=dev["kind"]
        return [a for k,a in dev["metrics"].items()
                if k not in ("temperature","load","vram","power","fan")
                and a["label"].lower() not in ("edge","tctl","package id 0")
                and not (kind=="gpu" and a["unit"] in ("RPM","W"))]

    def panel_height(self,dev):
        if dev["kind"] in ("cpu","gpu"):
            start=376 if dev["kind"]=="gpu" else 276
            return max(396,start+25*len(self.extras(dev))+12)
        if dev["kind"]=="memory":
            return 198
        return max(180,86+58*len(dev["metrics"]))

    def panel(self,x,y,w,h,dev,warn,critical):
        c=self.canvas; m=dev["metrics"]; kind=dev["kind"]
        c.create_rectangle(x,y,x+w,y+h,fill=CARD,outline=BORDER,width=1)
        self.text(x+16,y+14,dev["name"],TEXT,14,True,width=w-32)
        state=dev["state"]
        subtitle=dev["subtitle"]+(" • "+state.capitalize() if state else "")
        self.text(x+16,y+52,subtitle,MUTED,10,width=w-32)
        if kind in ("cpu","gpu"):
            temp=m["temperature"]["value"]; ident=(dev["id"],"temperature")
            self.gauge(x+14,y+78,w*.43,125,temp,warn,critical)
            gx=x+w*.46; gw=x+w-16-gx
            self.text(gx,y+88,"TEMPERATURE HISTORY",MUTED,9,True)
            self.graph(gx,y+110,gw,65,ident,warn,critical)
            peak=self.peaks.get(ident)
            self.text(gx,y+197,"Peak: "+fmt(peak,"°C"),MUTED,10)
            self.bar(x+16,y+226,w-32,m["load"],BLUE)
            if kind=="gpu":
                self.bar(x+16,y+276,w-32,m["vram"],PURPLE)
                self.text(x+16,y+324,"Power",MUTED,10)
                self.text(x+16,y+344,fmt(m["power"]["value"],"W"),TEXT,15,True)
                self.text(x+w-16,y+324,"On-card fan",MUTED,10,False,"ne")
                self.text(x+w-16,y+344,fmt(m["fan"]["value"],"RPM"),TEXT,15,True,"ne")
            extras=self.extras(dev)
            offset=376 if kind=="gpu" else 276
            for a in extras:
                if y+offset+19>y+h-5:
                    break
                self.text(x+16,y+offset,a["label"],MUTED,10,width=w*.55)
                self.text(x+w-16,y+offset,fmt(a["value"],a["unit"]),TEXT,10,True,"ne")
                offset+=25
        else:
            offset=82
            for a in m.values():
                unit=a["unit"]; value=a["value"]
                if unit=="°C":
                    a={**a,"max":110}
                    color=temperature_color(value,warn,critical)
                elif unit=="RPM":
                    # Fixed illustrative scale; no assumption about rated fan speed.
                    a={**a,"max":max(3000,value or 0)}
                    color=GREEN
                else:
                    color=PURPLE if a["label"].startswith("Swap") else BLUE
                self.bar(x+16,y+offset,w-32,a,color)
                offset+=58

    def draw(self):
        self.draw_pending=False; c=self.canvas; c.delete("all")
        pad,gap=18,14
        warn,critical,_=self.settings()
        if not self.devices:
            self.set_scroll(False)
            self.text(pad,pad,"Waiting for hardware readings…" if not self.last_error else "Hardware sampling unavailable",MUTED,14)
            c.configure(scrollregion=(0,0,c.winfo_width(),c.winfo_height()))
            return
        self.fit_window()
        # Measure the full body before reserving scrollbar width. This avoids
        # show/hide oscillation when the bar would change the column count.
        full_width=max(300,self.body.winfo_width())
        viewport=max(1,self.body.winfo_height())
        _,_,_,_,natural_height=self.layout(full_width)
        need_scroll=natural_height>viewport+1
        self.set_scroll(need_scroll)
        width=full_width-(self.scroll.winfo_reqwidth() if need_scroll else 0)
        _,w,groups,heights,total=self.layout(max(300,width))
        y=pad
        for group,h in zip(groups,heights):
            for j,dev in enumerate(group):
                self.panel(pad+j*(w+gap),y,w,h,dev,warn,critical)
            y+=h+gap
        c.configure(scrollregion=(0,0,width,max(total,viewport)))
        if not need_scroll:
            c.yview_moveto(0)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test",action="store_true",help="Run offline tests and print current sensor snapshot")
    args=parser.parse_args()
    if args.self_test:
        self_test()
        print(json.dumps(Sampler().scan(),ensure_ascii=False,indent=2))
        return
    if os.geteuid()==0:
        parser.exit(1,"Run as your regular desktop user, not root.\n")
    try:
        import tkinter as tk
        from tkinter import ttk,filedialog,messagebox
    except ImportError:
        parser.exit(1,"Tk support missing. Gentoo: enable dev-lang/python tk and rebuild Python. Ubuntu: install python3-tk.\n")
    root=tk.Tk()
    Dashboard(root,tk,ttk,filedialog,messagebox)
    root.mainloop()

if __name__=="__main__":
    main()
