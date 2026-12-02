"""spin_sheet.py s004 [s005 ...] -> _work/sheets/<label>.jpg : 8 frames + 8 close-ups of the top edge, for human review."""
import sys, glob
from pathlib import Path
from PIL import Image
root = Path(__file__).resolve().parents[2]; (root / '_work/sheets').mkdir(exist_ok=True)
for lab in sys.argv[1:]:
    fs = sorted(glob.glob(str(root / 'PHOTOS/3-SPIN' / lab / 'frames/*.webp')))
    if not fs: print(lab, 'no frames'); continue
    pick = fs[::max(1, len(fs) // 8)][:8]; w = 360
    ims = [Image.open(f).convert('RGBA') for f in pick]; ims = [i.resize((w, int(i.height * w / i.width))) for i in ims]
    h = max(i.height for i in ims); S = Image.new('RGB', (w * 4, h * 2), 'white')
    for k, i in enumerate(ims): S.paste(i, ((k % 4) * w, (k // 4) * h), i)
    S.save(root / '_work/sheets' / (lab + '.jpg'), quality=85); print(lab, 'sheet ok')
