"""Creative inspection: images and video frames go to a vision model.

Video frames were pre-extracted at 1 fps into ``cache/media/frames/<stem>/tNNN.jpg``
(frame tNNN shows second NNN-1 of the original video), so the agent can run
without ffmpeg. Audio tracks are in ``cache/media/audio_<stem>.mp3`` and are
transcribed on demand with the OpenAI transcription API.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from . import tools as T

MEDIA_CACHE = Path(__file__).resolve().parents[1] / "cache" / "media"
_DESC_CACHE = Path(__file__).resolve().parents[1] / "cache" / "creative"


def _b64(p: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()


def media_files(ad: dict) -> dict:
    mp = ad.get("media_path") or ""
    if not mp:
        return {"kind": "text_only", "images": [], "frames": [], "audio": None}
    p = T.DATASET / mp
    if mp.endswith(".mp4"):
        stem = Path(mp).stem
        frames = sorted((MEDIA_CACHE / "frames" / stem).glob("t*.jpg"))
        audio = MEDIA_CACHE / f"audio_{stem}.mp3"
        return {"kind": "video", "images": [], "frames": frames, "audio": audio if audio.exists() else None}
    # carousel siblings: name-01.jpg, name-02.jpg ...
    imgs = [p]
    m = re.match(r"(.*)-(\d\d)\.jpg$", p.name)
    if m:
        imgs = sorted(p.parent.glob(m.group(1) + "-??.jpg"))
    return {"kind": "image", "images": [i for i in imgs if i.exists()], "frames": [], "audio": None}


def _frame_sec(p: Path) -> int:
    return int(p.stem[1:]) - 1


def inspect_creative(llm, ad_id: str, focus: str = "", start_s: float | None = None, end_s: float | None = None, max_frames: int = 12) -> dict:
    ad = T.get_ad(ad_id)
    if not ad:
        return {"error": f"unknown ad {ad_id}"}
    mf = media_files(ad)
    base = {"ad_id": ad_id, "brand": ad["brand"], "ad_source": ad["ad_source"], "ad_copy": ad["ad_copy"], "cta": ad["cta"],
            "media_path": ad["media_path"], "media_kind": mf["kind"]}
    if mf["kind"] == "text_only":
        return base | {"description": "No image or video attached; the ad is copy plus CTA only."}
    if llm is None:
        return base | {"description": "(offline mode: visual inspection skipped)",
                       "frames_available": len(mf["frames"]), "images_available": len(mf["images"])}

    key = json.dumps([ad_id, focus, start_s, end_s, max_frames, llm.vision_model])
    _DESC_CACHE.mkdir(parents=True, exist_ok=True)
    import hashlib
    cpath = _DESC_CACHE / f"{ad_id}_{hashlib.sha1(key.encode()).hexdigest()[:12]}.json"
    if cpath.exists():
        return json.loads(cpath.read_text())

    content = [{"type": "text", "text": (
        "You are auditing an ad creative for a media-buying decision. Describe exactly what a viewer sees"
        + (" and hears" if mf["kind"] == "video" else "")
        + ": people, product, background, on-screen text (quote it verbatim), logos, offer, CTA, and anything that could"
        " conflict with eligibility (wrong market, wrong product/SKU, wrong store, missing required cue). "
        "For video, give a timestamped shot list using the frame labels (mm:ss) and say when the product/demo and any on-screen text first appear.\n"
        f"Ad copy: {ad['ad_copy']!r}\nCTA button: {ad['cta']!r}\n"
        + (f"Focus for this review: {focus}\n" if focus else "")
        + "Be factual and concise (max ~180 words)."
    )}]
    if mf["kind"] == "image":
        for i, p in enumerate(mf["images"][:6]):
            content.append({"type": "text", "text": f"Image {i + 1}: {p.name}"})
            content.append({"type": "image_url", "image_url": {"url": _b64(p), "detail": "low"}})
    else:
        frames = mf["frames"]
        if start_s is not None:
            frames = [f for f in frames if _frame_sec(f) >= int(start_s)]
        if end_s is not None:
            frames = [f for f in frames if _frame_sec(f) <= int(end_s)]
        if len(frames) > max_frames:
            step = len(frames) / max_frames
            frames = [frames[int(i * step)] for i in range(max_frames)]
        for f in frames:
            s = _frame_sec(f)
            content.append({"type": "text", "text": f"frame at {s // 60:02d}:{s % 60:02d}"})
            content.append({"type": "image_url", "image_url": {"url": _b64(f), "detail": "low"}})
        if mf["audio"]:
            try:
                tr = llm.transcribe(mf["audio"])
                content.append({"type": "text", "text": f"Audio transcript: {tr}"})
                base["audio_transcript"] = tr
            except Exception as e:  # transcription optional
                base["audio_transcript"] = f"unavailable ({type(e).__name__})"
        base["video_length_s"] = len(mf["frames"])
    msg, _ = llm.chat([{"role": "user", "content": content}], model=llm.vision_model, max_tokens=2500)
    out = base | {"description": msg.get("content") or ""}
    cpath.write_text(json.dumps(out, ensure_ascii=False))
    return out
