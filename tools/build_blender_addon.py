#!/usr/bin/env python3
"""Builds the Viztus Blender add-on zip with the version in its name, e.g. public/blender/viztus-blender-0.3.1.zip,
and writes public/blender/latest.json, which the add-on reads to offer "Update". The version comes from
blender/viztus_blender/blender_manifest.toml (the one place to change it). Older zips are removed."""
import glob, json, os, re, sys, time, zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
src = root / "blender" / "viztus_blender"
out = root / "public" / "blender"
ver = re.search(r'^version\s*=\s*"([^"]+)"', (src / "blender_manifest.toml").read_text(), re.M).group(1)
init = (src / "__init__.py").read_text()
tup = tuple(int(x) for x in ver.split("."))
if f'"version": {tup}' not in init:
    sys.exit(f"bl_info version in __init__.py must be {tup} to match the manifest ({ver})")

files = ["blender_manifest.toml"] + sorted(p.name for p in src.glob("*.py"))
name = f"viztus-blender-{ver}.zip"
for old in glob.glob(str(out / "viztus-blender*.zip")):
    os.remove(old)
with zipfile.ZipFile(out / name, "w", zipfile.ZIP_DEFLATED) as z:
    for f in files:
        z.write(src / f, f)
(out / "latest.json").write_text(json.dumps({"version": ver, "file": name, "url": "https://viztus.com/blender/" + name}, indent=1) + "\n")
print(name, files)
