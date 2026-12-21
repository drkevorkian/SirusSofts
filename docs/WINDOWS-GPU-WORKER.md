# Windows GPU worker preview

The SSINC client only reports telemetry. This separately invoked Windows worker stages a single selected GPU; it never changes the current Windows-first worker service, schedules, firewall or tunnels.

With the existing Windows llama.cpp build, use PowerShell in the downloaded script folder:

```powershell
py .\win-gpu-worker.py --server "C:\path\to\llama-server.exe"
```

This starts no server. If the R9 390 appears as a Vulkan device, you can test it in a separate foreground worker. Use the exact ID and name printed by the listing:

```powershell
py .\win-gpu-worker.py --server "C:\path\to\llama-server.exe" --start --model "C:\path\to\local.gguf" --device Vulkan1 --expect "AMD Radeon R9 390"
```

Port 18590 is loopback only. The existing 18589 worker remains untouched. One stream, 512-token context, and four offloaded layers by default, configurable up to eight. If a GPU is not listed, name/ID changes, or driver/backend support is unavailable, the launcher stops rather than choosing another GPU. Native R9 390 inference has not been verified. Stop the preview with Ctrl+C; no service must be restored.
