# temporary: hands the built app and the screenshots back through the run's annotations (4 KB each, 10 per step)
import base64, glob, io, sys

from PIL import Image

what, part = sys.argv[1], int(sys.argv[2])
if what == "apk":
    data = open("dist/aligned.apk", "rb").read()
else:
    shots = [Image.open(f).convert("RGB") for f in sorted(glob.glob("android/build/shots/*.png"))]
    w = 270
    small = [s.resize((w, s.height * w // s.width)) for s in shots]
    board = Image.new("RGB", ((w + 8) * len(small), max(s.height for s in small)), (255, 0, 255))
    for i, s in enumerate(small):
        board.paste(s, (i * (w + 8), 0))
    b = io.BytesIO()
    board.save(b, "JPEG", quality=50)
    data = b.getvalue()
t = base64.b64encode(data).decode()
for i in range(part * 10, min(part * 10 + 10, (len(t) + 3999) // 4000)):
    print(f"::notice title={what} {i}::{t[i * 4000:(i + 1) * 4000]}")
