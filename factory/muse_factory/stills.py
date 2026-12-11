"""Phim từ ảnh: a scene with no Muse video becomes its keyframe in motion.

Muse sometimes refuses video for an account or region ("không khả dụng ở khu vực") while it
still draws pictures. With the film's post option `stills` on, `films.produce_episode` uses a
finished Muse clip when there is one, else this: the scene's keyframe (a Muse picture, image
quota only) moved like the scene's camera (push in, pull out, pan, crane), silent, its dialogue
shown by the episode subtitles. Idea taken from iMuse 1.4.0 ("Phim từ ảnh"). ffmpeg only.
"""

from __future__ import annotations

from pathlib import Path

from .media import NORM_X264, SIZES, _ffmpeg

FPS = 24
OVERSCAN = 3      # zoompan works on a 3x picture so its whole-pixel steps are 1/3 px on screen (no shimmer)
ZOOM = 0.12       # push in / pull out: 12 % over the shot, a slow dolly
PAN_ZOOM = 1.12   # pans and cranes travel over a picture zoomed this much
GENTLE = 0.05     # static / handheld shots still breathe a little (a frozen picture reads as broken)

# writer.MOVES (and free camera notes) -> motion; the first keyword found wins
_KEYWORDS = (("kéo ra", "out"), ("dolly zoom", "in"), ("đẩy", "in"), ("cẩu lên", "up"), ("cẩu xuống", "down"),
             ("flycam", "down"), ("lia", "pan"), ("tracking", "pan"), ("trượt", "pan"), ("xoay quanh", "pan"),
             ("đi theo", "pan"), ("steadicam", "in"), ("whip", "pan"))
MOTIONS = ("in", "out", "left", "right", "up", "down", "gentle")


def motion_for(scene: dict, index: int) -> str:
    """The move a still makes for this scene; pans alternate direction so cuts do not repeat."""
    text = f"{scene.get('camera') or ''} {scene.get('camera_note') or ''}".lower()
    for word, motion in _KEYWORDS:
        if word in text:
            return ("right", "left")[index % 2] if motion == "pan" else motion
    return "gentle"


def _zoompan(motion: str, frames: int, width: int, height: int) -> str:
    p = f"(on/{max(1, frames - 1)})"
    centre_x, centre_y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    z, x, y = {
        "in": (f"1+{ZOOM}*{p}", centre_x, centre_y),
        "out": (f"{1 + ZOOM}-{ZOOM}*{p}", centre_x, centre_y),
        "right": (str(PAN_ZOOM), f"(iw-iw/zoom)*{p}", centre_y),
        "left": (str(PAN_ZOOM), f"(iw-iw/zoom)*(1-{p})", centre_y),
        "up": (str(PAN_ZOOM), centre_x, f"(ih-ih/zoom)*(1-{p})"),
        "down": (str(PAN_ZOOM), centre_x, f"(ih-ih/zoom)*{p}"),
        "gentle": (f"1+{GENTLE}*{p}", centre_x, centre_y),
    }[motion]
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={FPS}"


def still_clip(image: Path, dest: Path, seconds: float, aspect: str, motion: str) -> Path:
    """`image` filling the frame of `aspect` (cropped, never letterboxed) and moving by `motion`
    for `seconds`, with a silent stereo track like every Muse clip. Cached on the image's time."""
    if motion not in MOTIONS:
        raise ValueError(motion)
    if dest.is_file() and dest.stat().st_mtime >= image.stat().st_mtime:
        return dest
    width, height = SIZES.get(aspect, SIZES["9:16"])
    frames = max(FPS, round(seconds * FPS))
    big_w, big_h = width * OVERSCAN, height * OVERSCAN
    video = (f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={big_w}:{big_h},"
             f"setsar=1,{_zoompan(motion, frames, width, height)},format=yuv420p")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".tmp.mp4")
    length = f"{frames / FPS:.3f}"
    try:
        _ffmpeg(["-i", str(image), "-f", "lavfi", "-t", length, "-i", "anullsrc=r=48000:cl=stereo",
                 "-filter_complex", f"[0:v]{video}[v]", "-map", "[v]", "-map", "1:a", "-frames:v", str(frames),
                 *NORM_X264, "-r", str(FPS), "-c:a", "aac", "-b:a", "128k", "-t", length,
                 "-movflags", "+faststart", str(tmp)], 600, "dựng cảnh từ ảnh")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def scene_clip(image: Path | None, scene: dict, index: int, aspect: str, folder: Path, job: str) -> Path | None:
    """The moving still for one scene (None without a keyframe). The motion and length are in the
    file name, so editing the scene's camera or duration makes a new clip."""
    if image is None or not image.is_file():
        return None
    motion = motion_for(scene, index)
    seconds = float(scene.get("duration") or 10)
    return still_clip(image, folder / f"{job}-{motion}-{seconds:g}s.mp4", seconds, aspect, motion)


def is_still(clip: Path) -> bool:
    return clip.parent.name == "anh"
