# smwc-hack-files

What the files of every SMW Central hack are called, and the CRC32 of the ROM its
patch makes. [Game Watcher](https://saphros.de/game-watcher) reads it to recognise
a ROM that was not renamed, or was.

Rebuilt daily by GitHub Actions. No patch or ROM is stored: the zip's table of
contents and the checksum at the end of each BPS patch are read with HTTP range
requests.

| File | |
| --- | --- |
| `file_names.json` | `{"built": date, "hacks": {id: {"names": [...], "crc": [...]}}}` |
| `manifest.json` | where that file is, and its SHA-256 |
| `cache/zips.json` | what each zip held, so that it is read only once |

To run it yourself (Python 3.9 or newer, no packages):

    python tools/build_file_names.py
