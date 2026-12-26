#!/usr/bin/env python3
"""Activate an already deployed, reviewed Windows hybrid router on Gen Two.

This does not install runtime source or change Windows/SSH credentials.  An
independent Sentinel-approved runtime deployment must precede activation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import ssl
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROUTER=Path('/etc/init.d/sirus-ai-input')
SERVICE=Path('/etc/init.d/sirus-ai-windows-hybrid-lease')
HELPER=Path('/usr/local/libexec/sirus-ai-windows-hybrid-lease.py')
DB=Path('/var/lib/sirus-ai-dual/input.sqlite3')
MODEL='sirussofts-coder'
ENDPOINT='https://127.0.0.1:18589'
INPUT_SHA='418ab06b464ba679a04304405abaa743506d02e4a2664ca183f6878b41f370ba'
RESEARCH_SHA='e7c9f0565b738a83df99d8279467fb0fda79098af0056cfb2059bbc423ec753a'
FLAGS=('--windows-chat-cert','--windows-chat-key-file','--windows-chat-ready-file')
SAFE=re.compile(r'^[A-Za-z0-9_./:=+,-]+$')


def trusted_regular(path, private=False):
    s=path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode&(0o037 if private else 0o022):
        raise RuntimeError('Unsafe root file: '+str(path))
    return s


def trusted_dir(path):
    s=path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022:
        raise RuntimeError('Unsafe enrollment directory')
    if path.resolve()!=path:
        raise RuntimeError('Unexpected enrollment path alias')


def parse_enrollment(cert,key,ready):
    cert,key,ready=map(Path,(cert,key,ready))
    if not all(p.is_absolute() and SAFE.fullmatch(str(p)) for p in (cert,key,ready)):
        raise RuntimeError('Invalid enrollment paths')
    if not (cert.parent==key.parent==ready.parent and
            cert.parent.parent==Path('/etc/sirus-ai-dual') and
            cert.parent.name.startswith('windows-chat.')):
        raise RuntimeError('Unexpected previous enrollment directory')
    trusted_dir(cert.parent)
    trusted_regular(cert)
    trusted_regular(key,private=True)
    return cert,key,ready


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None


def probe(cert,key,*,infer=False):
    trusted_regular(cert); trusted_regular(key,private=True)
    fd=os.open(key,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        m=os.fstat(f.fileno())
        if not stat.S_ISREG(m.st_mode) or m.st_uid!=0 or m.st_mode&0o037:
            raise RuntimeError('Unsafe enrolled bearer file')
        data=f.read(67)
    if not re.fullmatch(rb'[a-fA-F0-9]{64}(?:\r?\n)?',data):
        raise RuntimeError('Invalid enrolled bearer')
    token=data.decode('ascii').strip()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=str(cert))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect,
                                       urllib.request.HTTPSHandler(context=ctx))
    def call(path,body=None,auth=True):
        h={'Content-Type':'application/json'}
        if auth: h['Authorization']='Bearer '+token
        req=urllib.request.Request(ENDPOINT+path,data=None if body is None else
                                   json.dumps(body).encode(),headers=h)
        with opener.open(req,timeout=15 if body is None else 60) as resp:
            raw=resp.read(65537)
            if len(raw)>65536: raise RuntimeError('Oversized worker response')
            return json.loads(raw)
    if infer:
        try: call('/v1/models',auth=False)
        except urllib.error.HTTPError as e:
            if e.code not in (401,403): raise
        else: raise RuntimeError('Remote worker did not require its bearer')
    if call('/health').get('status')!='ok': raise RuntimeError('Worker not healthy')
    if MODEL not in {x.get('id') for x in call('/v1/models').get('data',[]) if isinstance(x,dict)}:
        raise RuntimeError('Wrong enrolled model')
    if infer:
        reply=call('/v1/chat/completions',{'model':MODEL,'messages':[{'role':'user','content':
            'Reply with exactly: WINDOWS INFERENCE OK'}],'temperature':0,'max_tokens':24})
        if reply['choices'][0]['message']['content'].strip()!='WINDOWS INFERENCE OK':
            raise RuntimeError('Remote synthetic inference failed')


def atomic(path,data,mode,uid=0,gid=0):
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix='.sirus-hybrid-')
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
            os.fchown(f.fileno(),uid,gid);os.fchmod(f.fileno(),mode)
        os.replace(temp,path)
        fd=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def lease(cert,key,ready):
    trusted_dir(ready.parent)
    if ready.name!='available.hybrid':
        raise RuntimeError('Unexpected hybrid lease path')
    if os.path.lexists(ready): trusted_regular(ready)
    probe(cert,key)
    atomic(ready,b'Windows GPU verified\n',0o644)


def routed_args(original):
    rows=original.splitlines(keepends=True)
    indices=[i for i,row in enumerate(rows) if row.startswith('command_args="')]
    if len(indices)!=1: raise RuntimeError('Unknown OpenRC input layout')
    i=indices[0]
    raw=rows[i].rstrip('\n')
    if not raw.endswith('"'): raise RuntimeError('Unknown command_args quoting')
    args=shlex.split(raw[len('command_args="'):-1])
    if not args or any(not SAFE.fullmatch(x) for x in args):
        raise RuntimeError('Unsupported input argument')
    return rows,i,args


def configured_router(original,cert,key,ready):
    rows,i,args=routed_args(original)
    src=[Path(x) for x in args if x.endswith('/input_server.py')]
    if len(src)!=1 or not str(src[0]).startswith('/opt/sirus-ai-dual/'):
        raise RuntimeError('Unexpected active router program')
    if args.count('--gpu-only')!=1 or any(x in args for x in ('--chat-only','--mac-chat-only','--windows-hybrid',*FLAGS)):
        raise RuntimeError('Expected existing GPU-only router, without Windows settings')
    if args.count('--db')!=1 or args[args.index('--db')+1]!=str(DB):
        raise RuntimeError('Unexpected research database')
    for path,expected in ((src[0],INPUT_SHA),(src[0].with_name('continuous_research.py'),RESEARCH_SHA)):
        trusted_regular(path)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            raise RuntimeError('Deploy the reviewed hybrid runtime before activation')
    rows[i]='command_args="'+' '.join(args+['--windows-hybrid',FLAGS[0],str(cert),
                FLAGS[1],str(key),FLAGS[2],str(ready)])+'"\n'
    return ''.join(rows),src[0]


def service_text(cert,key,ready):
    return f'''#!/sbin/openrc-run
description="Private pinned Windows inference availability lease"
command="/usr/bin/python3"
command_args="-I -B {HELPER} --lease-worker --cert {cert} --key-file {key} --ready-file {ready}"
command_background=yes
pidfile="/run/sirus-ai-windows-hybrid-lease.pid"
depend() {{ need net; before sirus-ai-input; }}
'''


def run(*args,timeout=120):
    subprocess.run(args,check=True,timeout=timeout)


def config():
    with sqlite3.connect(f'file:{DB}?mode=ro',uri=True,timeout=10) as c:
        return c.execute('SELECT mode,target,model_id,background_concurrency,min_gpu_free_mib,power_override_until FROM cr_config WHERE id=1').fetchone()


def control(source,action,value=None):
    code=('import sys,json;sys.path.insert(0,sys.argv[1]);from continuous_research import ContinuousResearch;'
          'r=ContinuousResearch(sys.argv[2]);r.control(sys.argv[3],value=json.loads(sys.argv[4]));print("PASS research "+sys.argv[3])')
    run('runuser','-u','sirusai','--','/usr/bin/python3','-I','-B','-c',code,str(source.parent),str(DB),action,json.dumps(value))


def drain():
    end=time.monotonic()+210
    while time.monotonic()<end:
        with sqlite3.connect(f'file:{DB}?mode=ro',uri=True,timeout=10) as c:
            n=c.execute("SELECT count(*) FROM cr_jobs WHERE state='leased' AND lease_until>?",(time.time(),)).fetchone()[0]
            chat=c.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
        if not n and not chat: return
        time.sleep(2)
    raise RuntimeError('Active chat/research did not drain; no router restart')


def router_ready():
    end=time.monotonic()+70
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect)
    while time.monotonic()<end:
        try:
            with opener.open('http://127.0.0.1:18082/healthz',timeout=3) as r:
                h=json.load(r)
            if (h.get('ready') is True and h.get('chat_only') is False
                and h.get('workers',{}).get('nvidia') is True
                and h.get('workers',{}).get('windows') is True
                and MODEL in h.get('models',{}).get('windows',[])): return
        except (OSError,ValueError,urllib.error.URLError): pass
        time.sleep(2)
    raise RuntimeError('Hybrid router health did not verify')


def activate(cert,key,old_ready):
    ready=old_ready.with_name('available.hybrid')
    if any(os.path.lexists(x) for x in (HELPER,SERVICE,ready)):
        raise RuntimeError('Hybrid support already exists; review before rerun')
    mode,target,model,count,vram,override=config()
    if (mode,target,model,count,vram)!=('running','nvidia',MODEL,1,0) or override>time.time():
        raise RuntimeError('Current research settings differ; no changes made')
    rstat=trusted_regular(ROUTER)
    original=ROUTER.read_bytes()
    candidate,source=configured_router(original.decode(),cert,key,ready)
    probe(cert,key,infer=True)
    print('PASS pinned TLS, bearer denial and actual remote Windows inference',flush=True)
    backup=Path(tempfile.mkdtemp(prefix='sirus-windows-hybrid-before-',dir='/root'))
    atomic(backup/'sirus-ai-input',original,0o600)
    atomic(backup/'research.json',json.dumps({'target':target,'background_concurrency':count}).encode(),0o600)
    print('Backup:',backup,flush=True)
    paused=changed=installed=registered=False
    try:
        control(source,'pause');paused=True;drain()
        if ROUTER.read_bytes()!=original: raise RuntimeError('Input launcher changed')
        atomic(HELPER,Path(__file__).read_bytes(),0o755)
        atomic(SERVICE,service_text(cert,key,ready).encode(),0o755)
        installed=True
        lease(cert,key,ready)
        run('rc-service','sirus-ai-windows-hybrid-lease','start')
        atomic(ROUTER,candidate.encode(),stat.S_IMODE(rstat.st_mode),rstat.st_uid,rstat.st_gid);changed=True
        run('rc-service','sirus-ai-input','restart')
        router_ready()
        control(source,'configure',{'target':'auto','background_concurrency':2})
        control(source,'resume');paused=False
        run('rc-update','add','sirus-ai-windows-hybrid-lease','default');registered=True
        if config()[:5]!=('running','auto',MODEL,2,0):
            raise RuntimeError('Research settings not verified')
        print('PASS Gen Two hybrid routing: Windows chat + continuous research, NVIDIA preserved; two fenced GPU slots',flush=True)
    except BaseException:
        if registered: subprocess.run(['rc-update','del','sirus-ai-windows-hybrid-lease','default'],check=False)
        if changed:
            atomic(ROUTER,original,stat.S_IMODE(rstat.st_mode),rstat.st_uid,rstat.st_gid)
            subprocess.run(['rc-service','sirus-ai-input','restart'],check=False,timeout=120)
        if installed: subprocess.run(['rc-service','sirus-ai-windows-hybrid-lease','stop'],check=False,timeout=30)
        try:
            control(source,'configure',{'target':target,'background_concurrency':count})
            if paused or config()[0]!='running': control(source,'resume')
        finally:
            for path in (ready,SERVICE,HELPER):
                if path.exists(): path.unlink()
        raise


def main():
    ap=argparse.ArgumentParser()
    modes=ap.add_mutually_exclusive_group(required=True)
    modes.add_argument('--apply',action='store_true')
    modes.add_argument('--lease-worker',action='store_true')
    ap.add_argument('--cert',required=True)
    ap.add_argument('--key-file',required=True)
    ap.add_argument('--ready-file',required=True)
    a=ap.parse_args()
    if os.geteuid()!=0: raise SystemExit('Run as root on Gen Two')
    cert,key,ready=parse_enrollment(a.cert,a.key_file,a.ready_file)
    if a.apply: activate(cert,key,ready)
    else:
        while True:
            try: lease(cert,key,ready)
            except (OSError,ValueError,RuntimeError,TypeError,KeyError,urllib.error.URLError):
                # Fail closed: no refresh on unavailable, wrong-model or unauthenticated worker.
                pass
            time.sleep(8)

if __name__=='__main__': main()
