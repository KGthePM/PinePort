#!/usr/bin/env python3
"""Assemble frames.tsv + frames/ into the demo GIF and MP4.

Run: python3 assemble.py
Writes /tmp/ppdemo/pineport-demo.{gif,mp4} for review before copying into docs/.
"""
import os
import pathlib
import subprocess

SCRATCH = pathlib.Path("/tmp/ppdemo")
rows = [(f, float(t)) for f, t in
        (line.split("\t") for line in (SCRATCH / "frames.tsv").read_text().splitlines())]

with open(SCRATCH / "concat.txt", "w") as c:
    for i, (f, t) in enumerate(rows):
        dur = (rows[i + 1][1] - t) if i + 1 < len(rows) else 0.04
        c.write(f"file 'frames/{f}'\nduration {max(dur, 0.02):.3f}\n")
    c.write(f"file 'frames/{rows[-1][0]}'\n")  # concat demuxer needs the last frame twice

# GIF: 300px/10fps/64 colors ~2MB. The bayer texture reads as intentional
# grain on this flat-palette UI; paletteuse dithering costs almost nothing here.
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                "-i", str(SCRATCH / "concat.txt"),
                "-vf", "scale=300:-1:flags=lanczos,fps=10,split[a][b];"
                       "[a]palettegen=max_colors=64[p];"
                       "[b][p]paletteuse=dither=bayer:bayer_scale=5",
                str(SCRATCH / "pineport-demo.gif")], check=True)

subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                "-i", str(SCRATCH / "concat.txt"), "-vf", "fps=25",
                "-c:v", "libx264", "-crf", "24", "-preset", "medium",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(SCRATCH / "pineport-demo.mp4")], check=True)

for name in ("pineport-demo.gif", "pineport-demo.mp4"):
    p = SCRATCH / name
    print(p, os.path.getsize(p) // 1024, "KB")
