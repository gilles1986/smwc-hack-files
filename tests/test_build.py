"""What the daily build reads from a zip, and what it refuses to publish."""

import io
import json
import os
import sys
import tempfile
import unittest
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import build_file_names as build  # noqa: E402

URL = "https://dl.smwcentral.net/1/Tortured%20Souls%203%201.2.zip"


class Reading(unittest.TestCase):
    def test_the_target_checksum_of_a_patch(self):
        body = (b"BPS1" + bytes(8) + (0xB19ED489).to_bytes(4, "little")
                + (0x0294D902).to_bytes(4, "little"))
        patch = body + zlib.crc32(body).to_bytes(4, "little")
        self.assertEqual(build.target_checksum(patch), "0294d902")
        self.assertIsNone(build.target_checksum(patch[:-1] + b"x"))

    def test_zip_name_and_stem(self):
        self.assertEqual(build.zip_stem(URL), "Tortured Souls 3 1.2")
        self.assertEqual(build.stem("folder/titan2_1.1.bps"), "titan2_1.1")


class Publishing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        for name, value in (("CACHE", "cache/zips.json"), ("OUTPUT", "file_names.json"),
                            ("MANIFEST", "manifest.json")):
            patcher = mock.patch.object(build, name, os.path.join(self.root, value))
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (mock.patch.object(build.time, "sleep"),
                        mock.patch("sys.stdout", new_callable=io.StringIO)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_with(self, urls, found=None):
        with mock.patch.object(build, "catalogue", return_value=urls), \
                mock.patch.object(build, "read_zip",
                                  return_value=found or {"names": ["x"], "crc": ["0294d902"]}):
            return build.main()

    def read(self, name):
        with open(os.path.join(self.root, name), "rb") as handle:
            return handle.read()

    def test_the_manifest_names_the_published_file(self):
        self.assertEqual(self.run_with({"1": URL}), 0)
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(manifest["sha256"],
                         build.hashlib.sha256(self.read("file_names.json")).hexdigest())
        self.assertEqual(manifest["hacks"], 1)
        self.assertTrue(manifest["url"].endswith("/main/file_names.json"))

    def test_nothing_new_changes_nothing(self):
        self.run_with({"1": URL})
        before = self.read("file_names.json"), self.read("manifest.json")
        with mock.patch.object(build, "date") as day:
            day.today.return_value.isoformat.return_value = "2999-01-01"
            self.run_with({"1": URL})
        self.assertEqual((self.read("file_names.json"), self.read("manifest.json")), before)

    def test_a_list_that_lost_hacks_is_not_published(self):
        self.run_with({str(n): URL + str(n) for n in range(10)})
        before = self.read("file_names.json"), self.read("cache/zips.json")
        self.assertEqual(self.run_with({"1": URL + "1"}), 1)
        self.assertEqual((self.read("file_names.json"), self.read("cache/zips.json")), before)


if __name__ == "__main__":
    unittest.main()
