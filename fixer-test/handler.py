"""RunPod serverless handler: does NVIDIA Fixer 2 clean up views rendered from a published Viztus tour?

A test worker, separate from the Intus worker. It never touches the tour or any job:
  input : {"tour_url": "https://<tour store>/<tour id>", "views": 12, "offset": 0.5, "yaw": 12, "timestep": 250}
  output: {"sheet": <base64 JPEG, before | after for every view>, "full": [<base64 JPEG pairs, full size>], "stats": {...}}

Steps: download tour.json + tour.sog -> splat-transform to PLY -> render pinhole views (gsplat) from the walked path,
each moved sideways and turned a little (where a splat has had no training picture) -> Fixer -> before/after.
"""
import os, base64, io, json, math, os, shutil, subprocess, sys, time
from pathlib import Path

import numpy as np
import requests
import runpod
from PIL import Image

WORK = Path(os.environ.get("WORK_DIR", "/tmp/fixer-test"))
MODELS = Path(os.environ.get("FIXER_MODELS", "/runpod-volume/fixer-models" if Path("/runpod-volume").exists() else "/opt/fixer-models"))
FIXER_SRC = Path("/opt/Fixer")
W, H = 1024, 576                      # the size Fixer was trained at (resize_576x1024)


def log(*a):
    print(*a, flush=True)


def ensure_models():
    """Fixer's weights from Hugging Face (needs HF_TOKEN with the licence accepted); cached on the volume when there is one."""
    ck = MODELS / "pretrained" / "pretrained_fixer.pkl"
    if ck.exists():
        return
    tok = os.environ.get("HF_TOKEN")
    if not tok:
        raise RuntimeError("HF_TOKEN is not set on the endpoint (a Hugging Face token whose account has accepted the nvidia/Fixer licence)")
    MODELS.mkdir(parents=True, exist_ok=True)
    from huggingface_hub import snapshot_download
    snapshot_download("nvidia/Fixer", local_dir=str(MODELS), token=tok)
    if not ck.exists():
        raise RuntimeError(f"{ck} is missing after the download; the model files are laid out differently: {sorted(p.name for p in MODELS.rglob('*'))[:40]}")
    # the model code looks for the Cosmos tokenizer at /work/models/base/
    base = Path("/work/models/base")
    if not base.exists() and (MODELS / "base").exists():
        base.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(MODELS / "base", base)


def fetch(url: str, dest: Path):
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def load_ply(path: Path):
    """The standard 3DGS PLY (binary little endian) as arrays."""
    with open(path, "rb") as f:
        header = b""
        while not header.endswith(b"end_header\n"):
            header += f.readline()
        off = f.tell()
    lines = header.decode().splitlines()
    n = next(int(l.split()[2]) for l in lines if l.startswith("element vertex"))
    types = {"float": "<f4", "double": "<f8", "uchar": "u1", "int": "<i4", "uint": "<u4", "short": "<i2", "ushort": "<u2"}
    props = [(l.split()[2], types[l.split()[1]]) for l in lines if l.startswith("property")]
    d = np.memmap(path, dtype=np.dtype(props), mode="r", offset=off, shape=(n,))
    return d


def render_views(ply: Path, cams: list, out: Path):
    import torch
    from gsplat import rasterization
    d = load_ply(ply)
    dev = "cuda"
    t = lambda a: torch.from_numpy(np.ascontiguousarray(a)).float().to(dev)
    means = t(np.stack([d["x"], d["y"], d["z"]], 1))
    quats = t(np.stack([d["rot_0"], d["rot_1"], d["rot_2"], d["rot_3"]], 1))
    scales = torch.exp(t(np.stack([d["scale_0"], d["scale_1"], d["scale_2"]], 1)))
    opac = torch.sigmoid(t(d["opacity"]))
    dc = np.stack([d["f_dc_0"], d["f_dc_1"], d["f_dc_2"]], 1)[:, None, :]
    rest_names = sorted((n for n in d.dtype.names if n.startswith("f_rest_")), key=lambda s: int(s.split("_")[-1]))
    if rest_names:
        rest = np.stack([d[n] for n in rest_names], 1)
        k = rest.shape[1] // 3
        rest = rest.reshape(-1, 3, k).transpose(0, 2, 1)              # (N, K, 3), channel-major in the PLY
        sh = np.concatenate([dc, rest], 1)
    else:
        sh = dc
    sh = t(sh)
    degree = int(round(math.sqrt(sh.shape[1]))) - 1
    f = (W / 2) / math.tan(math.radians(90) / 2)
    K = torch.tensor([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1]], device=dev).float()
    out.mkdir(parents=True, exist_ok=True)
    cover = []
    for i, (pos, fwd) in enumerate(cams):
        z = fwd / np.linalg.norm(fwd)
        down = np.array([0.0, 1.0, 0.0])                              # data frame: y is down (the viewer turns the splat 180 degrees about z)
        x = np.cross(down, z); x /= np.linalg.norm(x)
        y = np.cross(z, x)
        Rcw = np.stack([x, y, z], 1)                                  # camera axes as columns, in the data frame
        view = np.eye(4); view[:3, :3] = Rcw.T; view[:3, 3] = -Rcw.T @ pos
        with torch.no_grad():
            rgb, alpha, _ = rasterization(means, quats, scales, opac, sh, t(view)[None], K[None], W, H, sh_degree=degree, packed=False)
        img = (rgb[0].clamp(0, 1).cpu().numpy() * 255).astype(np.uint8)
        cover.append(float(alpha[0].mean()))
        Image.fromarray(img).save(out / f"{i:03d}.png")
    return cover


def pick_cameras(tour: dict, n: int, offset: float, yaw_deg: float):
    """Views along the walked path, each moved sideways and turned: the places the training pictures did not look from."""
    path = np.array(tour["path"], float)
    eye = float(tour.get("eyeHeight", 1.6))
    idx = np.linspace(0, len(path) - 2, n).round().astype(int)
    cams = []
    for k, i in enumerate(idx):
        p = path[i].copy(); p[1] += eye                               # tour frame: y up
        tan = path[min(i + 1, len(path) - 1)] - path[i]
        tan[1] = 0
        if np.linalg.norm(tan) < 1e-6:
            tan = np.array([0.0, 0.0, -1.0])
        tan /= np.linalg.norm(tan)
        a = math.radians(yaw_deg) * (1 if k % 2 == 0 else -1)
        fwd = np.array([tan[0] * math.cos(a) - tan[2] * math.sin(a), 0.0, tan[0] * math.sin(a) + tan[2] * math.cos(a)])
        side = np.array([-tan[2], 0.0, tan[0]]) * offset * (1 if k % 2 == 0 else -1)
        p = p + side
        flip = np.array([-1.0, -1.0, 1.0])                            # tour frame -> data frame (rotation of 180 degrees about z)
        cams.append((p * flip, fwd * flip))
    return cams


def jpeg(im: Image.Image, q=88) -> str:
    b = io.BytesIO(); im.save(b, "JPEG", quality=q); return base64.b64encode(b.getvalue()).decode()


def handler(event):
    t0 = time.time()
    inp = event["input"]
    base = inp["tour_url"].rstrip("/")
    n, offset, yaw, timestep = int(inp.get("views", 12)), float(inp.get("offset", 0.5)), float(inp.get("yaw", 12)), int(inp.get("timestep", 250))
    shutil.rmtree(WORK, ignore_errors=True); WORK.mkdir(parents=True)
    ensure_models()
    fetch(f"{base}/tour.json", WORK / "tour.json")
    tour = json.loads((WORK / "tour.json").read_text())
    fetch(f"{base}/{tour['splat']}", WORK / tour["splat"])
    log("downloaded", tour["splat"], (WORK / tour["splat"]).stat().st_size // 1e6, "MB")
    ply = WORK / "splat.ply"
    subprocess.run(["splat-transform", "-w", str(WORK / tour["splat"]), str(ply)], check=True)
    before = WORK / "before"
    cover = render_views(ply, pick_cameras(tour, n, offset, yaw), before)
    log("rendered", n, "views; mean coverage", round(float(np.mean(cover)), 3))
    after = WORK / "after"
    subprocess.run([sys.executable, str(FIXER_SRC / "src" / "inference_pretrained_model.py"), "--model", str(MODELS / "pretrained" / "pretrained_fixer.pkl"),
                    "--input", str(before), "--output", str(after), "--timestep", str(timestep)], check=True, cwd=str(FIXER_SRC),
                   env={**os.environ, "PYTHONPATH": "/opt/Fixer/src"})
    pairs, diffs = [], []
    for p in sorted(before.glob("*.png")):
        a = after / p.name
        if not a.exists():
            cand = sorted(after.rglob(p.stem + "*"))
            if not cand:
                continue
            a = cand[0]
        b_im, a_im = Image.open(p).convert("RGB"), Image.open(a).convert("RGB").resize((W, H))
        diffs.append(float(np.abs(np.asarray(b_im, float) - np.asarray(a_im, float)).mean()))
        pair = Image.new("RGB", (W * 2 + 8, H), (255, 255, 255)); pair.paste(b_im, (0, 0)); pair.paste(a_im, (W + 8, 0))
        pairs.append(pair)
    if not pairs:
        raise RuntimeError(f"Fixer wrote no pictures: {sorted(p.name for p in after.rglob('*'))[:20]}")
    thumbs = [pr.resize((pr.width // 2, pr.height // 2)) for pr in pairs]
    sheet = Image.new("RGB", (thumbs[0].width, sum(t.height + 4 for t in thumbs)), (255, 255, 255))
    y = 0
    for t in thumbs:
        sheet.paste(t, (0, y)); y += t.height + 4
    return {"sheet": jpeg(sheet), "full": [jpeg(pr) for pr in pairs[:3]],
            "stats": {"views": len(pairs), "coverage": round(float(np.mean(cover)), 3), "mean_abs_change": [round(x, 2) for x in diffs],
                      "seconds": round(time.time() - t0), "left_before_right_after": True}}


# ------------------------------------------------------------------ production mode: a job of the Intus API
# input: {"job": "<id>", "api": "https://.../api/intus-worker", "views": 60, "offsetSteps": 2, "yaw": 12, "timestep": 250}
# Claims the job, fetches base.tar (the first training's splat, its scene transform and the camera files), renders views
# beside the walked path, cleans them with Fixer and saves extras.tar (pictures + poses) privately for the next training.
WORKER = "runpod-fixer"


class Api:
    def __init__(self, base: str, job: str):
        self.base, self.job = base.rstrip("/"), job
        self.s = requests.Session()
        self.s.headers["authorization"] = "Bearer " + os.environ["INTUS_WORKER_KEY"]

    def call(self, method, op, **kw):
        for attempt in range(5):
            try:
                r = self.s.request(method, f"{self.base}/{op}", timeout=kw.pop("timeout", 120), **kw)
                if r.status_code >= 500:
                    raise requests.HTTPError(f"{r.status_code} {r.text[:200]}")
                return r
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError):
                if attempt == 4:
                    raise
                time.sleep(3 * (attempt + 1))

    def progress(self, frac: float, line: str = ""):
        log(line) if line else None
        try:
            r = self.call("POST", "progress", json={"job": self.job, "worker": WORKER, "step": "fixer", "progress": frac, "log": line})
            return bool(r.ok and r.json().get("cancel"))
        except Exception:
            return False


def read_images_full(path: Path):
    """images.bin -> [(name, camera_id, R_wc (3x3), center)] in the cameras' own frame."""
    import struct
    b = path.read_bytes()
    n = struct.unpack_from("<Q", b, 0)[0]
    off, out = 8, []
    for _ in range(n):
        _iid, qw, qx, qy, qz, tx, ty, tz, cid = struct.unpack_from("<i7di", b, off)
        off += 64
        end = b.index(b"\0", off)
        name = b[off:end].decode()
        off = end + 1
        (npts,) = struct.unpack_from("<Q", b, off)
        off += 8 + 24 * npts
        q = np.array([qw, qx, qy, qz]); q /= np.linalg.norm(q)
        w, x, y, z = q
        R = np.array([[1 - 2*y*y - 2*z*z, 2*x*y - 2*w*z, 2*x*z + 2*w*y], [2*x*y + 2*w*z, 1 - 2*x*x - 2*z*z, 2*y*z - 2*w*x], [2*x*z - 2*w*y, 2*y*z + 2*w*x, 1 - 2*x*x - 2*y*y]])
        out.append((name, cid, R.T, -R.T @ np.array([tx, ty, tz])))
    return out


def rotmat_to_qvec(R):
    t = np.trace(R)
    if t > 0:
        s = math.sqrt(t + 1) * 2; q = [0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1 + R[0, 0] - R[1, 1] - R[2, 2]) * 2; q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1 + R[1, 1] - R[0, 0] - R[2, 2]) * 2; q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = math.sqrt(1 + R[2, 2] - R[0, 0] - R[1, 1]) * 2; q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    q = np.array(q); return (q / np.linalg.norm(q)).tolist()


def render_poses(ply: Path, poses: list, out: Path):
    """poses: [(R_wc, center)] in the splat's training frame; pinhole 90 degrees, W x H."""
    import torch
    from gsplat import rasterization
    d = load_ply(ply)
    t = lambda a: torch.from_numpy(np.ascontiguousarray(a)).float().to("cuda")
    means = t(np.stack([d["x"], d["y"], d["z"]], 1)); quats = t(np.stack([d["rot_0"], d["rot_1"], d["rot_2"], d["rot_3"]], 1))
    scales = torch.exp(t(np.stack([d["scale_0"], d["scale_1"], d["scale_2"]], 1))); opac = torch.sigmoid(t(d["opacity"]))
    dc = np.stack([d["f_dc_0"], d["f_dc_1"], d["f_dc_2"]], 1)[:, None, :]
    rest_names = sorted((n for n in d.dtype.names if n.startswith("f_rest_")), key=lambda s: int(s.split("_")[-1]))
    if rest_names:
        rest = np.stack([d[n] for n in rest_names], 1); k = rest.shape[1] // 3
        sh = np.concatenate([dc, rest.reshape(-1, 3, k).transpose(0, 2, 1)], 1)
    else:
        sh = dc
    sh = t(sh); degree = int(round(math.sqrt(sh.shape[1]))) - 1
    f = (W / 2) / math.tan(math.radians(90) / 2)
    K = torch.tensor([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1]], device="cuda").float()
    out.mkdir(parents=True, exist_ok=True)
    cover = []
    for i, (Rwc, c) in enumerate(poses):
        view = np.eye(4); view[:3, :3] = Rwc.T; view[:3, 3] = -Rwc.T @ c
        with torch.no_grad():
            rgb, alpha, _ = rasterization(means, quats, scales, opac, sh, t(view)[None], K[None], W, H, sh_degree=degree, packed=False)
        Image.fromarray((rgb[0].clamp(0, 1).cpu().numpy() * 255).astype(np.uint8)).save(out / f"{i:04d}.png")
        cover.append(float(alpha[0].mean()))
    return cover, f


def run_job(inp: dict):
    t0 = time.time()
    api = Api(inp["api"], inp["job"])
    r = api.call("POST", "claim", json={"worker": WORKER, "versions": [], "job": inp["job"]})
    if r.status_code == 204:
        return {"error": "the job is not waiting"}
    job = r.json()
    try:
        n, off_steps, yaw, timestep = int(inp.get("views", 60)), float(inp.get("offsetSteps", 2)), float(inp.get("yaw", 12)), int(inp.get("timestep", 250))
        shutil.rmtree(WORK, ignore_errors=True); WORK.mkdir(parents=True)
        api.progress(0.02, "Fixer: loading the model")
        ensure_models()
        api.progress(0.1, "Fixer: fetching the first training's splat")
        tar = WORK / "base.tar"
        with api.call("GET", f"dataset?job={inp['job']}&worker={WORKER}&name=base.tar", stream=True, timeout=600) as resp:
            if resp.status_code != 200:
                raise RuntimeError("no saved base.tar for this tour: process it from the video once with the Fixer-ready worker first")
            with open(tar, "wb") as f:
                for chunk in resp.iter_content(8 << 20):
                    f.write(chunk)
        base = WORK / "base"; base.mkdir()
        subprocess.run(["tar", "-xf", str(tar), "-C", str(base)], check=True); tar.unlink()
        tf = base / "scene_transform.json"
        if tf.exists():
            d = json.loads(tf.read_text())["train_from_world"]
            sc, Rs, ts = float(d["scale"]), np.array(d["rotation"]["matrix_3x3"], float), np.array(d["translation"], float)
        else:
            sc, Rs, ts = 1.0, np.eye(3), np.zeros(3)
        imgs = read_images_full(base / "sparse" / "images.bin")
        imgs.sort(key=lambda x: x[0])
        # the spacing of the walk: median step between neighbouring pictures of one camera
        first = [i for i in imgs if i[0].split("/")[0] == imgs[0][0].split("/")[0]]
        steps = [np.linalg.norm(first[k + 1][3] - first[k][3]) for k in range(len(first) - 1)]
        step = float(np.median([x for x in steps if x > 0])) if steps else 0.3
        offset = off_steps * step
        idx = np.linspace(0, len(imgs) - 1, n).round().astype(int)
        world, train = [], []
        for k, i in enumerate(idx):
            _, _, Rwc, c = imgs[i]
            a = math.radians(yaw) * (1 if k % 2 == 0 else -1)
            x, y, z = Rwc[:, 0], Rwc[:, 1], Rwc[:, 2]
            z2 = math.cos(a) * z + math.sin(a) * x; x2 = math.cos(a) * x - math.sin(a) * z
            c2 = c + offset * x * (1 if k % 2 == 0 else -1)
            R2 = np.stack([x2, y, z2], 1)
            world.append((R2, c2))
            train.append((Rs @ R2, sc * (Rs @ c2) + ts))
        api.progress(0.3, f"Fixer: rendering {n} views ({offset:.3g} to the side, {yaw:g} degrees turned; spacing of the walk {step:.3g})")
        before = WORK / "before"
        cover, f = render_poses(base / "splat.ply", train, before)
        api.progress(0.5, f"Fixer: mean coverage {np.mean(cover):.2f}; cleaning the views")
        after = WORK / "after"
        subprocess.run([sys.executable, str(FIXER_SRC / "src" / "inference_pretrained_model.py"), "--model", str(MODELS / "pretrained" / "pretrained_fixer.pkl"),
                        "--input", str(before), "--output", str(after), "--timestep", str(timestep)], check=True, cwd=str(FIXER_SRC),
                       env={**os.environ, "PYTHONPATH": "/opt/Fixer/src"})
        ex = WORK / "extras"; (ex / "images").mkdir(parents=True)
        kept, pairs, diffs, entries = 0, [], [], []
        for k, p in enumerate(sorted(before.glob("*.png"))):
            if cover[k] < 0.6:                       # mostly empty: nothing for Fixer to repair, and no good picture to train on
                continue
            cand = [after / p.name] if (after / p.name).exists() else sorted(after.rglob(p.stem + "*"))
            if not cand:
                continue
            b_im, a_im = Image.open(p).convert("RGB"), Image.open(cand[0]).convert("RGB").resize((W, H))
            diffs.append(float(np.abs(np.asarray(b_im, float) - np.asarray(a_im, float)).mean()))
            kept += 1
            fn = f"{kept:04d}.jpg"
            a_im.save(ex / "images" / fn, "JPEG", quality=95)
            R2, c2 = world[k]
            Rcw = R2.T
            entries.append({"file": fn, "qvec": rotmat_to_qvec(Rcw), "tvec": (-Rcw @ c2).tolist()})
            if len(pairs) < 8:
                pair = Image.new("RGB", (W * 2 + 8, H), (255, 255, 255)); pair.paste(b_im, (0, 0)); pair.paste(a_im, (W + 8, 0)); pairs.append(pair.resize((W + 4, H // 2)))
        if not entries:
            raise RuntimeError("No usable views: the renders were mostly empty (check that the splat and cameras share a frame)")
        (ex / "extras.json").write_text(json.dumps({"camera": {"w": W, "h": H, "f": f}, "images": entries}))
        etar = WORK / "extras.tar"
        subprocess.run(["tar", "-cf", str(etar), "-C", str(ex), "."], check=True)
        api.progress(0.9, f"Fixer: saving {kept} views ({etar.stat().st_size / 1e6:.0f} MB); mean change {np.mean(diffs):.2f}/255")
        with open(etar, "rb") as fh:
            api.call("PUT", f"output?job={inp['job']}&worker={WORKER}&name=extras.tar&kind=dataset", data=fh, headers={"content-length": str(etar.stat().st_size)}, timeout=600).raise_for_status()
        sheet = Image.new("RGB", (pairs[0].width, sum(p.height + 4 for p in pairs)), (255, 255, 255)); y = 0
        for p in pairs:
            sheet.paste(p, (0, y)); y += p.height + 4
        buf = io.BytesIO(); sheet.save(buf, "JPEG", quality=80)
        api.call("PUT", f"preview?job={inp['job']}&worker={WORKER}&step=fixer", data=buf.getvalue(), headers={"content-length": str(len(buf.getvalue()))}, timeout=120)
        api.call("POST", "done", json={"job": inp["job"], "worker": WORKER, "ok": True, "result": {"views": kept, "coverage": round(float(np.mean(cover)), 3), "mean_change": round(float(np.mean(diffs)), 2), "seconds": round(time.time() - t0)}})
        return {"ok": True, "views": kept}
    except Exception as e:
        log("FAILED", repr(e))
        api.call("POST", "done", json={"job": inp["job"], "worker": WORKER, "ok": False, "error": f"Fixer: {e}"[:900]})
        return {"error": str(e)}


def entry(event):
    return run_job(event["input"]) if event["input"].get("job") else handler(event)


runpod.serverless.start({"handler": entry})
