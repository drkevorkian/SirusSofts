#!/usr/bin/env python3
"""Read-only Linux thermal dashboard; launch as a normal desktop user."""
import os, sys, subprocess, shutil, time, csv, json, re
from pathlib import Path
from collections import deque
from datetime import datetime

def bootstrap():
    if os.geteuid() == 0:
        sys.exit('Run as your normal desktop user, not root.')
    try:
        import tkinter
        return
    except ImportError:
        if Path('/etc/gentoo-release').exists():
            sys.exit('Gentoo: enable the tk USE flag for dev-lang/python and rebuild Python, then launch again.')
        if not shutil.which('apt-get'):
            sys.exit('Install Python Tk support for your distribution.')
        print('Installing graphical dependencies (sudo password may be requested)...', flush=True)
        subprocess.run(['sudo','apt-get','update'],check=True)
        subprocess.run(['sudo','apt-get','install','-y','--no-remove','python3-tk'],check=True)
        os.execv('/usr/bin/python3',['/usr/bin/python3',*sys.argv])

def read(p):
    try: return p.read_text().strip()
    except OSError: return ''

def number(p, scale=1):
    try: return float(read(p))/scale
    except ValueError: return None

def scan():
    rows={}
    for h in sorted(Path('/sys/class/hwmon').glob('hwmon*')):
        name=read(h/'name') or h.name
        dev=(h/'device').resolve()
        addr=next((x for x in reversed(dev.parts) if re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]',x)), '')
        ident=f'{name} {addr or dev.name}'
        for pattern,unit,scale in [('temp*_input','°C',1000),('fan*_input','RPM',1),('power*_average','W',1000000)]:
            for p in sorted(h.glob(pattern)):
                stem=p.name.rsplit('_',1)[0]; val=number(p,scale)
                if val is not None: rows[f'{ident} / {read(h/(stem+"_label")) or stem}']=(val,unit)
    for c in sorted(Path('/sys/class/drm').glob('card*')):
        if not re.fullmatch(r'card\d+',c.name): continue
        d=c/'device'; addr=d.resolve().name
        if read(d/'vendor')!='0x1002': continue
        model={'0x67b1':'R9 390','0x67df':'RX 590'}.get(read(d/'device'),'AMD GPU')
        for file,label,unit,scale in [('gpu_busy_percent','GPU load','%',1),('mem_info_vram_used','VRAM used','GiB',2**30),('mem_info_vram_total','VRAM total','GiB',2**30)]:
            v=number(d/file,scale)
            if v is not None: rows[f'{model} {addr} / {label}']=(v,unit)
    return rows

if '--self-test' in sys.argv:
    assert isinstance(scan(),dict)
    print(json.dumps(scan(),ensure_ascii=False,indent=2)); sys.exit(0)
bootstrap()
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

class App:
    def __init__(self,root):
        self.root=root; root.title('SirusSofts | Thermal Monitor'); root.geometry('1000x720'); root.minsize(760,550)
        self.history={}; self.peaks={}; self.items={}; self.units={}; self.log=None; self.writer=None; self.paused=False; self.last_alarm=0
        self.warn=tk.StringVar(value='80'); self.critical=tk.StringVar(value='90'); self.interval=tk.StringVar(value='1'); self.status=tk.StringVar(value='Starting…'); self.logging=tk.StringVar(value='Not recording'); self.selected=None
        style=ttk.Style(); style.theme_use('clam'); style.configure('Treeview',rowheight=25); style.configure('Title.TLabel',font=('Sans',19,'bold'))
        header=ttk.Frame(root,padding=12); header.pack(fill='x'); ttk.Label(header,text='Thermal Monitor',style='Title.TLabel').pack(side='left'); ttk.Label(header,textvariable=self.status).pack(side='right')
        bar=ttk.Frame(root,padding=(12,0)); bar.pack(fill='x')
        for label,var in [('Warning °C',self.warn),('Critical °C',self.critical),('Refresh seconds',self.interval)]:
            ttk.Label(bar,text=label).pack(side='left',padx=(0,4)); ttk.Entry(bar,textvariable=var,width=5).pack(side='left',padx=(0,10))
        self.pause=ttk.Button(bar,text='Pause',command=self.toggle); self.pause.pack(side='left'); ttk.Button(bar,text='Reset peaks',command=self.peaks.clear).pack(side='left',padx=4)
        panel=ttk.Panedwindow(root,orient='vertical'); panel.pack(fill='both',expand=True,padx=12,pady=10)
        top=ttk.Frame(panel); panel.add(top,weight=3)
        self.tree=ttk.Treeview(top,columns=('value','peak','state'),show='tree headings',selectmode='browse'); self.tree.heading('#0',text='Sensor / device'); self.tree.column('#0',width=400); 
        for col,label in [('value','Current'),('peak','Peak'),('state','Status')]: self.tree.heading(col,text=label); self.tree.column(col,width=100,anchor='center')
        scroll=ttk.Scrollbar(top,orient='vertical',command=self.tree.yview); self.tree.configure(yscrollcommand=scroll.set); scroll.pack(side='right',fill='y'); self.tree.pack(fill='both',expand=True)
        self.tree.tag_configure('warn',background='#ffe4a0'); self.tree.tag_configure('critical',background='#ffb0b0'); self.tree.tag_configure('missing',foreground='#888888'); self.tree.bind('<<TreeviewSelect>>',self.select)
        bottom=ttk.Frame(panel); panel.add(bottom,weight=2); self.caption=ttk.Label(bottom,text='Select any sensor to view its history'); self.caption.pack(anchor='w'); self.canvas=tk.Canvas(bottom,bg='#17212c',highlightthickness=0); self.canvas.pack(fill='both',expand=True); self.canvas.bind('<Configure>',lambda e:self.draw())
        footer=ttk.Frame(root,padding=(12,0,12,12)); footer.pack(fill='x'); ttk.Button(footer,text='Start CSV recording',command=self.start_log).pack(side='left'); ttk.Button(footer,text='Stop recording',command=self.stop_log).pack(side='left',padx=5); ttk.Label(footer,textvariable=self.logging).pack(side='left'); ttk.Button(footer,text='Exit',command=self.close).pack(side='right')
        root.protocol('WM_DELETE_WINDOW',self.close); self.tick()
    def toggle(self):
        self.paused=not self.paused; self.pause.configure(text='Resume' if self.paused else 'Pause')
    def select(self,event=None):
        sel=self.tree.selection(); self.selected=next((k for k,v in self.items.items() if sel and v==sel[0]),None); self.draw()
    def start_log(self):
        if self.log: return
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='thermal-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.csv',filetypes=[('CSV','*.csv')]);
        if not path:return
        try:
            self.log=open(path,'w',newline='',encoding='utf-8'); self.writer=csv.writer(self.log); self.writer.writerow(['timestamp','sensor','value','unit']); self.logging.set('Recording: '+Path(path).name)
        except OSError as e: messagebox.showerror('Recording failed',str(e))
    def stop_log(self):
        if self.log: self.log.close()
        self.log=None; self.writer=None; self.logging.set('Not recording')
    def close(self): self.stop_log(); self.root.destroy()
    def tick(self):
        try:
            interval=max(.5,min(60,float(self.interval.get()))); warn=float(self.warn.get()); crit=float(self.critical.get()); assert 0<warn<crit<150
        except (ValueError,AssertionError): interval=1; warn=80; crit=90
        if not self.paused:
            rows=scan(); now=time.time(); hot=[]; warnings=[]
            for key,(val,unit) in rows.items():
                self.units[key]=unit; self.history.setdefault(key,deque(maxlen=600)).append((now,val)); self.peaks[key]=max(val,self.peaks.get(key,val)); state='OK'; tag=''
                if unit=='°C' and val>=crit: state='CRITICAL'; tag='critical'; hot.append(key)
                elif unit=='°C' and val>=warn: state='WARNING'; tag='warn'; warnings.append(key)
                if key not in self.items: self.items[key]=self.tree.insert('','end',text=key)
                self.tree.item(self.items[key],values=(f'{val:.1f} {unit}',f'{self.peaks[key]:.1f} {unit}',state),tags=(tag,))
                if self.writer:
                    try:self.writer.writerow([datetime.now().isoformat(timespec='seconds'),key,val,unit])
                    except OSError: self.stop_log(); messagebox.showerror('Recording','Write failed')
            for key in self.items.keys()-rows.keys(): self.tree.item(self.items[key],values=('Unavailable','—','STALE'),tags=('missing',))
            if self.log:
                try:self.log.flush()
                except OSError:self.stop_log()
            self.status.set(f'{len(rows)} sensors | '+('CRITICAL' if hot else 'WARNING' if warnings else 'Monitoring' if rows else 'No readable sensors'))
            if hot and now-self.last_alarm>30: self.root.bell(); self.last_alarm=now
            if not self.selected and rows:
                self.selected=next((k for k,v in rows.items() if v[1]=='°C'),next(iter(rows))); self.tree.selection_set(self.items[self.selected])
            self.draw()
        else:self.status.set('Paused — no live alerts')
        self.root.after(int(interval*1000),self.tick)
    def draw(self):
        c=self.canvas;c.delete('all'); key=self.selected
        if not key or key not in self.history:return
        points=list(self.history[key]); unit=self.units[key]; self.caption.configure(text=f'{key} — last {len(points)} samples')
        w,h=c.winfo_width(),c.winfo_height(); left=55; right=w-15; top=15; bottom=h-25
        if right<=left or bottom<=top:return
        vals=[v for t,v in points]; lo=min(vals); hi=max(vals)
        if unit=='°C':lo=min(20,lo);hi=max(100,hi)
        if hi-lo<1:hi=lo+1
        start=points[0][0]; span=max(1,points[-1][0]-start)
        for i in range(5):
            y=top+(bottom-top)*i/4; c.create_line(left,y,right,y,fill='#354554'); c.create_text(left-5,y,text=f'{hi-(hi-lo)*i/4:.0f}',fill='white',anchor='e')
        xy=[]
        for t,v in points:xy.extend([left+(right-left)*(t-start)/span,bottom-(bottom-top)*(v-lo)/(hi-lo)])
        if len(xy)>=4:c.create_line(*xy,fill='#65d8ff',width=2)
        else:c.create_oval(xy[0]-3,xy[1]-3,xy[0]+3,xy[1]+3,fill='#65d8ff')
        c.create_text(left,bottom+12,text=f'{span:.0f}s history',fill='white',anchor='w');c.create_text(right,bottom+12,text=unit,fill='white',anchor='e')

if __name__=='__main__':
    root=tk.Tk(); App(root); root.mainloop()
