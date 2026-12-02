"""Run the next unfinished spin: spin_next.py FIRST LAST  (video numbers, 1-based, in sorted order of the 11-30 video folder; label s###).
Each call does up to ~170 s of work and prints SPIN DONE / SPIN INCOMPLETE / BATCH DONE. Rerun until BATCH DONE."""
import sys, subprocess, glob, os
from pathlib import Path
root = Path(__file__).resolve().parents[2]
vids = sorted(glob.glob(str(root / 'PHOTOS/1b-VIDEOS/_unsorted-2026-11-30/*.mp4')))
a, b = int(sys.argv[1]), int(sys.argv[2])
for i in range(a, b + 1):
    label = 's%03d' % i
    if (root / 'PHOTOS/3-SPIN' / label / 'index.html').exists() or (root / 'PHOTOS/3-SPIN/_failed' / label).exists():
        continue
    r = subprocess.run([sys.executable, '-u', str(root / 'site/tools/spin_one.py'), vids[i - 1], label], capture_output=True, text=True, cwd=root)
    print(label, (r.stdout.strip().splitlines() or [r.stderr[-200:]])[-1])
    sys.exit(0)
print('BATCH DONE')
