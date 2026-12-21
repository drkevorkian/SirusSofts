import importlib.util
import pathlib
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

spec=importlib.util.spec_from_file_location("worker",pathlib.Path(__file__).resolve().parents[2] / "win-gpu-worker.py")
worker=importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class WorkerTest(unittest.TestCase):
    def test_lists_three_backends_without_starting_server(self):
        run=Mock(return_value=SimpleNamespace(stdout=b"old log\n  Vulkan0: AMD Radeon R9 390 (8192 MiB, 7900 MiB free)\n  Vulkan1: Intel HD Graphics\n  CUDA0: NVIDIA\n"))
        self.assertEqual(worker.enumerate_devices("llama-server.exe",run=run),
                         {"Vulkan0":"AMD Radeon R9 390","Vulkan1":"Intel HD Graphics","CUDA0":"NVIDIA"})
        self.assertEqual(run.call_args.args[0],["llama-server.exe","--list-devices"])

    def test_rejects_changed_gpu_and_production_port(self):
        args=("llama-server.exe","model.gguf",{"Vulkan0":"AMD Radeon R9 390","Vulkan1":"NVIDIA"})
        for device,name,port in (("Vulkan1","AMD Radeon R9 390",18590),("Vulkan0","AMD Radeon R9 390",18589)):
            with self.assertRaises(ValueError):worker.launch_args(*args,device,name,port,4)
        cmd=worker.launch_args(*args,"Vulkan0","AMD Radeon R9 390",18590,4)
        self.assertEqual(cmd[cmd.index("--device")+1],"Vulkan0")
        self.assertEqual(cmd[cmd.index("--host")+1],"127.0.0.1")

    def test_ambiguous_or_failed_enumeration_stops(self):
        run=Mock(return_value=SimpleNamespace(stdout=b"Vulkan0: AMD\nVulkan0: NVIDIA\n"))
        with self.assertRaises(ValueError):worker.enumerate_devices("server",run=run)
        run.side_effect=subprocess.TimeoutExpired("server",15)
        with self.assertRaises(subprocess.TimeoutExpired):worker.enumerate_devices("server",run=run)
