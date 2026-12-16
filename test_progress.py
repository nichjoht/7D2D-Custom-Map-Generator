import importlib.machinery
from pathlib import Path
import tempfile
import threading
import time
import unittest
import zlib
from unittest.mock import MagicMock, patch

m = importlib.machinery.SourceFileLoader(
    "mapmaker", str(Path(__file__).with_name("MapMaker.pyw"))).load_module()


class ProgressTests(unittest.TestCase):
    def test_completion_is_accepted_before_shutdown_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder)
            managed = job / "7DaysToDie_Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(b"test")
            (job / "7DaysToDie.exe").touch()
            (job / "serverconfig.xml").touch()
            (job / "bridge.ready").touch()
            (job / "world.ready").write_text("Preview")
            (job / "game.log").write_text(
                "NullReferenceException: teardown\n at GameManager+<createWorld>.MoveNext()\n")
            process = MagicMock()
            process.__enter__.return_value = process
            process.poll.side_effect = [None, 0, 0]
            process.returncode = 0
            cancel = MagicMock()
            cancel.is_set.return_value = cancel.wait.return_value = False
            stages = []
            with patch.object(m, "SUPPORTED_ASSEMBLY", m.hashlib.sha256(b"test").hexdigest()), \
                    patch.object(m, "stage_game", return_value=job / "server.xml"), \
                    patch.object(m.subprocess, "Popen", return_value=process), \
                    patch.object(m, "verify_world") as verify:
                result = m.generate(job, job, "test", 8192, [""] * 4, cancel, stages.append)
                self.assertEqual(result, job / "GeneratedWorlds" / "Preview")
                verify.assert_called_once_with(result, "test", 8192, stages.append, cancel)
                process.terminate.assert_not_called()

    def test_engine_failure_is_reported_but_prefab_warnings_are_not(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "game.log"
            self.assertIsNone(m.generation_failure(log))
            log.write_text("EXC PrefabLoadError: Skipping loading of active block data\n"
                           "NullReferenceException: Object reference not set\n"
                           " at Prefab.readTriggerData()\n at Prefab.Load()\n")
            self.assertIsNone(m.generation_failure(log))
            log.write_text("NullReferenceException: Object reference not set\n"
                           " at WeatherManager.InitParticles()\n"
                           " at GameManager+<createWorld>d__217.MoveNext()\n")
            self.assertIn("WeatherManager", m.generation_failure(log))

    def test_file_verification_reports_work_and_detects_corruption(self):
        with tempfile.TemporaryDirectory() as folder:
            world = Path(folder)
            for name in m.OUTPUT[:-1]:
                (world / name).write_bytes(b"12345678")
            (world / "map_info.xml").write_text(
                '<MapInfo><property name="HeightMapSize" value="2,2"/>'
                '<property class="Generation"><property name="Seed" value="test"/>'
                '</property></MapInfo>')
            (world / "checksums.txt").write_text("\n".join(
                f"{name}={zlib.crc32((world / name).read_bytes())}" for name in m.OUTPUT[:-1]))
            stages = []
            m.verify_world(world, "test", 2, stages.append)
            self.assertIn("(14/14)", stages[-1])
            (world / "biomes.png").write_bytes(b"corrupt!")
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                m.verify_world(world, "test", 2)
            canceled = threading.Event()
            canceled.set()
            with self.assertRaises(InterruptedError):
                m.verify_world(world, "test", 2, cancel=canceled)
            with self.assertRaises(InterruptedError):
                m.build_preview(world, 2, cancel=canceled)

    def test_ui_shows_elapsed_time_stalled_stage_and_bounded_history(self):
        app = m.App()
        app.withdraw()
        try:
            app.set_busy(True, generating=True)
            app.record_status("Planning roads")
            app.operation_started = time.monotonic() - 130
            app.stage_started = time.monotonic() - 125
            app.poll()
            self.assertIn("Elapsed: 2:10", app.status.get())
            self.assertIn("No new stage update", app.status.get())
            self.assertEqual(str(app.stop["state"]), "normal")
            for i in range(350):
                app.record_status(f"Stage {i}")
            self.assertLessEqual(int(app.history.index("end-1c").split(".")[0]), 300)
            self.assertIn("Stage 349", app.history.get("1.0", "end"))
            app.cancel_generation()
            self.assertTrue(app.cancel.is_set())
            self.assertIn("Canceling", app.status.get())
            app.messages.put(("status", "Generation canceled."))
            app.messages.put(("idle", None))
            app.poll()
            self.assertEqual(app.status.get(), "Generation canceled.")
            self.assertFalse(app.busy)
            self.assertEqual(str(app.stop["state"]), "disabled")
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
