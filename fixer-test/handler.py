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
                   env={**os.environ, "PYTHONPATH": "/opt/cosmos-predict2:/opt/Fixer/src"})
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


runpod.serverless.start({"handler": handler})
