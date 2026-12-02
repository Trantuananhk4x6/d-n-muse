"""How much does each x264 generation of the film chain cost, and what chain is cleaner?

For a few real Muse clips: cut a 4 s excerpt, run it through the current chain (normalize ->
xfade re-encode -> [extra chunk level] -> finish 1080p) and through candidate chains, and measure
every stage against the untouched source (same geometry, no compression):
  PSNR-Y, SSIM (All), VMAF (libvmaf, default model) - fidelity
  hf_err  = RMS of the fine-detail (luma minus gaussian blur) difference to the source: added grain,
            ringing and block noise; 0 = identical fine detail
  hf_gain = fine-detail energy of the stage / of the source: > 1 = sharper or noisier than the
            source, < 1 = smoothed
  Mbps    = video bitrate of the stage file
Also: Y range of the source (colour range check).

Read-only on output/: excerpts and stage files go to a temp folder, results to
spikes/out/encode_audit.json. Run: python spikes/encode_audit.py [--clips a.mp4 b.mp4 ...]
"""

from __future__ import annotations

import argparse
import math
import re
import shutil
import tempfile
import time
from pathlib import Path

from _common import ROOT, ffmpeg, save
from muse_factory.media import LOOKS  # noqa: E402  (the other session's film looks, measured as they are)

SECONDS = 4.0
START = 2.0
# containers round timestamps differently (mkv 1 ms vs mp4 1/12288 s): number the frames so the
# two-input filters pair frame n with frame n, not a neighbour
SYNC = "setpts=N/(24*TB)"
SIGMA = 1.5   # high-pass: luma minus gaussian blur of this sigma = grain / fine detail
DEFAULT_CLIPS = [
    "output/phim-1201e7d741/clips/t01-s1cbc6f.mp4",
    "output/phim-1201e7d741/clips/t01-s54bdb6.mp4",
    "output/phim-11308feda7/clips/t01-s17538c.mp4",
    "output/phim-11308feda7/clips/t01-s27d338.mp4",
]
SIZES = {"9:16": (720, 1280), "16:9": (1280, 720)}
SIZES_1080 = {"9:16": (1080, 1920), "16:9": (1920, 1080)}

X264_CUR = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
LOSSLESS = ["-c:v", "libx264", "-preset", "veryfast", "-qp", "0"]
NEAR = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "8"]
NEAR4 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "4"]
FINAL_16 = ["-c:v", "libx264", "-preset", "slow", "-tune", "film", "-crf", "16",
            "-profile:v", "high", "-pix_fmt", "yuv420p"]
FINAL_14 = ["-c:v", "libx264", "-preset", "slow", "-tune", "film", "-crf", "14",
            "-profile:v", "high", "-pix_fmt", "yuv420p"]
FINAL_18 = X264_CUR + ["-pix_fmt", "yuv420p"]
# VBV cap: grain (media.LOOKS) costs ~42 Mbps at crf 16; clean Muse footage peaked at 14 Mbps
FINAL_16_CAP = FINAL_16 + ["-maxrate", "20M", "-bufsize", "40M"]
UNSHARP_CUR = "unsharp=5:5:0.6:5:5:0.0"
UNSHARP_SOFT = "unsharp=3:3:0.3:3:3:0.0"
# what media.SHARPEN was on disk when this audit ran (another session raised it, by eye)
SHARPEN_LIVE = "unsharp=5:5:0.9:5:5:0.0,unsharp=3:3:0.35:3:3:0.0"


def lanczos(w: int, h: int) -> str:
    return f"scale={w}:{h}:flags=lanczos"


# chain = list of (stage name, vf or "", encoder args, compare at 1080?)
def chains(aspect: str) -> dict[str, list[tuple[str, str, list[str], bool]]]:
    w, h = SIZES_1080[aspect]
    up = lanczos(w, h)
    return {
        "A_current": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                      ("xfade2", "", X264_CUR, False), ("final", f"{up},{UNSHARP_CUR}", FINAL_18, True)],
        "A_current_3gen": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                           ("final", f"{up},{UNSHARP_CUR}", FINAL_18, True)],
        "B_no_unsharp": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                         ("final", up, FINAL_18, True)],
        "C_lossless_crf18": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                             ("final", up, FINAL_18, True)],
        "D_lossless_crf16_slow_film": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                                       ("final", up, FINAL_16, True)],
        "E_D_soft_unsharp": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                             ("final", f"{up},{UNSHARP_SOFT}", FINAL_16, True)],
        "E2_D_cur_unsharp": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                             ("final", f"{up},{UNSHARP_CUR}", FINAL_16, True)],
        "F_near_crf8_crf16": [("norm", "", NEAR, False), ("xfade", "", NEAR, False),
                              ("final", up, FINAL_16, True)],
        "P_near_crf4_crf16": [("norm", "", NEAR4, False), ("xfade", "", NEAR4, False),
                              ("final", up, FINAL_16, True)],
        "Q_crf4_lossless_crf16": [("norm", "", NEAR4, False), ("xfade", "", LOSSLESS, False),
                                  ("final", up, FINAL_16, True)],
        # what media.py ships after this audit (NORM_X264 -> MASTER_X264 -> SHARPEN + DELIVERY_X264)
        "R_chosen": [("norm", "", NEAR4, False), ("xfade", "", LOSSLESS, False),
                     ("final", f"{up},{UNSHARP_SOFT}", FINAL_16, True)],
        "R_chosen_dien_anh": [("norm", "", NEAR4, False), ("xfade", "", LOSSLESS, False),
                              ("final", f"{up},{UNSHARP_SOFT},{LOOKS['dien-anh']}", FINAL_16, True)],
        "R_cap": [("norm", "", NEAR4, False), ("xfade", "", LOSSLESS, False),
                  ("final", f"{up},{UNSHARP_SOFT}", FINAL_16_CAP, True)],
        "R_cap_dien_anh": [("norm", "", NEAR4, False), ("xfade", "", LOSSLESS, False),
                           ("final", f"{up},{UNSHARP_SOFT},{LOOKS['dien-anh']}", FINAL_16_CAP, True)],
        "G_lossless_crf14": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                             ("final", up, FINAL_14, True)],
        "K_D_live_sharpen": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                             ("final", f"{up},{SHARPEN_LIVE}", FINAL_16, True)],
        "L_live_no_look": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                           ("final", f"{up},{SHARPEN_LIVE}", FINAL_18, True)],
        # looks change the colours on purpose: only hf_gain / Mbps mean something for these
        "L_live_dien_anh": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                            ("final", f"{up},{SHARPEN_LIVE},{LOOKS['dien-anh']}", FINAL_18, True)],
        "N_D_grain_only": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                           ("final", f"{up},{LOOKS['tu-nhien']}", FINAL_16, True)],
        "I_720_current": [("norm", "", X264_CUR, False), ("xfade", "", X264_CUR, False),
                          ("final", "", FINAL_18, False)],
        "J_720_lossless_crf16": [("norm", "", LOSSLESS, False), ("xfade", "", LOSSLESS, False),
                                 ("final", "", FINAL_16, False)],
    }


def run(*args: str, timeout: int = 900) -> str:
    proc = ffmpeg(*args, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-600:])
    return proc.stderr


def bitrate(path: Path) -> float:
    return round(path.stat().st_size * 8 / SECONDS / 1e6, 2)


def fidelity(out: Path, ref: Path, vmaf: bool) -> dict[str, float | None]:
    graph = f"[0:v]{SYNC},split[a0][a1];[1:v]{SYNC},split[b0][b1];[a0][b0]psnr;[a1][b1]ssim"
    log = run("-i", str(out), "-i", str(ref), "-lavfi", graph, "-f", "null", "-")
    p = re.search(r"PSNR y:([0-9.inf]+)", log)
    s = re.search(r"SSIM .*All:([0-9.]+)", log)
    row: dict[str, float | None] = {
        "psnr_y": None if not p or p.group(1) == "inf" else round(float(p.group(1)), 2),
        "ssim": round(float(s.group(1)), 4) if s else None, "vmaf": None}
    if vmaf:
        log = run("-i", str(out), "-i", str(ref), "-lavfi", f"[0:v]{SYNC}[d];[1:v]{SYNC}[r];[d][r]libvmaf=n_threads=12", "-f", "null", "-")
        m = re.search(r"VMAF score: ([0-9.]+)", log)
        row["vmaf"] = round(float(m.group(1)), 2) if m else None
    return row


def _hp(label: str, src: str) -> str:
    return (f"[{src}]{SYNC},format=gray,split[{label}x][{label}y];[{label}y]gblur=sigma={SIGMA}[{label}b];"
            f"[{label}x][{label}b]blend=all_mode=grainextract[{label}]")


def _mse(log: str) -> float:
    m = re.search(r"PSNR y:([0-9.inf]+)", log)
    if not m or m.group(1) == "inf":
        return 0.0
    return 255 ** 2 / 10 ** (float(m.group(1)) / 10)


def hf_energy(path: Path) -> float:
    graph = _hp("h", "0:v") + ";[h]split[h1][h2];[h2]lut=c0=128[f];[h1][f]psnr"
    return math.sqrt(_mse(run("-i", str(path), "-lavfi", graph, "-f", "null", "-")))


def hf_error(out: Path, ref: Path) -> float:
    graph = _hp("o", "0:v") + ";" + _hp("r", "1:v") + ";[o][r]psnr"
    return math.sqrt(_mse(run("-i", str(out), "-i", str(ref), "-lavfi", graph, "-f", "null", "-")))


def y_range(path: Path) -> dict[str, float]:
    log = run("-i", str(path), "-vf", "signalstats,metadata=mode=print", "-f", "null", "-")
    def vals(key: str) -> list[float]:
        return [float(v) for v in re.findall(rf"lavfi\.signalstats\.{key}=([0-9.]+)", log)]
    return {"ymin": min(vals("YMIN")), "ymax": max(vals("YMAX")),
            "ylow_p10": round(min(vals("YLOW")), 1), "yhigh_p90": round(max(vals("YHIGH")), 1)}


def audit(clip: Path, tmp: Path, vmaf: bool, only: list[str]) -> dict:
    info = run("-i", str(clip), "-frames:v", "1", "-f", "null", "-")
    size = re.search(r"Video: .*?, (\d{3,4})x(\d{3,4})", info)
    w, h = int(size.group(1)), int(size.group(2))
    aspect = "9:16" if w < h else "16:9"
    W, H = SIZES[aspect]
    geo = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,"
           "setsar=1,fps=24,format=yuv420p")
    work = tmp / clip.stem
    work.mkdir(parents=True, exist_ok=True)
    # source excerpt in the house geometry, lossless: the reference for every 720p stage
    ref720 = work / "ref720.mkv"
    run("-ss", f"{START}", "-t", f"{SECONDS}", "-i", str(clip), "-an", "-vf", geo, "-c:v", "ffv1", str(ref720))
    bw, bh = SIZES_1080[aspect]
    ref1080 = work / "ref1080.mkv"   # the ideal upscale: lanczos of the source, no sharpening, no compression
    run("-i", str(ref720), "-vf", lanczos(bw, bh), "-c:v", "ffv1", str(ref1080))
    hf_ref = {False: hf_energy(ref720), True: hf_energy(ref1080)}
    hh, mm, ss = re.search(r"Duration: (\d+):(\d+):([0-9.]+)", info).groups()
    length = int(hh) * 3600 + int(mm) * 60 + float(ss)
    result: dict = {"clip": str(clip.relative_to(ROOT)).replace("\\", "/"), "size": f"{w}x{h}", "aspect": aspect,
                    "source_mbps": round(clip.stat().st_size * 8 / length / 1e6, 2),
                    "y_range": y_range(ref720), "hf_ref_720": round(hf_ref[False], 3),
                    "hf_ref_1080": round(hf_ref[True], 3), "chains": {}}
    done: dict[tuple, tuple[Path, float]] = {}   # identical stage prefixes are encoded once
    for name, steps in chains(aspect).items():
        if only and name not in only:
            continue
        prev, key, rows = ref720, (), []
        for n, (stage, vf, enc, big) in enumerate(steps):
            key = key + ((vf, tuple(enc)),)
            if key not in done:
                out = work / f"{name}-{n}-{stage}.mp4"
                t0 = time.time()
                vfargs = ["-vf", vf] if vf else []
                run("-i", str(prev), "-an", *vfargs, *enc, "-movflags", "+faststart", str(out))
                done[key] = (out, round(time.time() - t0, 1))
            out, secs = done[key]
            ref = ref1080 if big else ref720
            row = {"stage": stage, "mbps": bitrate(out), "encode_s": secs,
                   **fidelity(out, ref, vmaf and stage == "final"),
                   "hf_err": round(hf_error(out, ref), 3),
                   "hf_gain": round(hf_energy(out) / hf_ref[big], 3)}
            rows.append(row)
            print(f"  {name:28s} {stage:6s} {row['mbps']:6.2f} Mbps psnr {row['psnr_y']} ssim {row['ssim']} "
                  f"vmaf {row['vmaf']} hf_err {row['hf_err']} hf_gain {row['hf_gain']}", flush=True)
            prev = out
        result["chains"][name] = rows
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", nargs="*", default=DEFAULT_CLIPS)
    ap.add_argument("--no-vmaf", action="store_true")
    ap.add_argument("--only", nargs="*", default=[], help="chain names to run (default: all)")
    ap.add_argument("--out", default="encode_audit.json")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="encode_audit-"))
    results = []
    try:
        for c in a.clips:
            clip = (ROOT / c).resolve()
            print(f"== {c}", flush=True)
            results.append(audit(clip, tmp, not a.no_vmaf, a.only))
            save(a.out, {"seconds": SECONDS, "start": START, "sigma": SIGMA, "clips": results})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # mean over clips per chain + stage
    table: dict[str, dict[str, float]] = {}
    for r in results:
        for name, rows in r["chains"].items():
            for row in rows:
                agg = table.setdefault(f"{name}/{row['stage']}", {})
                for k in ("mbps", "psnr_y", "ssim", "vmaf", "hf_err", "hf_gain", "encode_s"):
                    if row.get(k) is not None:
                        agg.setdefault(k, []).append(row[k])  # type: ignore[union-attr]
    mean = {k: {m: round(sum(v) / len(v), 4) for m, v in agg.items()} for k, agg in table.items()}
    path = save(a.out, {"seconds": SECONDS, "start": START, "sigma": SIGMA, "clips": results,
                                      "mean": mean})
    print("\nmean over clips:")
    for k, v in mean.items():
        print(f"  {k:36s} {v}")
    print(f"-> {path}")


if __name__ == "__main__":
    main()
