"""Deterministic pressure and telemetry tests without live GPU commands."""
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import auto_support  # noqa: F401 - load the template package

from autonomy import resources
from autonomy.state import StateError


class ResourceTests(unittest.TestCase):
    def test_invalid_limits(self):
        for key in resources.LIMIT_KEYS:
            for bad in (0, -1, True, "16", 1.0, None):
                with self.subTest(key=key, value=bad), self.assertRaisesRegex(StateError, key):
                    resources.validate({key: bad})
        with self.assertRaisesRegex(StateError, "max_cpu_percent"):
            resources.validate({"max_cpu_percent": 101})
        resources.validate({"max_cpu_percent": 100, "min_ram_mib": 1})

    def test_defaults_skip_cpu_sample_and_gpu_command(self):
        with patch.object(resources, "_cpu_times") as sample, patch("subprocess.run") as run:
            metrics = resources.snapshot(Path.cwd())
            self.assertIsNone(metrics["cpu_percent"])
            self.assertIsNone(metrics["vram_mib"])
            self.assertGreaterEqual(metrics["disk_mib"], 0)
            resources.capacity(Path.cwd(), 1)
            sample.assert_not_called()
            run.assert_not_called()

    def test_slot_rounding_and_operator_caps(self):
        metrics = dict(cpu_count=6, ram_mib=1536, disk_mib=321, vram_mib=16384)
        with patch.object(resources, "snapshot", return_value=metrics):
            self.assertEqual((5, ""), resources.capacity(".", 8))
            self.assertEqual((2, ""), resources.capacity(".", 2))
            self.assertEqual((6, ""), resources.capacity(".", 8, {"min_disk_mib": 32}))
            for key, required in [("min_ram_mib", 513), ("min_disk_mib", 108), ("min_vram_mib", 6000)]:
                self.assertEqual((2, ""), resources.capacity(".", 8, {key: required}))
                slots, reason = resources.capacity(".", 8, {key: 20000})
                self.assertEqual(0, slots)
                self.assertIn("pressure", reason)

    def test_unknown_telemetry_holds_explicit_requirements(self):
        with (patch.object(resources, "_cpu_times", side_effect=OSError),
              patch.object(resources, "_ram_mib", return_value=None),
              patch.object(resources.shutil, "disk_usage", side_effect=OSError),
              patch.object(resources, "_vram_mib", side_effect=subprocess.TimeoutExpired("gpu", 2))):
            self.assertEqual((1, ""), resources.capacity(".", 1))
            for key in resources.LIMIT_KEYS:
                slots, reason = resources.capacity(".", 1, {key: 10})
                self.assertEqual(0, slots)
                self.assertIn("unavailable", reason)

    def test_cpu_threshold_and_stalled_counter(self):
        with (patch.object(resources.time, "sleep") as sleep,
              patch.object(resources, "_cpu_times", side_effect=[(10, 100), (30, 200)] * 2
                           + [(20, 200), (20, 200)]),
              patch.object(resources, "_ram_mib", return_value=1024),
              patch.object(resources.shutil, "disk_usage") as disk):
            disk.return_value.free = 1024 ** 3
            self.assertEqual((1, ""), resources.capacity(".", 1, {"max_cpu_percent": 80}))
            self.assertIn("pressure", resources.capacity(".", 1, {"max_cpu_percent": 79})[1])
            self.assertIn("unavailable", resources.capacity(".", 1, {"max_cpu_percent": 100})[1])
            sleep.assert_called_with(0.05)

    def test_gpu_reading_uses_smallest_adapter_and_rejects_partial_data(self):
        with patch.object(resources.sys, "platform", "linux"), patch("subprocess.run") as run:
            run.return_value.stdout = b"8096\n256\n"
            self.assertEqual(256, resources._vram_mib())
            self.assertEqual(2, run.call_args.kwargs["timeout"])
            self.assertTrue(run.call_args.kwargs["check"])
            run.return_value.stdout = b"8096\nN/A\n"
            self.assertIsNone(resources.snapshot(".", gpu=True)["vram_mib"])
