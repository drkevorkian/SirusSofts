#!/usr/bin/env python3
"""Enable the already-installed GTX 1660 Vulkan worker and local chat routing.

Owner-run on Gen Two Gentoo/OpenRC only. No package installs or tunnel changes.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler

PCI="0000:03:00.0"
GPU="NVIDIA GeForce GTX 1660"
ICD="/usr/share/vulkan/icd.d/nvidia_icd.json"
BINARY="/opt/sirus-ai/llama.cpp/build-sirus-amd/bin/llama-server"
MODEL="/var/lib/sirus-ai/models/qwen2.5-coder-7b-instruct-q4_k_m.gguf"
ALIAS="sirussofts-coder"
ROUTER=Path("/etc/init.d/sirus-ai-input")
WORKER=Path("/etc/init.d/sirus-ai-nvidia")
LAUNCH=Path("/usr/local/libexec/sirus-ai-1660-vulkan.py")
WINDOWS_VALUE_OPTIONS={"--windows-chat-key-file","--windows-chat-cert","--windows-chat-ready-file"}
DROP_FLAGS={"--mac-chat-only","--windows-approved-manuals","--interactive-amd2","--chat-only"}
ROUTED_ARGS=re.compile(r"^[A-Za-z0-9_./:=+,-]+$")
KNOWN_INPUTS={
    "/opt/sirus-ai-dual/gentoo/input_server.py",
    "/opt/sirus-ai-dual/windows-manuals-117c359.kBRlNw/sirus-ai-dual-tunnel/gentoo/input_server.py",
}
PYTHON=re.compile(r"^(/usr/bin/python3(?:\.\d+)?|/usr/lib/python-exec/python3\.\d+/python3)$")


def fail(message):
    raise RuntimeError(message)


def router_tokens(original):
    lines=original.splitlines(keepends=True)
    positions=[i for i,line in enumerate(lines) if line.startswith("command_args=")]
    if len(positions)!=1:
        fail("Unexpected input service layout; no changes made.")
    index=positions[0]
    raw=lines[index].rstrip("\n")
    if not raw.startswith('command_args="') or not raw.endswith('"'):
        fail("Input service has an unsupported command_args form.")
    tokens=shlex.split(raw[len('command_args="'):-1])
    matches=[(i,x) for i,x in enumerate(tokens) if x in KNOWN_INPUTS]
    if len(matches)!=1:
        fail("Unexpected input server path.")
    source_pos,source=matches[0]
    prefix=tokens[:source_pos]
    if prefix:
        if (len(prefix)<3 or prefix[0]!="-c" or not re.fullmatch(r"[0-9,-]+",prefix[1])
                or not PYTHON.fullmatch(prefix[2]) or any(x not in ("-B","-I","-u","-s","-E") for x in prefix[3:])):
            fail("Unexpected input CPU affinity or Python launcher.")
    if any(not ROUTED_ARGS.fullmatch(x) for x in tokens):
        fail("Input service contains unsupported shell syntax.")
    return lines,index,tokens,source_pos,Path(source)


def router_candidate(original):
    lines,index,tokens,source_pos,source=router_tokens(original)
    if "--chat-only" not in tokens or "--mac-chat-only" not in tokens:
        fail("Expected existing Mac-only chat router; no changes made.")
    result=tokens[:source_pos+1]
    i=source_pos+1
    while i<len(tokens):
        flag=tokens[i]
        if flag in WINDOWS_VALUE_OPTIONS:
            if i+1>=len(tokens) or tokens[i+1].startswith("--"):
                fail("Missing Windows enrollment argument.")
            i+=2
            continue
        if flag in DROP_FLAGS:
            i+=1
            continue
        if any(flag.startswith(key+"=") for key in WINDOWS_VALUE_OPTIONS):
            i+=1
            continue
        result.append(flag)
        i+=1
    db_index=result.index("--db") if "--db" in result else -1
    if db_index<0 or result[db_index+1:db_index+2]!=["/var/lib/sirus-ai-dual/input.sqlite3"]:
        fail("Input service uses an unexpected queue database.")
    if "--gpu-only" not in result:
        result.append("--gpu-only")
    lines[index]='command_args="'+ " ".join(result)+'"\n'
    return "".join(lines)


def choose_device(report):
    rows=[]
    for line in report.splitlines():
        match=re.match(r"^\s*(Vulkan\d+):\s*(.+)$",line)
        if match and (match[2]==GPU or match[2].startswith(GPU+" (") or match[2].startswith(GPU+" [")):
            rows.append(match[1])
    if len(rows)!=1:
        fail("Could not uniquely match the 1660 in Vulkan; refusing fallback.")
    return rows[0]


def checked_run(args,timeout=20):
    return subprocess.run(args,check=True,text=True,capture_output=True,timeout=timeout).stdout


def probe():
    if os.geteuid()==0 or pwd.getpwuid(os.geteuid()).pw_name!="sirusai":
        fail("GPU probe must run as the unprivileged sirusai account.")
    if not os.access(BINARY,os.X_OK) or not os.access(MODEL,os.R_OK) or not Path(ICD).is_file():
        fail("Existing Vulkan binary, NVIDIA ICD or local model unavailable.")
    row=checked_run(["/usr/bin/nvidia-smi","-i",PCI,"--query-gpu=name,memory.free,temperature.gpu",
                     "--format=csv,noheader,nounits"]).strip().split(",")
    if len(row)!=3 or row[0].strip()!=GPU:
        fail("PCI address no longer identifies the GTX 1660.")
    if int(row[1])<5200 or not 0<int(row[2])<70:
        fail("Insufficient free VRAM or GPU temperature too high; no service started.")
    env={"PATH":"/usr/bin:/bin","HOME":pwd.getpwuid(os.geteuid()).pw_dir,
         "LANG":"C","LC_ALL":"C","VK_DRIVER_FILES":ICD}
    proc=subprocess.run([BINARY,"--list-devices"],env=env,capture_output=True,text=True,timeout=10,check=True)
    return choose_device(proc.stdout+"\n"+proc.stderr),env


def service_source():
    return """#!/sbin/openrc-run
name="SirusSofts AI GTX 1660 Vulkan worker"
supervisor=supervise-daemon
command="/usr/bin/python3"
command_user="sirusai:sirusai"
command_args="-I /usr/local/libexec/sirus-ai-1660-vulkan.py --worker"
respawn_delay=10
respawn_period=60
respawn_max=1
depend() { need net; }
"""


def fetch_json(port,path):
    opener=build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}{path}",timeout=5) as reply:
        raw=reply.read(65537)
    if len(raw)>65536:
        fail("Health response too large.")
    return json.loads(raw)


def health_wait(predicate,seconds=70):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            if predicate():
                return
        except (OSError,ValueError,KeyError,RuntimeError):
            pass
        time.sleep(2)
    fail("Health check did not pass.")


def endpoint_free(port):
    return not checked_run(["ss","-ltnH",f"( sport = :{port} )"]).strip()


def control(*args):
    subprocess.run(args,check=True,timeout=90)


def atomic(path,data,mode):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".sirus-1660.")
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(data);out.flush();os.fsync(out.fileno());os.fchmod(out.fileno(),mode)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def install():
    if os.geteuid()!=0 or not Path("/etc/gentoo-release").is_file():
        fail("Run explicitly as root on Gentoo.")
    if os.path.lexists(WORKER) or os.path.lexists(LAUNCH):
        fail("An existing NVIDIA service or launcher needs separate review; no changes made.")
    st=ROUTER.lstat()
    if st.st_uid!=0 or not stat.S_ISREG(st.st_mode) or st.st_mode&0o022:
        fail("Input OpenRC launcher is not a trusted root-owned file.")
    original=ROUTER.read_bytes()
    candidate=router_candidate(original.decode())
    if any(not endpoint_free(p) for p in (18482,18486,18487,18488)):
        fail("A local worker port is already active; no changes made.")
    health=fetch_json(18082,"/healthz")
    if health.get("chat_only") is not True or set(health.get("workers",{}))!={"mac","windows"}:
        # Older Mac-only installs can have only a mac key.
        if health.get("chat_only") is not True or set(health.get("workers",{}))!={"mac"}:
            fail("Active router does not match the known Mac-only setup.")
    if health.get("ready") is True:
        fail("Existing router is already serving a ready worker; no changes made.")
    # Install the known source to a path readable by the actual service user.
    LAUNCH.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix="sirus-1660-backup-",dir="/root"))/"sirus-ai-input"
    atomic(backup,original,0o600)
    print("Input service recovery backup:",backup,flush=True)
    router_changed=False
    enabled=False
    try:
        atomic(LAUNCH,Path(__file__).read_bytes(),0o644)
        subprocess.run(["runuser","-u","sirusai","--","/usr/bin/python3","-I",str(LAUNCH),"--probe"],check=True,timeout=30)
        atomic(WORKER,service_source().encode(),0o755)
        control("rc-service","sirus-ai-nvidia","start")
        health_wait(lambda: fetch_json(18486,"/health").get("status")=="ok"
                    and any(x.get("id")==ALIAS for x in fetch_json(18486,"/v1/models").get("data",[])))
        if ROUTER.read_bytes()!=original:
            fail("Input service changed during worker preflight.")
        router_changed=True
        atomic(ROUTER,candidate.encode(),stat.S_IMODE(st.st_mode))
        control("rc-service","sirus-ai-input","restart")
        def router_ready():
            h=fetch_json(18082,"/healthz")
            return h.get("ready") is True and h.get("chat_only") is False and h.get("workers",{}).get("nvidia") is True and ALIAS in h.get("models",{}).get("nvidia",[])
        health_wait(router_ready,40)
        enabled=True
        control("rc-update","add","sirus-ai-nvidia","default")
        print("PASS: NVIDIA Vulkan worker 18486; Jarvis local GPU chat ready.",flush=True)
    except BaseException:
        if enabled:
            subprocess.run(["rc-update","del","sirus-ai-nvidia","default"],check=False,timeout=30)
        if router_changed:
            atomic(ROUTER,original,stat.S_IMODE(st.st_mode))
            subprocess.run(["rc-service","sirus-ai-input","restart"],check=False,timeout=90)
        if WORKER.exists():
            subprocess.run(["rc-service","sirus-ai-nvidia","stop"],check=False,timeout=90)
        print("STOP: previous router restored if changed; staged worker files retained for troubleshooting.",file=sys.stderr)
        raise
    # Independent last step: use the existing research control as its own
    # service user, never patch the database or erase existing jobs.
    try:
        subprocess.run(["runuser","-u","sirusai","--","/usr/bin/python3","-I",str(LAUNCH),"--research"],
                       check=True,timeout=120)
    except (OSError,subprocess.SubprocessError):
        fail("Inference is ready, but continuous research configuration did not verify. The GPU worker remains running.")


def research():
    if os.geteuid()==0 or pwd.getpwuid(os.geteuid()).pw_name!="sirusai":
        fail("Research control must run as the dedicated sirusai account.")
    _,_,_,_,source=router_tokens(ROUTER.read_text())
    root=source.parent
    config=root/"continuous_research.py"
    if not config.is_file():
        fail("Installed continuous research module is missing.")
    sys.path.insert(0,str(root))
    from continuous_research import ContinuousResearch
    engine=ContinuousResearch("/var/lib/sirus-ai-dual/input.sqlite3")
    engine.control("configure",value={"target":"nvidia","model_id":ALIAS,"background_concurrency":1})
    result=engine.control("resume")
    # The existing status may include inventory details; emit only a small summary.
    settings=result.get("config",{})
    if not isinstance(settings,dict) or settings.get("mode")!="running" or settings.get("target")!="nvidia":
        fail("Research configuration did not confirm running on NVIDIA.")
    print("PASS: Continuous research enabled; target NVIDIA, model "+ALIAS+".",flush=True)
    print(json.dumps({"jobs":result.get("jobs",{}),"admission_blocks":result.get("admission_blocks",[])}),flush=True)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    group=ap.add_mutually_exclusive_group(required=True)
    for flag in ("install","probe","worker","research"):
        group.add_argument("--"+flag,action="store_const",const="--"+flag,dest="action")
    action=ap.parse_args().action
    if action=="--install":
        install()
    elif action=="--research":
        research()
    else:
        device,env=probe()
        print("PASS: GTX 1660 selected",device,flush=True)
        if action=="--worker":
            args=[BINARY,"--model",MODEL,"--alias",ALIAS,"--host","127.0.0.1","--port","18486",
                  "--device",device,"-sm","none","--n-gpu-layers","99","--ctx-size","2048","--threads","4","--parallel","1"]
            os.execve(BINARY,args,env)


if __name__=="__main__":
    try:
        main()
    except (RuntimeError,OSError,ValueError,subprocess.SubprocessError) as exc:
        sys.exit("STOP: "+str(exc))
