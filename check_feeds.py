#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Lists the official devices, and checks every feed and release note with the rules of the
Updater app.

A mistake in a feed does not show an error on the phone, the update just never appears.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

FLAVORS = ("gapps", "vanilla")
MAX_BYTES = 64 * 1024
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")


def check_entry(entry, device, flavor):
    """Yields what is wrong with one release. Same rules as ReleaseChannel.kt."""
    branch, kind = entry.get("branch"), entry.get("type")
    if entry.get("device") != device:
        yield f"device is {entry.get('device')!r}, the folder is {device!r}"
    if entry.get("flavor") != flavor:
        yield f"flavor is {entry.get('flavor')!r}, the file is for {flavor!r}"
    if kind not in ("official", "stable"):
        yield f"type is {kind!r}, not official or stable"
    if not isinstance(branch, str) or not NAME.fullmatch(branch):
        yield f"invalid branch {branch!r}"
    if type(entry.get("datetime")) is not int or entry["datetime"] <= 0:
        yield "datetime is not a build date in seconds"
    if not isinstance(entry.get("version"), str) or not entry["version"].strip():
        yield "version is missing"
    files = entry.get("files")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        yield "needs exactly one file"
        return
    file = files[0]
    name = file.get("filename")
    pattern = (re.escape(f"ArcvelleOS-{branch}-{kind}-") + r"(?:[A-Za-z0-9_.]+-)?" +
               re.escape(device) + r"-[0-9]{8}" + re.escape(f"-{flavor}.zip"))
    if not isinstance(name, str) or not re.fullmatch(pattern, name):
        yield f"file name {name!r} does not match this device and flavor"
    folder = f"{branch}/{device}" + ("/vanilla" if flavor == "vanilla" else "")
    expected = f"https://downloads.sourceforge.net/project/arcvelleos/{folder}/{name}"
    if file.get("url") != expected:
        yield f"url must be {expected}"
    if not re.fullmatch(r"[0-9a-f]{64}", str(file.get("sha256"))):
        yield "sha256 is not 64 lowercase hex digits"
    if type(file.get("size")) is not int or file["size"] <= 0:
        yield "size is missing"
    if type(file.get("os_sdk_level")) is not int:
        yield "os_sdk_level is missing"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", str(file.get("os_patch_level"))):
        yield "os_patch_level is not a date"


def read(path):
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise ValueError("larger than 64 KiB, the app does not load it")
    return data.decode("utf-8")


def previous(root, path, base):
    """The feed before this change, or None."""
    result = subprocess.run(["git", "-C", str(root), "show", f"{base}:{path.relative_to(root)}"],
                            capture_output=True, check=False)
    try:
        return json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError:
        return None


def official(root, commit=None):
    """Builds that phones show as Official, as "device (flavor)". None for an unknown commit."""
    if commit is None:
        paths = [path.relative_to(root).as_posix() for path in root.glob("*/*.json")]
    else:
        result = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "--name-only", commit],
                                capture_output=True, text=True, check=False)
        if result.returncode:
            return None
        paths = result.stdout.splitlines()
    found = (re.fullmatch(f"({NAME.pattern})/({'|'.join(FLAVORS)})\\.json", path) for path in paths)
    return {f"{match[1]} ({match[2]})" for match in found if match}


def report(root, base=None):
    """Yields what this change does to the badge in About phone."""
    now, before = official(root), official(root, base) if base else None
    lists = {"Official": now}
    if before is not None:
        lists |= {"Added": now - before, "Dropped, now Official only if signed with our keys": before - now}
    for title, builds in lists.items():
        yield f"- {title}: {', '.join(sorted(builds)) or 'none'}"


def remote_size(url):
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "ArcvelleOS-feed-check"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return int(response.headers.get("Content-Length") or -1)


def check(root, base=None, online=True):
    """Returns (errors, warnings)."""
    errors, warnings = [], []
    devices = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith((".", "__")))
    for folder in devices:
        device = folder.name
        if not NAME.fullmatch(device):
            errors.append(f"{device}: invalid device name")
        feeds = [folder / f"{flavor}.json" for flavor in FLAVORS]
        if not any(feed.exists() for feed in feeds):
            errors.append(f"{device}: needs gapps.json or vanilla.json")
        for extra in sorted(folder.iterdir()):
            if extra not in feeds and extra.name != "changelog.txt":
                errors.append(f"{device}/{extra.name}: the app never reads this file")
        notes = folder / "changelog.txt"
        try:
            if not read(notes).strip():
                errors.append(f"{device}/changelog.txt: empty")
        except FileNotFoundError:
            errors.append(f"{device}: changelog.txt is missing")
        except ValueError as error:
            errors.append(f"{device}/changelog.txt: {error}")
        for flavor, feed in zip(FLAVORS, feeds):
            if not feed.exists():
                continue
            where = f"{device}/{feed.name}"
            try:
                entries = json.loads(read(feed))
            except ValueError as error:
                errors.append(f"{where}: {error}")
                continue
            if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
                errors.append(f"{where}: must be a list of releases")
                continue
            problems = [p for entry in entries for p in check_entry(entry, device, flavor)]
            errors += [f"{where}: {problem}" for problem in problems]
            if problems:
                continue
            old = previous(root, feed, base) if base else None
            dates = [e["datetime"] for e in old if isinstance(e, dict) and "datetime" in e] \
                if isinstance(old, list) else []
            if dates and entries and max(e["datetime"] for e in entries) < max(dates):
                errors.append(f"{where}: older than the release it replaces")
            for entry in entries if online else ():
                file = entry["files"][0]
                try:
                    size = remote_size(file["url"])
                    if size != file["size"]:
                        errors.append(f"{where}: the ZIP on SourceForge has {size} bytes, not {file['size']}")
                except urllib.error.HTTPError as error:
                    # SourceForge refuses some servers. Only a missing file is certainly wrong.
                    (errors if error.code == 404 else warnings).append(
                        f"{where}: SourceForge answered {error.code} for {file['filename']}")
                except OSError as error:
                    warnings.append(f"{where}: could not reach SourceForge ({error})")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="commit to compare release dates with")
    parser.add_argument("--offline", action="store_true", help="do not look at SourceForge")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    print(*report(root, args.base), "", sep="\n")
    errors, warnings = check(root, args.base, not args.offline)
    for warning in warnings:
        print("- warning:", warning)
    for error in errors:
        print("- error:", error)
    print("\nFeeds have problems" if errors else "Feeds are fine")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
