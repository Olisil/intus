#!/usr/bin/env python3
"""
Intus GPU worker: turns uploaded 360 video, ordinary video (phone, D5 render) or photos into a published walkable tour.

It talks only to Intus admin (Probe) over HTTPS with the worker key; it never needs storage keys.
  1. claims a queued job (or the job it was started for)
  2. downloads the uploaded files
  3. runs the Spirula steps from recipes/<version>.json: frames, masks, cameras, depth, training
  4. runs tools/publish_tour.py (crop, level, SOG, collision, rooms)
  5. uploads the tour files and reports done
Along the way it sends a preview picture per step (previews.py), shown on the tour page.

A finished splat can be published as it is: upload its splat.ply with the images.bin of its dataset
(sparse/0) and, when Spirula wrote one, scene_transform.json. Steps 3 is then skipped.

Modes
  python worker.py poll              keep claiming jobs for this image's Spirula version (any machine with a GPU)
  python worker.py once [--job ID]   one job, then exit
  (handler.py runs `once` for a GPU-cloud request; see README.md)

Environment
  INTUS_API          https://cloud.viztus.com/app/api/intus-worker
  INTUS_WORKER_KEY   the same value as the secret INTUS_WORKER_KEY on Probe
  SPIRULA_VERSION    e.g. v2026.11.12 (set in the image)
  SPIRULA            path to the spirula binary (default /opt/spirula/spirula)
  SPIRULA_MODELS     folder with the SAM / Grounding DINO weights (default: Spirula's cache)
  WORKER_NAME        shown in Intus admin (default: host name)
  WORK_DIR           scratch space (default /work); needs room for the video plus ~3x for frames
  KEEP_WORK=1        keep the scratch folder after a job (for debugging)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

import previews

HERE = Path(__file__).resolve().parent
TOOLS = Path(os.environ["INTUS_TOOLS"]) if os.environ.get("INTUS_TOOLS") else HERE.parent / "tools"
sys.path.insert(0, str(TOOLS))
import publish_tour as pt  # noqa: E402  (camera and PLY readers for the previews)
API = os.environ.get("INTUS_API", "https://cloud.viztus.com/app/api/intus-worker").rstrip("/")
KEY = os.environ.get("INTUS_WORKER_KEY", "")
VERSION = os.environ.get("SPIRULA_VERSION", "")
SPIRULA = os.environ.get("SPIRULA", "/opt/spirula/spirula")
# Model weights Spirula fetches into its cache; the image downloads them ahead (see Dockerfile).
MODELS = os.environ.get("SPIRULA_MODELS") or str(Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "spirula-studio" / "models")
NAME = os.environ.get("WORKER_NAME") or f"{socket.gethostname()}-{os.getpid()}"
WORK = Path(os.environ.get("WORK_DIR", "/work"))
PART = 32 * 1024 * 1024          # output parts (Probe accepts single files up to 90 MB)
SINGLE_MAX = 80 * 1024 * 1024
# What a published tour holds. Tested on Hemma (3M splats trained): thinned to 19 MB (37%) plain walls went blotchy
# and fine detail was lost; at about 30 MB (58%) it was close to the whole splat. The light version for phones was
# clearly better at 500k than at 330k. Adaptive thinning (--thin adaptive) was blurrier than uniform at both sizes.
MAX_MB = 32          # full version, about 2 million splats
LITE_MAX = 600_000   # light version
SPLAT = re.compile(r"\.ply$", re.I)
CAMERA_FILES = {"images.bin", "images.txt", "cameras.bin", "cameras.txt", "points3D.bin", "points3D.txt", "gauge.txt", "scene_transform.json"}
VIDEO = re.compile(r"\.(osv|insv|360|mp4|mov|m4v|mkv|avi|lrv)$", re.I)
PHOTO = re.compile(r"\.(jpe?g|png|tiff?|heic|dng|webp)$", re.I)
# Share of the whole job each step stands for, for one progress bar.
WEIGHTS = {"frames": 0.08, "masks": 0.12, "cameras": 0.15, "depth": 0.08, "training": 0.47, "tour": 0.07, "upload": 0.03}

S = requests.Session()
S.headers["authorization"] = f"Bearer {KEY}"


class Cancelled(Exception):
    pass


def api(method: str, op: str, **kw):
    for attempt in range(6):
        try:
            r = S.request(method, f"{API}/{op}", timeout=kw.pop("timeout", 120), **kw)
            if r.status_code >= 500:
                raise requests.HTTPError(f"{r.status_code} {r.text[:200]}")
            return r
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
            if attempt == 5:
                raise
            time.sleep(3 * (attempt + 1))
            print(f"  retrying {op}: {e}", flush=True)


# ------------------------------------------------------------------ reporting

class Reporter:
    """Sends progress and the newest log lines every 15 s; learns whether the job was cancelled."""

    def __init__(self, job: dict):
        self.job, self.step, self.frac, self.lines = job, "frames", 0.0, []
        self.cancelled = False
        self.lock = threading.Lock()
        self.stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def overall(self) -> float:
        done = 0.0
        for k, w in WEIGHTS.items():
            if k == self.step:
                return min(0.99, done + w * max(0.0, min(1.0, self.frac)))
            done += w
        return 0.99

    def log(self, line: str):
        line = line.rstrip()
        if not line:
            return
        print(line, flush=True)
        with self.lock:
            self.lines.append(line[-400:])

    def set(self, step: str, frac: float = 0.0):
        self.step, self.frac = step, frac
        self.log(f"== {step}")
        self.flush()

    def flush(self):
        with self.lock:
            text, self.lines = "\n".join(self.lines[-60:]), []
        try:
            r = api("POST", "progress", json={"job": self.job["id"], "worker": NAME, "step": self.step, "progress": self.overall(), "log": text})
            if r.ok and r.json().get("cancel"):
                self.cancelled = True
        except Exception as e:  # progress is best effort
            print(f"  progress not sent: {e}", flush=True)

    def _loop(self):
        while not self.stop.wait(15):
            self.flush()

    def check(self):
        if self.cancelled:
            raise Cancelled()


def run(argv: list[str], rep: Reporter, cwd: Path | None = None, total: int | None = None):
    """Runs a command, streams its output to the log, reads 'n/total' progress and stops it when the job is cancelled."""
    rep.log("$ " + " ".join(argv))
    p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                         start_new_session=True, errors="replace")
    frac_re = re.compile(r"(\d+)\s*/\s*(\d+)")
    result = ""
    for line in p.stdout:  # type: ignore[union-attr]
        rep.log(line)
        if "RESULT:" in line:
            result = line.split("RESULT:", 1)[1].strip()
        for a, b in frac_re.findall(line.replace(",", "")):
            a, b = int(a), int(b)
            if b > 0 and a <= b and (total is None or b == total):
                rep.frac = a / b
        if rep.cancelled:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(30)
            raise Cancelled()
    code = p.wait()
    if code != 0:
        raise RuntimeError(f"{Path(argv[0]).name} {argv[1] if len(argv) > 1 else ''} stopped with code {code}" + (f" ({result})" if result else ""))


# ------------------------------------------------------------------ recipe

def fill(template: list, v: dict) -> list[str]:
    """{name} is replaced; an item '{?flag:text}' is kept only when v[flag] is true (or non-empty);
    an item '{@name}' becomes the list v[name] (several arguments, or none)."""
    out = []
    for item in template:
        m = re.fullmatch(r"\{@(\w+)\}", item)
        if m:
            out.extend(str(x) for x in v.get(m.group(1), []))
            continue
        m = re.fullmatch(r"\{\?(\w+):(.*)\}", item)
        if m:
            if not v.get(m.group(1)):
                continue
            item = m.group(2)
        out.append(item.format(**v))
    return out


def video_fps(path: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
        a, b = r.stdout.strip().split("/")
        return float(a) / float(b) if float(b) else 30.0
    except Exception:
        return 30.0


def is_360_video(path: Path) -> bool:
    """A 360 camera's file (Osmo 360 .osv, Insta360 .insv/.360), or a film with two video streams (two lenses in one file),
    or a 2:1 equirectangular picture. Everything else (a phone, a render from D5...) is an ordinary perspective film."""
    if path.suffix.lower() in (".osv", ".insv", ".360"):
        return True
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                            "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
        streams = json.loads(r.stdout or "{}").get("streams", [])
        if len(streams) >= 2:
            return True
        if streams and streams[0].get("height"):
            return abs(streams[0]["width"] / streams[0]["height"] - 2.0) < 0.05
    except Exception:
        pass
    return False


def image_dirs(root: Path) -> list[Path]:
    """Every folder under root that holds images directly (one per camera / lens)."""
    dirs = sorted({p.parent for p in root.rglob("*") if p.is_file() and PHOTO.search(p.name)})
    return dirs


def summary(root: Path) -> list[str]:
    """One line per folder: how many files of each kind, for the log."""
    out = []
    if not root.exists():
        return [f"{root.name}/: missing"]
    for d in sorted({p.parent for p in root.rglob("*") if p.is_file()}):
        kinds: dict[str, int] = {}
        for f in d.iterdir():
            if f.is_file():
                kinds[f.suffix.lower() or "(none)"] = kinds.get(f.suffix.lower() or "(none)", 0) + 1
        out.append(f"  {d.relative_to(root.parent)}: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
    return out or [f"  {root.name}/: empty"]


def flatten_lenses(images: Path, n_videos: int, rep: "Reporter"):
    """images/v1/cam0 -> images/cam0 (one video) or images/v1-cam0 (several), as Spirula Studio lays out a dataset:
    one folder per lens directly under images/, so rigs and masks are named cam0, cam1."""
    for i in range(1, n_videos + 1):
        stem = images / f"v{i}"
        if not stem.is_dir():
            continue
        for lens in sorted(d for d in stem.iterdir() if d.is_dir()):
            dest = images / (lens.name if n_videos == 1 else f"v{i}-{lens.name}")
            if dest.exists():
                raise RuntimeError(f"{dest.name} exists twice in the frames")
            lens.rename(dest)
        if not any(stem.iterdir()):
            stem.rmdir()
        else:
            rep.log(f"  ! left in {stem.name}: {[x.name for x in stem.iterdir()][:5]}")


def name_masks(images: Path, masks: Path, rep: "Reporter"):
    """`sam track` numbers its masks (frame_00000.png …) in the order it read the frames (sorted by name);
    the reconstruction and training look for <frame name>.png. Renames them to match."""
    for d in image_dirs(images):
        md = masks / d.relative_to(images)
        numbered = sorted((f for f in md.glob("frame_*.png") if re.fullmatch(r"frame_\d+\.png", f.name)),
                          key=lambda f: int(f.stem.split("_")[1])) if md.is_dir() else []
        if not numbered:
            continue
        frames = sorted(f for f in d.iterdir() if f.is_file() and PHOTO.search(f.name))
        if len(numbered) != len(frames):
            rep.log(f"  ! {md.name}: {len(numbered)} masks for {len(frames)} frames; left as they are")
            continue
        tmp = [f.rename(f.with_name(f"_{f.name}")) for f in numbered]  # two passes: a new name may be an old one
        for f, img in zip(tmp, frames):
            f.rename(md / f"{img.stem}.png")
        rep.log(f"  {md.name}: {len(frames)} masks named after their frames")


def separate_masks(images: Path, masks: Path, rep: "Reporter"):
    """If masks landed next to the frames (frame_1.jpg + frame_1.png), move them to masks/<lens>/,
    or the reconstruction would take them for photos."""
    moved = 0
    for d in image_dirs(images):
        stems = {f.stem for f in d.iterdir() if f.suffix.lower() in (".jpg", ".jpeg")}
        for f in list(d.iterdir()):
            if f.suffix.lower() == ".png" and f.stem in stems:
                dest = masks / d.relative_to(images) / f.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                f.rename(dest)
                moved += 1
    if moved:
        rep.log(f"  moved {moved} masks out of the frame folders")


# ------------------------------------------------------------------ one job

def download(job: dict, f: dict, dest: Path, rep: Reporter):
    dest.parent.mkdir(parents=True, exist_ok=True)
    have = dest.stat().st_size if dest.exists() else 0
    if have == f["size"]:
        return
    url = f"{API}/input?job={job['id']}&worker={NAME}&file={f['id']}"
    for attempt in range(8):
        try:
            headers = {"range": f"bytes={have}-"} if have else {}
            with S.get(url, headers=headers, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(dest, "ab" if have else "wb") as out:
                    for chunk in r.iter_content(8 * 1024 * 1024):
                        out.write(chunk)
                        have += len(chunk)
                        rep.frac = 0.3 * have / max(1, f["size"])
                        rep.check()
            if have == f["size"]:
                return
        except Cancelled:
            raise
        except Exception as e:
            rep.log(f"  download interrupted at {have / 1e6:.0f} MB ({e}); resuming")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Could not download {f['name']}")


def upload_output(job: dict, path: Path, rep: Reporter, kind: str = "", name: str = ""):
    """kind="dataset" keeps the file privately (the saved dataset); otherwise it is a published tour file
    (name may hold folders, such as lod/0_0/means_l.webp)."""
    name, size = name or path.name, path.stat().st_size
    q = f"job={job['id']}&worker={NAME}&name={name}" + (f"&kind={kind}" if kind else "")
    if size <= SINGLE_MAX:
        with open(path, "rb") as fh:
            r = api("PUT", f"output?{q}", data=fh, headers={"content-length": str(size)}, timeout=600)
        r.raise_for_status()
        return
    up = api("POST", f"output-start?kind={kind}" if kind else "output-start", json={"job": job["id"], "worker": NAME, "name": name}).json()["upload"]
    parts = []
    with open(path, "rb") as fh:
        n = 0
        while chunk := fh.read(PART):
            n += 1
            r = api("PUT", f"output-part?{q}&upload={up}&n={n}", data=chunk, timeout=600)
            r.raise_for_status()
            parts.append(r.json())
    api("POST", f"output-complete?kind={kind}" if kind else "output-complete", json={"job": job["id"], "worker": NAME, "name": name, "upload": up, "parts": parts}).raise_for_status()


def save_dataset(job: dict, dataset: Path, rep: Reporter, meta: dict | None = None):
    """Keeps what the Spirula steps before training made (pictures, masks, cameras, depth) in the private store, so
    that a later training (a newer Spirula, extra Fixer views) starts from here instead of from the video."""
    tar = dataset.parent / "dataset.tar"
    try:
        rep.log("Saving the dataset (pictures, cameras, depth) privately, for later re-runs")
        (dataset / "viztus_meta.json").write_text(json.dumps(meta or {}))
        subprocess.run(["tar", "-cf", str(tar), "-C", str(dataset), "."], check=True)
        upload_output(job, tar, rep, kind="dataset")
        rep.log(f"  saved {tar.stat().st_size / 1e6:.0f} MB")
    except Cancelled:
        raise
    except Exception as e:      # a lost copy must not lose the tour
        rep.log(f"  could not save the dataset ({e}); continuing")
    finally:
        tar.unlink(missing_ok=True)


def fetch_saved(job: dict, name: str, dest: Path, rep: Reporter) -> None:
    """One of the tour's private saved files (dataset.tar, base.tar, extras.tar) into dest, resumable."""
    url = f"{API}/dataset?job={job['id']}&worker={NAME}&name={name}"
    have = dest.stat().st_size if dest.exists() else 0
    total = None
    for attempt in range(8):
        try:
            headers = {"range": f"bytes={have}-"} if have else {}
            with S.get(url, headers=headers, stream=True, timeout=120) as r:
                if r.status_code == 404:
                    raise RuntimeError(f"This tour has no saved {name}")
                if r.status_code == 416:
                    return
                r.raise_for_status()
                cr = r.headers.get("content-range", "")
                total = int(cr.split("/")[-1]) if "/" in cr else int(r.headers.get("content-length", 0)) + have
                with open(dest, "ab" if have else "wb") as out:
                    for chunk in r.iter_content(8 * 1024 * 1024):
                        out.write(chunk)
                        have += len(chunk)
                        rep.frac = 0.3 * have / max(1, total)
                        rep.check()
            if total is None or have >= total:
                return
        except (Cancelled, RuntimeError):
            raise
        except Exception as e:
            rep.log(f"  download interrupted at {have / 1e6:.0f} MB ({e}); resuming")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Could not fetch the saved {name}")


def save_base(job: dict, splat: Path, sparse: Path, work: Path, rep: Reporter):
    """The first training's splat, its scene transform and the camera files, for the Fixer worker (it renders new
    views from the splat at positions given in the cameras' frame). Private, like the dataset."""
    d = work / "base"
    try:
        shutil.rmtree(d, ignore_errors=True)
        (d / "sparse").mkdir(parents=True)
        shutil.copy2(splat, d / "splat.ply")
        tf = pt.load_scene_transform(splat)[3]
        if tf:
            shutil.copy2(tf, d / "scene_transform.json")
        for f in sparse.iterdir():
            if f.is_file() and f.stat().st_size < 200_000_000:
                shutil.copy2(f, d / "sparse" / f.name)
        tar = work / "base.tar"
        subprocess.run(["tar", "-cf", str(tar), "-C", str(d), "."], check=True)
        upload_output(job, tar, rep, kind="dataset")
        rep.log(f"  saved the trained splat for the Fixer worker ({tar.stat().st_size / 1e6:.0f} MB)")
        tar.unlink(missing_ok=True)
        return True
    except Cancelled:
        raise
    except Exception as e:
        rep.log(f"  could not save the splat for Fixer ({e}); continuing")
        return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


def apply_extras(job: dict, dataset: Path, work: Path, rep: Reporter) -> int:
    """Adds the Fixer worker's extra views to the dataset as ordinary pinhole cameras with known poses (no 2D points)."""
    tar = work / "extras.tar"
    fetch_saved(job, "extras.tar", tar, rep)
    ex = work / "extras"
    shutil.rmtree(ex, ignore_errors=True)
    ex.mkdir(parents=True)
    subprocess.run(["tar", "-xf", str(tar), "-C", str(ex)], check=True)
    tar.unlink(missing_ok=True)
    info = json.loads((ex / "extras.json").read_text())
    sp = find_sparse(dataset)
    if not sp or not (sp / "images.bin").exists() or not (sp / "cameras.bin").exists():
        raise RuntimeError("The saved dataset has no binary camera files to add the Fixer views to")
    import struct
    cams = (sp / "cameras.bin").read_bytes()
    ncam = struct.unpack_from("<Q", cams, 0)[0]
    off, cid_max = 8, 0
    for _ in range(ncam):
        cid, model, w, h = struct.unpack_from("<iiQQ", cams, off)
        npar = {0: 3, 1: 4, 2: 4, 3: 5, 4: 8, 5: 8, 6: 12, 7: 5, 8: 4, 9: 5, 10: 12}[model]
        off += 24 + 8 * npar
        cid_max = max(cid_max, cid)
    new_cid = cid_max + 1
    c = info["camera"]
    cams = struct.pack("<Q", ncam + 1) + cams[8:] + struct.pack("<iiQQ4d", new_cid, 1, int(c["w"]), int(c["h"]), c["f"], c["f"], c["w"] / 2, c["h"] / 2)
    imgs = (sp / "images.bin").read_bytes()
    nimg = struct.unpack_from("<Q", imgs, 0)[0]
    off, iid_max = 8, 0
    for _ in range(nimg):
        iid = struct.unpack_from("<i", imgs, off)[0]
        iid_max = max(iid_max, iid)
        off += 64
        end = imgs.index(b"\0", off)
        off = end + 1
        npts = struct.unpack_from("<Q", imgs, off)[0]
        off += 8 + 24 * npts
    out_dir = dataset / "images" / "fixer"
    out_dir.mkdir(parents=True, exist_ok=True)
    add = b""
    for k, im in enumerate(info["images"]):
        shutil.copy2(ex / "images" / im["file"], out_dir / im["file"])
        add += struct.pack("<i4d3di", iid_max + 1 + k, *im["qvec"], *im["tvec"], new_cid) + f"fixer/{im['file']}".encode() + b"\0" + struct.pack("<Q", 0)
    # the pictures are only for the training: the tour is built from the real cameras (see drop_extras)
    stash = work / "sparse_orig"
    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir(parents=True)
    shutil.copy2(sp / "cameras.bin", stash / "cameras.bin")
    shutil.copy2(sp / "images.bin", stash / "images.bin")
    (sp / "cameras.bin").write_bytes(cams)
    (sp / "images.bin").write_bytes(struct.pack("<Q", nimg + len(info["images"])) + imgs[8:] + add)
    rep.log(f"  added {len(info['images'])} Fixer views as camera {new_cid} (pinhole {c['w']}x{c['h']})")
    return len(info["images"])


def drop_extras(dataset: Path, work: Path, rep: Reporter):
    """After the training: the real camera files back and the Fixer pictures away, so the walk path, the start
    direction, the floor and the collision are worked out from the real cameras only."""
    stash = work / "sparse_orig"
    sp = find_sparse(dataset)
    if sp and stash.exists():
        for f in ("cameras.bin", "images.bin"):
            shutil.copy2(stash / f, sp / f)
        rep.log("  the tour is built from the real cameras only (the Fixer views were for the training)")
    shutil.rmtree(dataset / "images" / "fixer", ignore_errors=True)


def fetch_dataset(job: dict, dataset: Path, work: Path, rep: Reporter) -> dict:
    """Brings back the dataset saved by an earlier processing of this tour (pictures, masks, cameras, depth) so only
    the later steps run again. Resumable like an input download. Returns the small meta file saved with it."""
    tar = work / "dataset.tar"
    url = f"{API}/dataset?job={job['id']}&worker={NAME}"
    rep.log("Fetching the saved dataset")
    have = tar.stat().st_size if tar.exists() else 0
    total = None
    for attempt in range(8):
        try:
            headers = {"range": f"bytes={have}-"} if have else {}
            with S.get(url, headers=headers, stream=True, timeout=120) as r:
                if r.status_code == 404:
                    raise RuntimeError("This tour has no saved dataset: process it from the video once first")
                if r.status_code == 416:
                    break
                r.raise_for_status()
                cr = r.headers.get("content-range", "")
                total = int(cr.split("/")[-1]) if "/" in cr else int(r.headers.get("content-length", 0)) + have
                with open(tar, "ab" if have else "wb") as out:
                    for chunk in r.iter_content(8 * 1024 * 1024):
                        out.write(chunk)
                        have += len(chunk)
                        rep.frac = 0.3 * have / max(1, total)
                        rep.check()
            if total is None or have >= total:
                break
        except (Cancelled, RuntimeError):
            raise
        except Exception as e:
            rep.log(f"  download interrupted at {have / 1e6:.0f} MB ({e}); resuming")
            time.sleep(5 * (attempt + 1))
    else:
        raise RuntimeError("Could not fetch the saved dataset")
    shutil.rmtree(dataset, ignore_errors=True)
    dataset.mkdir(parents=True)
    subprocess.run(["tar", "-xf", str(tar), "-C", str(dataset)], check=True)
    tar.unlink(missing_ok=True)
    rep.log(f"  dataset back: {sum(1 for _ in (dataset / 'images').rglob('*') if _.is_file())} pictures")
    try:
        return json.loads((dataset / "viztus_meta.json").read_text())
    except Exception:
        return {}


def diagnose_dataset(dataset: Path, rep: Reporter):
    """For development: what a saved dataset looks like and what the training program accepts, written to the log."""
    from collections import Counter
    for d in sorted({p.parent for p in dataset.rglob("*") if p.is_file()}):
        rel = d.relative_to(dataset)
        if len(rel.parts) > 3:
            continue
        fs = sorted(f for f in d.iterdir() if f.is_file())
        ext = Counter(f.suffix.lower() for f in fs)
        sample = ", ".join(f"{f.name} ({f.stat().st_size // 1024} kB)" for f in fs[:2])
        rep.log(f"  {rel or '.'}: {len(fs)} files {dict(ext)}  e.g. {sample}")
    sp = find_sparse(dataset)
    if sp:
        for f in sorted(sp.iterdir()):
            rep.log(f"  sparse file {f.name}: {f.stat().st_size} bytes")
        if (sp / "cameras.bin").exists():
            import struct
            b = (sp / "cameras.bin").read_bytes()
            n = struct.unpack_from("<Q", b, 0)[0]
            off, models = 8, []
            for _ in range(min(n, 8)):
                cid, model, w, h = struct.unpack_from("<iiQQ", b, off)
                npar = {0: 3, 1: 4, 2: 4, 3: 5, 4: 8, 5: 8, 6: 12, 7: 5, 8: 4, 9: 5, 10: 12}.get(model, 0)
                models.append((cid, model, w, h))
                off += 24 + 8 * npar
            rep.log(f"  cameras.bin: {n} cameras (id, model, w, h): {models}")
        try:
            imgs = read_cams(sp)
            rep.log(f"  images: {len(imgs)}; first: {[i[0] for i in list(imgs)[:3]]}")
        except Exception as e:
            rep.log(f"  could not read the images file: {e}")
    for argv in ([SPIRULA, "train", "--help"], [SPIRULA, "geometry", "--help"], [SPIRULA, "--help"]):
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=120)
            txt = (r.stdout + r.stderr)
            keep = [l for l in txt.splitlines() if re.search(r"depth|normal|mask|data|image|extra|pose|camera|sparse|colmap|format", l, re.I)]
            rep.log(f"== {' '.join(argv[1:])}: {len(txt.splitlines())} lines; relevant:\n" + "\n".join(keep[:70]))
        except Exception as e:
            rep.log(f"  {' '.join(argv)} failed: {e}")


def ensure_vulkan(rep: Reporter):
    """Spirula runs on Vulkan through the NVIDIA driver. Some GPU machines mount the driver's Vulkan library
    somewhere other than the image expects; find it and point the loader at it. Stops the job with a clear
    message when the machine has no Vulkan at all."""
    def works() -> tuple[bool, str]:
        r = subprocess.run([SPIRULA, "sam", "devices"], capture_output=True, text=True, timeout=120, errors="replace")
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    ok, out = works()
    if ok:
        rep.log("GPU: " + " | ".join(l.strip() for l in out.splitlines() if l.strip())[:300])
        return
    rep.log(f"Vulkan did not start ({out.splitlines()[-1] if out else 'no output'}); looking for the NVIDIA Vulkan driver")
    caps = os.environ.get("NVIDIA_DRIVER_CAPABILITIES", "(unset)")
    found = []
    for root in ("/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib", "/usr/local/nvidia/lib64", "/usr/local/nvidia/lib", "/lib/x86_64-linux-gnu"):
        if os.path.isdir(root):
            found += sorted(str(p) for p in Path(root).glob("libGLX_nvidia.so*"))
    rep.log(f"  NVIDIA_DRIVER_CAPABILITIES={caps}; driver Vulkan libraries: {found or 'none'}")
    for lib in found:
        icd = Path("/tmp/nvidia_icd.json")
        icd.write_text(json.dumps({"file_format_version": "1.0.0", "ICD": {"library_path": lib, "api_version": "1.3"}}))
        os.environ["VK_ICD_FILENAMES"] = os.environ["VK_DRIVER_FILES"] = str(icd)
        ok, out = works()
        if ok:
            rep.log(f"  Vulkan works with {lib}")
            return
    raise RuntimeError("This GPU machine has no working Vulkan driver (the cloud gave a machine without graphics libraries). "
                       "Start the processing again; it usually lands on another machine.")


def send_preview(job: dict, step: str, make, rep: Reporter):
    """Makes and sends one preview picture. Never stops the job."""
    try:
        out = make()
        note = None
        if isinstance(out, tuple):
            out, note = out
        if note:
            rep.log(f"  {note}")
        if out:
            api("PUT", f"preview?job={job['id']}&worker={NAME}&step={step}", data=out,
                headers={"content-type": "image/jpeg", "content-length": str(len(out))}, timeout=120).raise_for_status()
    except Exception as e:
        print(f"  preview {step} skipped: {e}", flush=True)


def read_cams(sparse: Path):
    return pt.read_images_bin(sparse / "images.bin") if (sparse / "images.bin").exists() else pt.read_images_txt(sparse / "images.txt")


def find_sparse(dataset: Path) -> Path | None:
    return next((c for c in (dataset / "sparse" / "0", dataset / "sparse") if (c / "images.bin").exists() or (c / "images.txt").exists()), None)


def trained_plys(outputs: Path) -> list[Path]:
    """The trained splat's PLY files, oldest first. Spirula up to 2026.11.12 writes step-*.ckpt/splat.ply; from
    2026.11.27 it writes <run>.ply (or <run>_step-<n>.ply) straight into the run folder."""
    found = []
    for p in outputs.rglob("*.ply"):
        run = p.parent.name
        if p.name == "splat.ply" or p.stem == run or re.fullmatch(re.escape(run) + r"_step-\d+", p.stem):
            found.append(p)
    return sorted(found, key=lambda p: p.stat().st_mtime)


class TrainingPreviews:
    """While training runs, sends the newest checkpoint seen from above, at most every few minutes."""

    def __init__(self, job: dict, outputs: Path, sparse: Path | None, rep: Reporter, every: float = 180):
        self.job, self.outputs, self.sparse, self.rep, self.every = job, outputs, sparse, rep, every
        self.stop = threading.Event()
        self.last_path, self.last_time = None, 0.0
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stop.wait(30):
            try:
                plys = [p for p in trained_plys(self.outputs) if time.time() - p.stat().st_mtime > 15]
            except Exception:
                continue
            if not plys:
                continue
            newest = max(plys, key=lambda p: p.stat().st_mtime)
            if newest != self.last_path and time.time() - self.last_time > self.every:
                self.last_path, self.last_time = newest, time.time()
                send_preview(self.job, "training", lambda: previews.splat(newest, self.sparse, read_cams, pt.read_ply, pt.load_scene_transform), self.rep)


def lod_only(job: dict, rep: Reporter, work: Path) -> dict:
    """Builds the streamed (LOD) version of a tour that is already published, from its tour.sog: no training, and
    nothing else about the tour changes (its rooms, start points and 360 photos stay as they are)."""
    s = job["settings"]
    base = str(s.get("lodBase") or "")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._/-]*", base):
        raise RuntimeError("This job does not say where the published tour is")
    base = base.rstrip("/") + "/"
    out = work / "lodout"
    out.mkdir(parents=True, exist_ok=True)
    rep.set("tour")
    ensure_vulkan(rep)
    src = work / "published.sog"
    rep.log(f"Downloading the published tour.sog")
    for attempt in range(5):
        try:
            with requests.get(base + "tour.sog", stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(src, "wb") as fh:
                    for chunk in r.iter_content(8 << 20):
                        fh.write(chunk)
            break
        except requests.RequestException as e:
            if attempt == 4:
                raise
            rep.log(f"  retrying: {e}")
            time.sleep(5 * (attempt + 1))
    rep.log(f"  {src.stat().st_size / 1e6:.1f} MB")
    r = api("GET", f"existing?job={job['id']}&worker={NAME}")
    if r.status_code != 200:
        raise RuntimeError("The tour has no tour.json to add the streamed version to")
    tj = json.loads(r.content)
    run([sys.executable, "-u", str(TOOLS / "publish_tour.py"), "--lod-only", str(src), "--lod-out", str(out)], rep)
    rep.check()
    info = json.loads((out / "lod-info.json").read_text())
    tj["splatLod"] = "lod/lod-meta.json"
    tj["lod"] = info
    (out / "tour.json").write_text(json.dumps(tj, indent=2, ensure_ascii=False), encoding="utf-8")
    rep.set("upload")
    rel = lambda p: p.relative_to(out).as_posix()
    names = sorted((p for p in (out / "lod").rglob("*") if p.is_file()), key=rel) + [out / "tour.json"]
    rep.log(f"Uploading {len(names) - 1} streamed files and tour.json")
    for i, p in enumerate(names):
        upload_output(job, p, rep, name=rel(p))
        rep.frac = (i + 1) / len(names)
    return {"files": [rel(p) for p in names], "lodOnly": True, "lod": info, "worker": NAME, "version": job["version"]}


def process(job: dict, rep: Reporter) -> dict:
    s, tour, q = job["settings"], job["tour"], job["quality"]
    recipe_path = HERE / "recipes" / f"{job['version']}.json"
    if not recipe_path.exists():
        raise RuntimeError(f"This worker has no recipe for Spirula {job['version']}")
    recipe = json.loads(recipe_path.read_text())
    work = WORK / job["id"]
    inputs, dataset, outputs, site = work / "input", work / "dataset", work / "outputs", work / "site"
    for d in (inputs, dataset / "images", outputs, site):
        d.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if s.get("lodOnly"):
        return lod_only(job, rep, work)

    # 1. the uploaded files
    rep.set("frames")
    ensure_vulkan(rep)
    files = []
    resume = bool(s.get("fromDataset"))
    for f in ([] if resume else job["inputs"]):
        dest = inputs / f"{f['id']}-{re.sub(r'[^A-Za-z0-9._-]', '_', f['name'])}"
        rep.log(f"Downloading {f['name']} ({f['size'] / 1e9:.2f} GB)")
        download(job, f, dest, rep)
        files.append(dest)
    original = lambda p: p.name.split("-", 1)[1] if "-" in p.name else p.name
    splats = [p for p in files if SPLAT.search(p.name)]
    if splats:
        return publish(job, rep, files, splats, original, work, site, t0)
    videos = [p for p in files if VIDEO.search(p.name)]
    photos = [p for p in files if PHOTO.search(p.name)]
    if not videos and not photos and not resume:
        raise RuntimeError("No video or photos among the uploaded files")
    meta: dict = {}
    if resume:
        meta = fetch_dataset(job, dataset, work, rep)
        if s.get("useFixer"):
            n_extra = apply_extras(job, dataset, work, rep)
        if s.get("diagnose"):
            diagnose_dataset(dataset, rep)
            rep.flush()
            raise RuntimeError("Diagnosis finished: no tour was made")

    base = {
        "spirula": SPIRULA, "models": MODELS, "dataset": str(dataset), "images": str(dataset / "images"), "masks": str(dataset / "masks"),
        "outputs": str(outputs), "removeText": s["removeText"], "floaters": s["floaters"],
        "splats": str(q["splats"]), "steps": str(q["steps"]), "adaptive": s["adaptive"], "skipBlurry": s["skipBlurry"],
        "start": s.get("start") or "", "end": s.get("end") or "", "depth": s["depth"], "removePeople": s["removePeople"],
        # model licences accepted for the service (the cloud has no window to click Accept in); see the recipe
        "licences": recipe.get("licences", ""),
    }
    # Photos go straight into the dataset, one camera folder.
    if photos:
        (dataset / "images" / "photos").mkdir(parents=True, exist_ok=True)
        for p in photos:
            shutil.copy2(p, dataset / "images" / "photos" / original(p))

    video360 = [v for v in videos if is_360_video(v)]
    flat = [v for v in videos if v not in video360]
    for v in videos:
        rep.log(f"  {original(v)}: {'360 video (two fisheye lenses)' if v in video360 else 'ordinary perspective film'}")

    def video_rigs() -> list[str]:
        """360 video is set up as Spirula Studio does it: the two lenses (cam0, cam1) are one dual-fisheye rig and every
        lens is a thin-prism fisheye. Ordinary perspective film (a phone, a render) and photos keep Spirula's default
        lens model and get no rig."""
        images = dataset / "images"
        lenses = sorted(d.name for d in images.iterdir() if d.is_dir() and d.name != "photos") if images.exists() else []
        fisheye = [d for d in lenses if re.fullmatch(r"(v\d+-)?cam\d+", d)]
        args = []
        for i in range(1, len(videos) + 1):
            pre = "" if len(videos) == 1 else f"v{i}-"
            if f"{pre}cam0" in lenses and f"{pre}cam1" in lenses:
                args += ["--rig", f"dual-fisheye={pre}cam0,{pre}cam1"]
        # The video's motion sensor tells the reconstruction which way is up and how big a metre is (Studio does
        # the same through its manifest). Without it the model comes out in an arbitrary frame: a tour once
        # came out upside down with the camera "0.59 m above the floor". Frames keep their source index as name.
        # Only a 360 camera's file has one; a render or an ordinary film has none, and asking for it stops the run.
        if len(videos) == 1 and not photos and video360:
            args += ["--telemetry", str(videos[0])]
        elif video360:
            rep.log("  several videos (or photos too): the motion sensor is not used; up and scale come from the pictures")
        if fisheye and not photos and not flat:
            args += ["--camera-model", "thin-prism-fisheye"]
        else:
            for lens in fisheye:
                args += ["--camera-model", f"{lens}=thin-prism-fisheye"]
        return args

    base["hasVideo"] = bool(videos)
    base["has360"] = bool(video360)        # the lens-border mask (sam mask) only exists for 360 lenses
    perspective_only = bool(flat) and not video360 and not photos
    if resume:
        base["has360"] = bool(meta.get("has360"))
        perspective_only = bool(meta.get("perspective_only"))
    # what the saved dataset needs to be picked up again by a later training (see save_dataset)
    base["datasetMeta"] = {"has360": base["has360"], "perspective_only": perspective_only, "spirula": job.get("version")}
    for st in recipe["steps"]:
        if resume and st["step"] != "training":
            continue
        base["videoRigs"] = video_rigs()
        when = st.get("when")
        if when and not base.get(when):
            continue
        if st["step"] == "training" and s.get("saveDataset", True) and not resume and find_sparse(dataset):
            save_dataset(job, dataset, rep, base.get("datasetMeta"))
        rep.set(st["step"], 0.3 if st["step"] == "frames" else 0.0)
        began = time.time()
        watcher = TrainingPreviews(job, outputs, find_sparse(dataset), rep) if st["step"] == "training" else None
        try:
            run_step(st, base, videos, dataset, s, q, rep)
        finally:
            if watcher:
                watcher.stop.set()
        rep.check()
        if st["step"] == "frames":
            flatten_lenses(dataset / "images", len(videos), rep)
        if st["step"] == "masks":
            separate_masks(dataset / "images", dataset / "masks", rep)
            name_masks(dataset / "images", dataset / "masks", rep)
        if st["step"] in ("frames", "masks"):
            for line in summary(dataset / "images") + (summary(dataset / "masks") if st["step"] == "masks" else []):
                rep.log(line)
        dirs = image_dirs(dataset / "images")
        if st["step"] == "frames":
            send_preview(job, "frames", lambda: previews.frames(dirs), rep)
        elif st["step"] == "masks":
            send_preview(job, "masks", lambda: previews.masks(dataset / "images", dataset / "masks", dirs), rep)
        elif st["step"] == "cameras" and find_sparse(dataset):
            send_preview(job, "cameras", lambda: previews.cameras(find_sparse(dataset), read_cams), rep)
        elif st["step"] == "depth":
            send_preview(job, "depth", lambda: previews.depth(dataset, began), rep)

    # 2. the trained splat: the newest checkpoint's PLY
    plys = trained_plys(outputs)
    if not plys:
        raise RuntimeError("Training finished without a splat PLY")
    splat = plys[-1]
    sparse = find_sparse(dataset)
    if not sparse:
        raise RuntimeError("No camera positions (sparse/0) in the dataset")
    send_preview(job, "training", lambda: previews.splat(splat, sparse, read_cams, pt.read_ply, pt.load_scene_transform), rep)
    if s.get("saveDataset", True) and not s.get("useFixer"):
        saved = save_base(job, splat, sparse, work, rep)
        if s.get("chain") == "base":
            if not saved:
                raise RuntimeError("The first training could not be saved for the Fixer step")
            rep.log("First training done and saved. The Fixer worker makes the extra views next; the tour is published after that.")
            return {"chain": "base"}
    if s.get("useFixer"):
        drop_extras(dataset, work, rep)
    if perspective_only:
        # no 360 spots from an ordinary film: a spot is a panorama, and a perspective film has none to give
        job["settings"]["makeSpots"] = False
        job["settings"]["scaleToEye"] = True    # no motion sensor: the metre is unknown, so the camera is taken to be at eye height
        rep.log("  ordinary film: no 360 photos are picked out of it")
        return build_and_upload(job, rep, splat, sparse, site, t0)
    return build_and_upload(job, rep, splat, sparse, site, t0, frames=dataset / "images", masks=dataset / "masks")


# Flags of the training program that name files, folders, devices or commands: never taken from a tour's settings.
TRAIN_FLAGS_REFUSED = {
    "data", "data_format", "image_dir", "mask_dir", "depth_dir", "normal_dir", "colmap_recon_dir", "seed_pointcloud", "init_ply",
    "output_dir_prefix", "output_dir_name", "finish_command", "device", "disable_viewer", "keep_viewer_alive", "accept_license", "lang",
}


def train_flags(s: dict, rep: Reporter) -> list[str]:
    """Extra flags for `spirula train` from the tour's settings (Studio: Extra training settings), for tests.
    They come last, so they win over the recipe's own (quality, haze clean-up)."""
    words = str(s.get("trainFlags") or "").split()
    out: list[str] = []
    refused = False
    for w in words:
        if w.startswith("--"):
            refused = w[2:].replace("-", "_").split("=")[0] in TRAIN_FLAGS_REFUSED
            if refused:
                rep.log(f"  ! extra training setting {w} is not allowed and was left out")
                continue
        elif refused or not out:
            continue
        if re.fullmatch(r"[A-Za-z0-9._,+=-]+", w):
            out.append(w)
    if out:
        rep.log("  extra training settings: " + " ".join(out))
    return out


def flag_steps(extra: list[str]) -> int | None:
    for i, w in enumerate(extra[:-1]):
        if w.replace("_", "-") == "--num-iterations" and extra[i + 1].isdigit():
            return int(extra[i + 1])
    return None


def run_step(st: dict, base: dict, videos: list[Path], dataset: Path, s: dict, q: dict, rep: Reporter):
    if st.get("for_each") == "video":
        for i, v in enumerate(videos):
            # An ordinary film covers a narrow view, so neighbouring frames must overlap much more than a 360 camera's:
            # at least 6 frames a second (a 53-frame extract at 3 fps registered only 40% of a greenhouse film).
            want = float(s["fps"]) if is_360_video(v) else max(6.0, float(s["fps"]))
            skip = max(1, round(video_fps(v) / max(0.5, want)))
            run(fill(st["argv"], {**base, "input": str(v), "stem": f"v{i + 1}", "skip": str(skip), "sync": is_360_video(v)}), rep)
    elif st.get("for_each") == "image_dir":
        for d in image_dirs(dataset / "images"):
            rel = d.relative_to(dataset / "images")
            (dataset / "masks" / rel).mkdir(parents=True, exist_ok=True)
            run(fill(st["argv"], {**base, "dir": str(d), "rel": str(rel)}), rep)
    elif st["step"] == "training":
        extra = train_flags(s, rep)
        run(fill(st["argv"], base) + extra, rep, total=flag_steps(extra) or q["steps"])
    else:
        run(fill(st["argv"], base), rep)


def publish(job: dict, rep: Reporter, files: list[Path], splats: list[Path], original, work: Path, site: Path, t0: float) -> dict:
    """A finished splat (e.g. trained in Spirula Studio): lay it out as Spirula does and publish it, no training."""
    rep.log("A finished splat was uploaded: publishing it as it is (no frames, masks or training).")
    run_dir = work / "manual" / "outputs" / "run"
    (run_dir / "step.ckpt").mkdir(parents=True, exist_ok=True)
    sparse = work / "manual" / "sparse" / "0"
    sparse.mkdir(parents=True, exist_ok=True)
    splat = run_dir / "step.ckpt" / "splat.ply"
    shutil.move(str(max(splats, key=lambda p: p.stat().st_size)), splat)
    for p in files:
        name = original(p)
        if name == "scene_transform.json":
            shutil.move(str(p), run_dir / name)
        elif name in CAMERA_FILES:
            shutil.move(str(p), sparse / name)
    if not ((sparse / "images.bin").exists() or (sparse / "images.txt").exists()):
        raise RuntimeError("Upload the images.bin of the splat's dataset (sparse/0) with it: the tour needs the walked path.")
    if not (run_dir / "scene_transform.json").exists():
        rep.log("  no scene_transform.json uploaded; assuming the splat is in the cameras' own frame")
    send_preview(job, "tour", lambda: previews.splat(splat, sparse, read_cams, pt.read_ply, pt.load_scene_transform), rep)
    zips = [p for p in files if original(p).lower() == "spots.zip" and p.exists()]
    if zips:
        rep.log("  spots.zip came with it: the tour gets its 360 spots from that")
    return build_and_upload(job, rep, splat, sparse, site, t0, spots_zip=zips[0] if zips else None)


def publish_options(s: dict) -> list:
    """The less common choices from Intus admin's "More settings" (the same ones intus studio had under Advanced)."""
    out = []
    if s.get("up") in ("+x", "-x", "+y", "-y", "+z", "-z"):
        out.append(f"--up={s['up']}")
    if s.get("collision") is False:
        out.append("--no-collision")
    if s.get("freshRooms"):
        out.append("--fresh-rooms")
    if s.get("maxSize"):
        out.append(f"--max-size={float(s['maxSize'])}")
    if s.get("scaleToEye"):
        out.append("--scale-to-eye")
        if s.get("cameraHeight"):
            out.append(f"--camera-height={float(s['cameraHeight'])}")
    if s.get("makeSpots") is False:             # "Pick out 360 photos" unticked in Viztus Studio
        out.append("--spots=off")
    if s.get("lod") is False:                   # "Streamed version (LOD)" unticked
        out.append("--lod=0")
    return out


def build_and_upload(job: dict, rep: Reporter, splat: Path, sparse: Path, site: Path, t0: float,
                     frames: Path | None = None, masks: Path | None = None, spots_zip: Path | None = None) -> dict:
    s, tour = job["settings"], job["tour"]
    # 360 spots: from the frames of this run, or from a spots.zip uploaded with a finished splat
    spots = ([f"--frames={frames}"] if frames and frames.exists() else []) + ([f"--masks={masks}"] if masks and masks.exists() else []) \
        + ([f"--spots-zip={spots_zip}"] if spots_zip else [])
    # 3. the walkable tour; an earlier tour.json keeps its rooms and hand edits
    rep.set("tour")
    tour_dir = site / "tours" / tour["id"]
    tour_dir.mkdir(parents=True, exist_ok=True)
    r = api("GET", f"existing?job={job['id']}&worker={NAME}")
    if r.status_code == 200:
        (tour_dir / "tour.json").write_bytes(r.content)
    run([sys.executable, "-u", str(TOOLS / "publish_tour.py"), f"--splat={splat}", f"--sparse={sparse}", f"--name={tour['id']}",
         f"--title={tour['title']}", f"--subtitle={tour['subtitle']}", f"--eyebrow={tour['eyebrow']}", f"--lang={tour['lang']}",
         f"--site={site}", f"--max-mb={s.get('maxMb', MAX_MB)}", f"--thin={s.get('thin', 'uniform')}", f"--lite-max={int(s.get('liteMax', LITE_MAX))}", f"--lite={s['lite']}", f"--crop={s['crop']}", f"--eye-height={s['eyeHeight']}", *publish_options(s), *spots], rep)
    rep.check()

    # 4. publish: tour.json last, so the tour only changes once its files are in place
    rep.set("upload")
    rel = lambda p: p.relative_to(tour_dir).as_posix()
    names = sorted((p for p in [*tour_dir.iterdir(), *(tour_dir / "lod").rglob("*")] if p.is_file()), key=lambda p: (rel(p) == "tour.json", rel(p)))
    lod_n = sum(1 for p in names if rel(p).startswith("lod/"))
    for i, p in enumerate(names):
        if not rel(p).startswith("lod/") or rel(p).endswith("lod-meta.json"):
            rep.log(f"Uploading {rel(p)} ({p.stat().st_size / 1e6:.1f} MB)" + (f" and {lod_n - 1} chunk files" if rel(p).endswith("lod-meta.json") else ""))
        upload_output(job, p, rep, name=rel(p))
        rep.frac = (i + 1) / len(names)
    return {"files": [rel(p) for p in names], "splat_mb": round(splat.stat().st_size / 1e6, 1), "minutes": round((time.time() - t0) / 60, 1),
            "sizes": {rel(p): p.stat().st_size for p in names if not rel(p).startswith("lod/")}, "worker": NAME, "version": job["version"]}


def run_job(job_id: str | None = None) -> str:
    """Claims and processes one job. Returns 'done', 'failed', 'cancelled' or 'none'."""
    r = api("POST", "claim", json={"worker": NAME, "versions": [VERSION] if VERSION else [], **({"job": job_id} if job_id else {})})
    if r.status_code == 204:
        return "none"
    r.raise_for_status()
    job = r.json()
    print(f"Job {job['id']}: tour {job['tour']['id']} with Spirula {job['version']}", flush=True)
    rep = Reporter(job)
    try:
        result = process(job, rep)
        rep.flush()
        api("POST", "done", json={"job": job["id"], "worker": NAME, "ok": True, "result": result}).raise_for_status()
        return "done"
    except Cancelled:
        rep.log("Cancelled from Intus admin.")
        return "cancelled"
    except Exception as e:
        rep.log(f"FAILED: {e}")
        rep.flush()
        api("POST", "done", json={"job": job["id"], "worker": NAME, "ok": False, "error": str(e)[:900]})
        return "failed"
    finally:
        rep.stop.set()
        if not os.environ.get("KEEP_WORK"):
            shutil.rmtree(WORK / job["id"], ignore_errors=True)


def main():
    if len(KEY) < 24:
        sys.exit("Set INTUS_WORKER_KEY (the same value as on Probe).")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["poll", "once"])
    ap.add_argument("--job", help="process this job (once)")
    a = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    if a.mode == "once":
        print(run_job(a.job))
        return
    print(f"{NAME}: waiting for jobs for Spirula {VERSION or '(any)'} at {API}", flush=True)
    while True:
        try:
            if run_job() == "none":
                time.sleep(30)
        except Exception as e:
            print(f"worker error: {e}", flush=True)
            time.sleep(60)


if __name__ == "__main__":
    main()
