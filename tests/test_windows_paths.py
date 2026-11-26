import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_platform.contracts import PlatformError
from agent_platform.workspace import permitted
from agent_platform.snapshots import inventory, copy_workspace


@unittest.skipUnless(os.name == "nt", "Windows path semantics")
class WindowsPathTest(unittest.TestCase):
    def test_rejects_alternate_streams_and_ambiguous_names(self):
        with tempfile.TemporaryDirectory() as directory:
            for relative in ("data.txt:stream", "folder:stream/file.txt", "NUL", "CON.txt", "file.", "file ",
                             r"folder\NUL", r"folder.\file", r"folder \file", "COM¹.txt"):
                with self.subTest(relative=relative), self.assertRaises(PlatformError) as caught:
                    permitted(Path(directory), relative)
                self.assertEqual(caught.exception.code, "FORBIDDEN")

    def test_rejects_drive_relative_and_rooted_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in (root.drive + "relative.txt", r"\rooted.txt", r"\\server\share\file", "../outside"):
                with self.subTest(relative=relative), self.assertRaises(PlatformError):
                    permitted(root, relative)

    def test_allows_unicode_spaces_and_normal_relative_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(permitted(root, "目录/file name.txt"), root / "目录" / "file name.txt")

    def test_rejects_junction_even_when_target_stays_inside_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.mkdir()
            link = root / "junction"
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            try:
                with self.assertRaises(PlatformError):
                    permitted(root, "junction/file.txt")
                with self.assertRaises(PlatformError):
                    inventory(root)
                with self.assertRaises(PlatformError):
                    copy_workspace(root, root / "copy")
            finally:
                link.rmdir()
