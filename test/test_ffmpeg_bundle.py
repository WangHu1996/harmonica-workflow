import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core import ffmpeg


class FFmpegBundleTest(unittest.TestCase):
    def test_platform_bundle_unpacks_once_and_uses_the_matching_architecture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            matching = root / f"ffmpeg-{ffmpeg.VERSION}-linux-arm64.zip"
            with ZipFile(matching, "w") as bundle:
                bundle.writestr("ffmpeg", b"arm64 test executable")
                bundle.writestr("extra.txt", "upstream metadata")
            with ZipFile(root / f"ffmpeg-{ffmpeg.VERSION}-linux-x64.zip", "w") as bundle:
                bundle.writestr("ffmpeg", b"x64 test executable")
            with (patch.dict(os.environ, clear=True),
                  patch.object(ffmpeg, "BUNDLES", root),
                  patch.object(ffmpeg, "_cache_root", return_value=root / "cache"),
                  patch.object(ffmpeg.sys, "platform", "linux"),
                  patch.object(ffmpeg.platform, "machine", return_value="aarch64")):
                executable = Path(ffmpeg.ffmpeg())
                self.assertEqual(executable.read_bytes(), b"arm64 test executable")
                self.assertEqual(list(executable.parent.iterdir()), [executable])
                with patch.object(ZipFile, "open", side_effect=AssertionError("cache should be reused")):
                    self.assertEqual(Path(ffmpeg.ffmpeg()), executable)
                with patch.dict(os.environ, {"FFMPEG": "custom-ffmpeg"}):
                    self.assertEqual(ffmpeg.ffmpeg(), "custom-ffmpeg")

    def test_missing_bundle_uses_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, clear=True):
            with (patch.object(ffmpeg, "ROOT", Path(tmp)),
                  patch.object(ffmpeg, "BUNDLES", Path(tmp)),
                  patch.object(ffmpeg.shutil, "which", return_value="system-ffmpeg")):
                self.assertEqual(ffmpeg.ffmpeg(), "system-ffmpeg")
