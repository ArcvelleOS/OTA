#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run with: python3 -m unittest"""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import check_feeds


def release(device="spes", flavor="gapps", date=1798535022):
    name = f"ArcvelleOS-vertex-official-{device}-20261230-{flavor}.zip"
    folder = f"vertex/{device}" + ("/vanilla" if flavor == "vanilla" else "")
    return {"branch": "vertex", "device": device, "flavor": flavor, "type": "official",
            "datetime": date, "version": "Vertex 1.3 Official",
            "files": [{"filename": name, "size": 10, "sha256": "a" * 64, "os_sdk_level": 37,
                       "os_patch_level": "2027-01-05",
                       "url": f"https://downloads.sourceforge.net/project/arcvelleos/{folder}/{name}"}]}


class CheckFeeds(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def put(self, path, content):
        path = self.root / path
        path.parent.mkdir(exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def errors(self, base=None):
        return check_feeds.check(self.root, base, online=False)[0]

    def test_good_feeds(self):
        self.put("spes/changelog.txt", "- New")
        self.put("spes/gapps.json", [release()])
        self.assertEqual(self.errors(), [])                     # one build type is enough
        self.put("spes/vanilla.json", [release(flavor="vanilla")])
        self.put("mi439/changelog.txt", "- New")
        self.put("mi439/vanilla.json", [])                      # no update offered
        (self.root / "__pycache__").mkdir()                     # left by running these tests
        self.assertEqual(self.errors(), [])

    def test_incomplete_folders(self):
        self.put("spes/changelog.txt", " \n")
        self.assertEqual(len(self.errors()), 2)                 # no feed, empty notes
        self.put("spes/gapps.json", "[{]")
        self.assertIn("spes/gapps.json", self.errors()[1])
        self.put("spes/gapps.json", {"device": "spes"})
        self.assertIn("must be a list", self.errors()[1])
        self.put("spes/gaps.json", [])
        self.assertTrue(any("never reads" in e for e in self.errors()))
        self.put("spes/changelog.txt", "x" * 70000)
        self.assertTrue(any("64 KiB" in e for e in self.errors()))

    def test_every_field_matters(self):
        self.put("spes/changelog.txt", "- New")
        for flavor in check_feeds.FLAVORS:
            good, other = release(flavor=flavor), release(device="sky", flavor=flavor)
            for key in good:
                wrong = "wrong" if key != "version" else 13
                for value in (None, wrong, other[key] if key in ("device", "files") else ""):
                    bad = copy.deepcopy(good)
                    bad[key] = value
                    self.assertTrue(list(check_feeds.check_entry(bad, "spes", flavor)), (key, value))
            for key in good["files"][0]:
                bad = copy.deepcopy(good)
                bad["files"][0][key] = None
                self.assertTrue(list(check_feeds.check_entry(bad, "spes", flavor)), key)
            self.assertTrue(list(check_feeds.check_entry(good, "sky", flavor)))
        self.assertTrue(list(check_feeds.check_entry(release(), "spes", "vanilla")))

    def git(self, *command):
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@t", *command],
                       check=True, capture_output=True)

    def test_every_commit_shows_added_and_dropped_devices(self):
        self.git("init", "-q")
        for path in ("spes/gapps.json", "spes/vanilla.json", "sky/gapps.json"):
            self.put(path, [])
        self.git("add", ".")
        self.git("commit", "-qm", "x")
        for path in ("spes/vanilla.json", "sky/gapps.json"):
            (self.root / path).unlink()
        self.put("mi439/vanilla.json", [])
        self.put("mi439/other.json", [])
        self.assertEqual(list(check_feeds.report(self.root, "HEAD")), [
            "- Official: mi439 (vanilla), spes (gapps)",
            "- Added: mi439 (vanilla)",
            "- Dropped, now Official only if signed with our keys: sky (gapps), spes (vanilla)"])
        # After a force push the commit before is unknown.
        self.assertEqual(len(list(check_feeds.report(self.root, "0" * 40))), 1)

    def test_dates_never_go_back(self):
        git = self.git
        git("init", "-q")
        self.put("spes/changelog.txt", "- New")
        self.put("spes/gapps.json", [release(date=200)])
        git("add", ".")
        git("commit", "-qm", "x")
        self.put("spes/gapps.json", [release(date=100)])
        self.assertIn("older than", self.errors("HEAD")[0])
        self.put("spes/gapps.json", [release(date=300)])
        self.assertEqual(self.errors("HEAD"), [])


if __name__ == "__main__":
    unittest.main()
