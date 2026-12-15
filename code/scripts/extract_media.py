"""Extract 1 fps frames (native resolution) and mono audio from the dataset videos into code/cache/media/.

Needs ffmpeg on PATH. Run once from the repository root:
    python3 code/scripts/extract_media.py
"""
import os
import subprocess
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
DATASET = Path(os.environ.get("CAMPAIGN_DATASET", CODE.parent / "dataset"))
OUT = CODE / "cache" / "media"


def main():
    videos = sorted((DATASET / "media").rglob("*.mp4"))
    if not videos:
        raise SystemExit(f"No videos found in {DATASET / 'media'}")
    for v in videos:
        frames = OUT / "frames" / v.stem
        frames.mkdir(parents=True, exist_ok=True)
        # tNNN.jpg shows second NNN-1 of the video
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(v), "-vf", "fps=1", "-q:v", "2",
                        str(frames / "t%03d.jpg")], check=True)
        # A video without an audio track simply gets no mp3
        subprocess.run(["ffmpeg", "-loglevel", "quiet", "-y", "-i", str(v), "-vn", "-ac", "1",
                        str(OUT / f"audio_{v.stem}.mp3")], check=False)
        print(v.stem)


if __name__ == "__main__":
    main()
