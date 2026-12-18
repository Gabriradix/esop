"""Resource monitor checks with canned nvidia-smi output; no GPU or TD needed."""
import importlib.util
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).resolve().parents[2] / "td" / "src" / "esop_ui" / "resource_monitor.py"
SPEC = importlib.util.spec_from_file_location("resource_monitor", SOURCE)
rm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rm)

GPU_CSV = "0, 87, 5427, 8192, 64\n"
APPS_CSV = "1234, 2150\n999, [N/A]\n"


def wait_for_worker(monitor):
    if monitor._worker is not None:
        monitor._worker.join(10)


class ParsingTests(unittest.TestCase):
    def test_gpu_rows_and_unsupported_fields(self):
        rows = rm.ResourceMonitor._parse_gpu(GPU_CSV + "1, [N/A], 10, 100, [N/A]\ngarbage\n")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], dict(index="0", utilization_percent=87, memory_used_mib=5427,
                                       memory_total_mib=8192, temperature_c=64))
        self.assertIsNone(rows[1]["utilization_percent"])
        self.assertIsNone(rows[1]["temperature_c"])

    def test_compute_apps(self):
        parsed = rm.ResourceMonitor._parse_apps(APPS_CSV + "1234, 50\nNo running processes\n")
        self.assertEqual(parsed, {1234: 2200})

    def test_pid_argument_forms(self):
        self.assertEqual(rm._requests({"Trainer": 5, "Aligner": None}), [("Trainer", 5)])
        self.assertEqual(rm._requests([("Trainer", 5), ("Trainer", 6), 7, 7, None]),
                         [("Trainer", 5), ("Trainer", 6), ("Child", 7)])
        self.assertEqual(rm._requests(()), [])


class MonitorTests(unittest.TestCase):
    def test_without_nvidia(self):
        monitor = rm.ResourceMonitor()
        monitor._nvidia = None
        data = monitor.snapshot()
        wait_for_worker(monitor)
        self.assertEqual(data["gpus"], [])
        for key in ("gpu_util", "vram_frac", "gpu_temp_c"):
            self.assertIsNone(data[key])
        line = monitor.sample(fps=60)
        self.assertIn("GPU N/A", line)
        self.assertIn("VRAM N/A", line)
        self.assertTrue(line.endswith("60 fps"))
        monitor.close()

    def test_failing_nvidia_smi_is_tolerated(self):
        monitor = rm.ResourceMonitor()
        monitor._nvidia = "nvidia-smi-that-does-not-exist"
        self.assertEqual(monitor._run_nvidia_smi(rm._GPU_QUERY), "")

    def test_canned_gpu_figures_reach_snapshot_and_line(self):
        monitor = rm.ResourceMonitor()
        monitor._nvidia = "nvidia-smi"
        with mock.patch.object(monitor, "_run_nvidia_smi", return_value=GPU_CSV):
            monitor.snapshot()
            wait_for_worker(monitor)
            data = monitor.snapshot()
        self.assertAlmostEqual(data["gpu_util"], 0.87)
        self.assertAlmostEqual(data["vram_frac"], 5427 / 8192)
        self.assertEqual(data["gpu_temp_c"], 64)
        line = monitor._format(data)
        self.assertIn("GPU 87% 64°C", line)
        self.assertIn("VRAM 5.3/8.0 GB", line)
        monitor.close()

    def test_process_text(self):
        monitor = rm.ResourceMonitor()
        monitor._nvidia = None
        data = monitor.snapshot()
        data["processes"] = [
            dict(label="Trainer", pid=1, running=True, ram_mib=1434, vram_mib=2150),
            dict(label="Aligner", pid=2, running=True, ram_mib=512, vram_mib=None),
            dict(label="Gone", pid=3, running=False, ram_mib=None, vram_mib=None)]
        line = monitor._format(data)
        self.assertIn("Trainer 2.1 GB VRAM / 1.4 GB RAM", line)
        self.assertIn("Aligner N/A VRAM / 0.5 GB RAM", line)
        self.assertNotIn("Gone", line)
        monitor.close()

    def test_closed_monitor_starts_no_thread(self):
        monitor = rm.ResourceMonitor()
        monitor.close()
        monitor.snapshot(pids=[os.getpid()])
        self.assertIsNone(monitor._worker)

    @unittest.skipUnless(os.name == "nt", "process figures are Windows only")
    def test_child_process_tree(self):
        # The child starts a grandchild that holds 64 MiB: it must be counted.
        grandchild = "import time; data = b'x' * (64 << 20); print('ready', flush=True); time.sleep(60)"
        code = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {grandchild!r}])"
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        monitor = rm.ResourceMonitor()
        monitor._nvidia = None
        tree = []
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            tree = list(monitor._process_tree(child.pid, monitor._children()))
            monitor.snapshot(pids={"Trainer": child.pid})
            wait_for_worker(monitor)
            process = monitor.snapshot(pids={"Trainer": child.pid})["processes"][0]
            self.assertTrue(process["running"])
            self.assertGreater(process["ram_mib"], 64)
        finally:
            for pid in tree:  # killing only the parent would orphan the sleepers
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
            child.wait(10)
            child.stdout.close()
        # An exited root (its Popen handle still open) reads as not running.
        monitor._next_query = 0
        monitor.snapshot(pids=[child.pid])
        wait_for_worker(monitor)
        self.assertIs(monitor.snapshot(pids=[child.pid])["processes"][0]["running"], False)
        monitor.close()


if __name__ == "__main__":
    unittest.main()
