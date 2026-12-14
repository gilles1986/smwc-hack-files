"""Build `file_names.json`: what each SMW Central hack's files are called, and the
checksum of the ROM its patch makes.

    python tools/build_file_names.py

A streamer's ROM is usually named like the patch they downloaded (`titan2_1.1.smc`),
not like the hack (`Titan Mario 2`). This records, per hack, the name of its zip and of
every patch or ROM inside it.

A BPS patch ends with the CRC32 of the ROM it produces, so no ROM is patched and none is
needed: the zip's table of contents and the patches in it are read with HTTP range requests,
into memory, and thrown away. One request at a time, well apart, and it backs off when SMW
Central says so. What was found is kept in `cache/zips.json`, so a zip is read once: a run
only reads the zips that are new.

GitHub Actions runs it daily and commits what changed.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "cache", "zips.json")
OUTPUT = os.path.join(ROOT, "file_names.json")
MANIFEST = os.path.join(ROOT, "manifest.json")
SCHEMA_VERSION = 1
# Where the Watcher fetches the file from. A fork publishes its own.
PUBLISHED = ("https://raw.githubusercontent.com/%s/main/file_names.json"
             % os.environ.get("GITHUB_REPOSITORY", "gilles1986/smwc-hack-files"))
KEEP = 0.9                # fewer hacks than this share of yesterday's means a broken list
LIST_URL = "https://www.smwcentral.net/ajax.php?a=getsectionlist&s=smwhacks&n=%d&o=date&u=%d&d=asc"
USER_AGENT = "kaizo-watcher/2.0 (+stream overlay)"
LIST_PAUSE = 3.0          # the API says one request per window
ZIP_PAUSE = 0.8
TAIL = 16 * 1024          # holds the table of contents of nearly every hack's zip
EXTENSIONS = (".bps", ".ips", ".smc", ".sfc")
MAX_PATCH = 16 << 20
CLEAN_SMW = "b19ed489"    # the unpatched game says nothing about a hack


def fetch(url: str, headers=None):
    """One polite request: (body, response headers). Waits and tries again on 429 and 5xx."""
    request = urllib.request.Request(url, headers=dict({"User-Agent": USER_AGENT}, **(headers or {})))
    for wait in (30, 90, 300, None):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read(), response.headers
        except urllib.error.HTTPError as exc:
            if wait is None or (exc.code != 429 and exc.code < 500):
                raise
            pause = int(exc.headers.get("Retry-After") or wait)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if wait is None:
                raise
            pause = wait
        print("  refused or unreachable; waiting %d s" % pause, flush=True)
        time.sleep(pause)


class RemoteZip(io.RawIOBase):
    """A file on a web server that `zipfile` can read the table of contents of.

    The end of the file is fetched first; anything before it only if asked for.
    """

    def __init__(self, url: str):
        self.url = url
        body, headers = fetch(url, {"Range": "bytes=-%d" % TAIL})
        total = re.search(r"/(\d+)\s*$", headers.get("Content-Range") or "")
        self.size = int(total.group(1)) if total else len(body)
        self.start, self.data = self.size - len(body), body
        self.position = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        self.position = offset + (0, self.position, self.size)[whence]
        return self.position

    def readinto(self, buffer):
        if self.position < self.start:
            time.sleep(ZIP_PAUSE)
            body, _ = fetch(self.url, {"Range": "bytes=%d-%d" % (self.position, self.start - 1)})
            if len(body) != self.start - self.position:
                raise OSError("the server did not send the range asked for")
            self.start, self.data = self.position, body + self.data
        chunk = self.data[self.position - self.start:][:len(buffer)]
        buffer[:len(chunk)] = chunk
        self.position += len(chunk)
        return len(chunk)


def stem(path: str) -> str:
    return os.path.splitext(path.replace("\\", "/").rsplit("/", 1)[-1])[0].strip()


def zip_stem(url: str) -> str:
    return stem(urllib.parse.unquote(urllib.parse.urlsplit(url).path))


def target_checksum(patch: bytes):
    """The CRC32 of the ROM a BPS patch makes, from its footer; None for a damaged one."""
    if (len(patch) < 16 or patch[:4] != b"BPS1"
            or zlib.crc32(patch[:-4]) != int.from_bytes(patch[-4:], "little")):
        return None
    return "%08x" % int.from_bytes(patch[-8:-4], "little")


def read_zip(url: str) -> dict:
    """{"names": the stems of the patches and ROMs inside, "crc": the ROMs they are}."""
    names, checksums = set(), set()
    with zipfile.ZipFile(RemoteZip(url)) as bundle:
        for info in bundle.infolist():
            lower = info.filename.lower()
            if info.filename.startswith("__MACOSX/") or not lower.endswith(EXTENSIONS):
                continue
            if stem(info.filename):
                names.add(stem(info.filename))
            if lower.endswith((".smc", ".sfc")):
                checksums.add("%08x" % info.CRC)
            elif lower.endswith(".bps") and info.file_size <= MAX_PATCH and not info.flag_bits & 1:
                try:
                    checksum = target_checksum(bundle.read(info))
                except (NotImplementedError, zlib.error, zipfile.BadZipFile):
                    checksum = None            # an unusual compression: the name still counts
                if checksum:
                    checksums.add(checksum)
    return {"names": sorted(names), "crc": sorted(checksums - {CLEAN_SMW})}


def read_json(path: str, fallback):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return fallback


def write_json(path: str, data, **options) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, **options)
    os.replace(path + ".tmp", path)


def catalogue() -> dict:
    """{hack id: download url} of every moderated and waiting hack."""
    out = {}
    for waiting in (0, 1):
        page, last = 1, 1
        while page <= last:
            body, _ = fetch(LIST_URL % (page, waiting))
            answer = json.loads(body.decode("utf-8"))
            last = answer.get("last_page") or 1
            for record in answer.get("data", []):
                if record.get("id") and record.get("download_url"):
                    out[str(record["id"])] = record["download_url"]
            print("list u=%d page %d/%d" % (waiting, page, last), flush=True)
            page += 1
            time.sleep(LIST_PAUSE)
    return out


def publish(hacks: dict) -> bool:
    """Write the file and its manifest. False when nothing but the date would change."""
    if read_json(OUTPUT, {}).get("hacks") == hacks and os.path.isfile(MANIFEST):
        return False
    built = date.today().isoformat()
    write_json(OUTPUT, {"built": built, "hacks": hacks}, separators=(",", ":"))
    with open(OUTPUT, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    write_json(MANIFEST, {"schema_version": SCHEMA_VERSION, "built": built, "hacks": len(hacks),
                          "url": PUBLISHED, "sha256": digest}, indent=2)
    return True


def main() -> int:
    urls = catalogue()
    before = len(read_json(OUTPUT, {}).get("hacks", {}))
    if not urls or len(urls) < before * KEEP:
        print("SMW Central listed %d hacks, the published file has %d: nothing written"
              % (len(urls), before))
        return 1
    contents = read_json(CACHE, {})                   # download url -> what read_zip found
    failed = {}
    todo = [url for url in urls.values() if url not in contents]
    print("%d hacks, %d zips to read" % (len(urls), len(todo)), flush=True)
    for number, url in enumerate(todo, 1):
        try:
            contents[url] = read_zip(url)
        except (urllib.error.HTTPError, zipfile.BadZipFile, OSError, ValueError) as exc:
            failed[url] = "%s: %s" % (type(exc).__name__, exc)
            print("  failed %s (%s)" % (url, failed[url]), flush=True)
            if getattr(exc, "code", None) in (403, 429):
                print("stopping: SMW Central refuses; run again later", flush=True)
                break
        if number % 50 == 0 or number == len(todo):
            write_json(CACHE, contents, indent=0, sort_keys=True)
            print("zips %d/%d" % (number, len(todo)), flush=True)
        time.sleep(ZIP_PAUSE)
    current = set(urls.values())
    write_json(CACHE, {url: found for url, found in contents.items() if url in current},
               indent=0, sort_keys=True)

    hacks = {}
    for hack_id, url in sorted(urls.items(), key=lambda pair: int(pair[0])):
        found = contents.get(url) or {}
        names = [zip_stem(url)]
        names += [name for name in found.get("names", []) if name not in names]
        hacks[hack_id] = {"names": names, "crc": found.get("crc", [])}
    print("%s: %d hacks, %d zips not read"
          % ("published" if publish(hacks) else "unchanged", len(hacks), len(failed)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
