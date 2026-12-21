"""Explicit Windows llama.cpp GPU selector. Never installs or starts a scheduled task."""
import argparse
from pathlib import Path
import re
import subprocess
import sys

DEVICE = re.compile(r"^\s*((?:Vulkan|CUDA|SYCL|HIP)[0-9]{1,3}):\s+([^\r\n]{1,240})$")


def enumerate_devices(executable, *, run=subprocess.run):
    p = run([str(executable), "--list-devices"], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=15, check=True)
    if len(p.stdout) > 65536:
        raise ValueError("device output exceeded its limit")
    output = p.stdout.decode("utf-8", errors="replace")
    result = {}
    for line in output.splitlines():
        m = DEVICE.fullmatch(line)
        if m is None:
            continue
        key, name = m.group(1), re.sub(r" \([0-9]+ MiB(?: total)?, [0-9]+ MiB free\)$", "", m.group(2).strip())
        if key in result or not name or not name.isprintable() or len(result) >= 32:
            raise ValueError("ambiguous or unsupported device listing")
        result[key] = name
    return result


def launch_args(executable, model, devices, selection, expected, port, layers):
    if selection not in devices or devices[selection] != expected:
        raise ValueError("GPU name or ID changed; run the listing again")
    if not 1024 <= port <= 65535 or port == 18589:
        raise ValueError("choose an unused non-production port; 18589 is reserved")
    if not 1 <= layers <= 8:
        raise ValueError("the staging worker allows one through eight offloaded layers")
    return [str(executable), "--model", str(model), "--device", selection,
            "--split-mode", "none", "-ngl", str(layers), "-c", "512", "-t", "2",
            "--parallel", "1", "--host", "127.0.0.1", "--port", str(port)]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--server", required=True, type=Path, help="existing llama-server.exe")
    p.add_argument("--start", action="store_true", help="start explicit foreground loopback staging worker")
    p.add_argument("--model", type=Path)
    p.add_argument("--device")
    p.add_argument("--expect", help="exact device name from the listing")
    p.add_argument("--port", type=int, default=18590)
    p.add_argument("--layers", type=int, default=4)
    args = p.parse_args(argv)
    try:
        if sys.platform != "win32":
            raise ValueError("this launcher is for Windows")
        exe = args.server.resolve(strict=True)
        if exe.name.lower() != "llama-server.exe" or not exe.is_file():
            raise ValueError("select the existing Windows llama-server.exe")
        devices = enumerate_devices(exe)
        if not devices:
            raise ValueError("this executable reported no supported GPU device; CPU fallback is disabled")
        if not args.start:
            for key, name in devices.items():
                print(f"{key}: {name}")
            return 0
        if not args.model or not args.device or not args.expect:
            raise ValueError("--start requires --model, --device and --expect")
        model = args.model.resolve(strict=True)
        if not model.is_file() or model.suffix.lower() != ".gguf" or model.stat().st_size > 8 * 2**30:
            raise ValueError("select an existing local GGUF no larger than 8 GiB for this test")
        command = launch_args(exe, model, devices, args.device, args.expect, args.port, args.layers)
        print(f"Starting {args.device} on 127.0.0.1:{args.port}. Existing Jarvis routing is unchanged.", flush=True)
        return subprocess.run(command, check=False).returncode
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
