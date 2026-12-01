#!/usr/bin/env python3
"""Reframe a finished wide master without cropping it.

  vstudio_reframe.py vertical  IN.mp4 OUT.mp4 [--aspect 9x16|1x1] [--fps 30] [--dim 0.6] [--blur 16]
  vstudio_reframe.py letterbox IN.mp4 OUT.mp4 [--aspect 16x9] [--fps 30]

vertical   scales the master to the full output width and centers it in a band. The rest of
           the frame is a blurred, darkened copy of the same footage. A 2.39:1
           master therefore keeps every pixel; nothing is cropped to a sliver.
letterbox  fits the master inside the aspect with black bars (also uncropped).

Both write H.264 yuv420p tagged BT.709, constant frame rate (default 30 fps), SAR 1:1, and
re-encode the first audio stream as 48 kHz stereo AAC without changing its level. Audio is
optional. Title and end cards are not touched here: a vertical cut needs them re-laid out
for the narrower frame (keep text inside the platform-UI safe area, see SAFE_BOTTOM).
"""
import argparse, json, sys
from pathlib import Path

import vstudio_media as M

ASPECTS = M.ASPECTS
SAFE_TOP = 0.12  # fraction of height covered by platform UI at the top of a 9x16 frame


def _even(n):
    return int(round(n / 2.0)) * 2


def _video_info(src):
    info = M.probe(src)
    if not info["video"]:
        raise RuntimeError(f"no video stream in {src}")
    return info


def _encode_args(fps, has_audio):
    a = ["-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
         "-r", str(fps), "-fps_mode", "cfr", "-video_track_timescale", str(fps * 512),
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
    if has_audio:
        a += ["-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2"]
    return a + ["-movflags", "+faststart"]


def vertical(src, dst, aspect="9x16", fps=30, dim=0.6, blur=16.0):
    """Master full width in the center band, blurred darkened fill above and below."""
    if aspect not in ("9x16", "1x1"):
        raise ValueError("vertical aspect must be 9x16 or 1x1")
    if not 0 <= dim <= 0.95:
        raise ValueError("dim must be between 0 and 0.95")
    info = _video_info(src)
    W, H = ASPECTS[aspect]
    sw, sh = info["video"]["width"], info["video"]["height"]
    band = _even(W * sh / sw)
    if band >= H:
        raise ValueError(f"source {sw}x{sh} is already as tall as {aspect}; use vstudio_media.py normalize")
    y = (H - band) // 2 // 2 * 2
    small_w, small_h = _even(W / 4), _even(H / 4)
    # fps before overlay: a trailing fps filter drops the last CFR frame.
    fc = (f"[0:V:0]fps={fps},split=2[fg][bg];"
          f"[bg]scale={small_w}:{small_h}:flags=fast_bilinear,gblur=sigma={blur / 4:g},"
          f"scale={W}:{H}:flags=bilinear,eq=saturation=0.6,"
          f"colorchannelmixer=rr={1 - dim:g}:gg={1 - dim:g}:bb={1 - dim:g},setsar=1[bg2];"
          f"[fg]scale={W}:{band}:flags=lanczos,setsar=1[fg2];"
          f"[bg2][fg2]overlay=0:{y},setsar=1,format=yuv420p[v]")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-v", "error", "-i", str(src),
           "-filter_complex", fc, "-map", "[v]"]
    if info["audio"]:
        cmd += ["-map", "0:a:0"]
    cmd += _encode_args(fps, bool(info["audio"])) + [str(dst)]
    M.run(cmd)
    return {"width": W, "height": H, "band_height": band, "band_y": y}


def letterbox(src, dst, aspect="16x9", fps=30):
    """Fit the master inside the aspect with black bars; no crop."""
    if aspect not in ASPECTS:
        raise ValueError("aspect must be one of " + ", ".join(sorted(ASPECTS)))
    info = _video_info(src)
    W, H = ASPECTS[aspect]
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,"
          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps},format=yuv420p")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-v", "error", "-i", str(src),
           "-map", "0:V:0"]
    if info["audio"]:
        cmd += ["-map", "0:a:0"]
    cmd += ["-vf", vf] + _encode_args(fps, bool(info["audio"])) + [str(dst)]
    M.run(cmd)
    return {"width": W, "height": H}


def _report(dst, extra):
    info = M.probe(dst)
    out = {"out": str(dst), "width": info["video"]["width"], "height": info["video"]["height"],
           "fps": info["video"]["fps"], "duration": round(info["duration"], 3),
           "sample_rate": info["audio"]["sample_rate"] if info["audio"] else None}
    out.update(extra)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Reframe a wide master without cropping it.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vertical", help="master full width in a center band, blurred darkened fill")
    v.add_argument("inp"); v.add_argument("out")
    v.add_argument("--aspect", choices=["9x16", "1x1"], default="9x16")
    v.add_argument("--fps", type=int, default=30)
    v.add_argument("--dim", type=float, default=0.6, help="how much to darken the fill, 0-0.95 (default 0.6)")
    v.add_argument("--blur", type=float, default=16.0, help="fill blur sigma at full size (default 16)")
    l = sub.add_parser("letterbox", help="fit inside the aspect with black bars")
    l.add_argument("inp"); l.add_argument("out")
    l.add_argument("--aspect", choices=sorted(ASPECTS), default="16x9")
    l.add_argument("--fps", type=int, default=30)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "vertical":
            extra = vertical(a.inp, a.out, a.aspect, a.fps, a.dim, a.blur)
        else:
            extra = letterbox(a.inp, a.out, a.aspect, a.fps)
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(_report(a.out, extra)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
