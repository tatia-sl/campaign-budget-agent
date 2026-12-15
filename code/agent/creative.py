"""Creative inspection: images and video frames go to a vision model.

Video frames were pre-extracted at 1 fps into ``cache/media/frames/<stem>/tNNN.jpg``
(frame tNNN shows second NNN-1 of the original video), so the agent can run
without ffmpeg. Audio tracks are in ``cache/media/audio_<stem>.mp3`` and are
transcribed on demand with the OpenAI transcription API.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
from pathlib import Path

from . import tools as T

MEDIA_CACHE = Path(__file__).resolve().parents[1] / "cache" / "media"
_DESC_CACHE = Path(__file__).resolve().parents[1] / "cache" / "creative"


DETAIL = os.environ.get("CREATIVE_IMAGE_DETAIL", "high")  # was "low": small on-screen text blurred


def _b64(p: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()


def _b64_bytes(b: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(b).decode()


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
        "For video, give a timestamped shot list using the frame labels (mm:ss) and say when the product/demo and any on-screen text first appear. "
        "For any small or uncertain text, say where it is as a box in fractions of the image (x0,y0,x1,y1) so it can be zoomed, and mark it UNCERTAIN instead of guessing.\n"
        f"Ad copy: {ad['ad_copy']!r}\nCTA button: {ad['cta']!r}\n"
        + (f"Focus for this review: {focus}\n" if focus else "")
        + "Be factual and concise (max ~180 words)."
    )}]
    if mf["kind"] == "image":
        for i, p in enumerate(mf["images"][:6]):
            content.append({"type": "text", "text": f"Image {i + 1}: {p.name}"})
            content.append({"type": "image_url", "image_url": {"url": _b64(p), "detail": DETAIL}})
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
            content.append({"type": "image_url", "image_url": {"url": _b64(f), "detail": DETAIL}})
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


def zoom_creative(llm, ad_id: str, region: dict, at_s: float | None = None, image_index: int = 1, scale: int = 3) -> dict:
    """Crop a region from the native image or video frame, enlarge it (Lanczos) and read it blind.

    region: fractions of the image {x0, y0, x1, y1}. The vision model gets only the crop and a
    neutral instruction (no expected reading), so it can't confirm what the agent hopes to see.
    """
    from PIL import Image  # pillow

    ad = T.get_ad(ad_id)
    if not ad:
        return {"error": f"unknown ad {ad_id}"}
    mf = media_files(ad)
    if mf["kind"] == "image":
        imgs = mf["images"]
        if not imgs:
            return {"error": "no image file"}
        src = imgs[max(0, min(len(imgs), int(image_index or 1)) - 1)]
        label = src.name
    elif mf["kind"] == "video":
        if not mf["frames"]:
            return {"error": "no extracted frames"}
        sec = int(at_s or 0)
        src = min(mf["frames"], key=lambda f: abs(_frame_sec(f) - sec))
        label = f"{Path(ad['media_path']).name} @ {_frame_sec(src) // 60:02d}:{_frame_sec(src) % 60:02d}"
    else:
        return {"error": "text-only ad: nothing to zoom", "ad_copy": ad["ad_copy"], "cta": ad["cta"]}
    try:
        x0, y0, x1, y1 = (float(region[k]) for k in ("x0", "y0", "x1", "y1"))
    except (KeyError, TypeError, ValueError):
        return {"error": "region must be {x0,y0,x1,y1} fractions"}
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    if x1 - x0 < 0.02 or y1 - y0 < 0.02:
        return {"error": "region too small"}
    im = Image.open(src).convert("RGB")
    W, H = im.size
    box = (int(x0 * W), int(y0 * H), max(int(x1 * W), int(x0 * W) + 1), max(int(y1 * H), int(y0 * H) + 1))
    crop = im.crop(box)
    s_ = max(1, min(scale, int(1536 / max(crop.size))))
    crop = crop.resize((crop.width * s_, crop.height * s_), Image.LANCZOS)
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    out = {"ad_id": ad_id, "source": label, "box_px": box, "native_size": [W, H], "enlarged": s_}
    if llm is None:
        return out | {"reading": "(offline mode: zoom prepared, not read)"}
    key = hashlib.sha1(json.dumps([ad_id, label, box, s_, llm.vision_model]).encode()).hexdigest()[:12]
    _DESC_CACHE.mkdir(parents=True, exist_ok=True)
    cpath = _DESC_CACHE / f"zoom_{ad_id}_{key}.json"
    if cpath.exists():
        return json.loads(cpath.read_text())
    content = [
        {"type": "text", "text": "This is an enlarged crop of an ad image. Transcribe verbatim every piece of text you can read, "
                                 "then list logos, products and numbers visible. Mark anything you cannot read with certainty as "
                                 "[unreadable]. Do not guess or complete partial words."},
        {"type": "image_url", "image_url": {"url": _b64_bytes(buf.getvalue()), "detail": "high"}},
    ]
    msg, _ = llm.chat([{"role": "user", "content": content}], model=llm.vision_model, max_tokens=2000)
    out["reading"] = msg.get("content") or ""
    cpath.write_text(json.dumps(out, ensure_ascii=False))
    return out
