"""Wave 2a tests for secure `run.resume_image` RPC and greeting record resume URL fields."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
_ENGINE = _ROOT / "engine"
if str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from hosting_sidecar import server as sidecar_server  # noqa: E402
import state_paths  # noqa: E402


class TestWave2aResumeImageRpc(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env_patch = mock.patch.dict(
            os.environ,
            {state_paths.STATE_DIR_ENV: self._tmp.name},
            clear=False,
        )
        self._env_patch.start()
        self.srv = sidecar_server.SidecarServer(
            bearer_token="a" * 64,
            auto_start_monitor=False,
        )

    def tearDown(self) -> None:
        try:
            self.srv.shutdown()
        except Exception:
            pass
        self._env_patch.stop()
        self._tmp.cleanup()

    def test_run_resume_image_reads_cached_webp_and_blocks_outside_paths(self) -> None:
        cache_dir = state_paths.resume_capture_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        sample_bytes = b"RIFF\x10\x00\x00\x00WEBPVP8 "
        img_path = cache_dir / "resume_demo_001.webp"
        img_path.write_bytes(sample_bytes)

        ok_res = self.srv._rpc_run_resume_image({"path": str(img_path)})
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["mime_type"], "image/webp")
        self.assertEqual(ok_res["byte_size"], len(sample_bytes))
        expected_b64 = base64.b64encode(sample_bytes).decode("ascii")
        self.assertEqual(ok_res["data_url"], f"data:image/webp;base64,{expected_b64}")

        # Missing file returns not_found
        missing = self.srv._rpc_run_resume_image({"path": str(cache_dir / "nonexistent.webp")})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["code"], "not_found")

        # Disallowed path outside resume-capture-cache is rejected
        outside = Path(self._tmp.name) / "secret.webp"
        outside.write_bytes(sample_bytes)
        blocked = self.srv._rpc_run_resume_image({"path": str(outside)})
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "path_not_allowed")

        # Disallowed file extension is rejected
        bad_ext = cache_dir / "notes.txt"
        bad_ext.write_text("hello", encoding="utf-8")
        ext_blocked = self.srv._rpc_run_resume_image({"path": str(bad_ext)})
        self.assertFalse(ext_blocked["ok"])
        self.assertEqual(ext_blocked["code"], "path_not_allowed")


if __name__ == "__main__":
    unittest.main()
