"""Run spins unattended: batch_spins.py FIRST LAST  (video numbers, 1-based). Loops spin_one until each spin is done or failed.
Meant to run detached on Windows (KYBOX_BUDGET large). Log: _work/batch_spins.log. Never edits originals."""
import sys, subprocess, glob, os, time
from pathlib import Path
root = Path(__file__).resolve().parents[2]
vids = sorted(glob.glob(str(root / 'PHOTOS/1b-VIDEOS/_unsorted-2026-11-30/*.mp4')))
a, b = int(sys.argv[1]), int(sys.argv[2])
log = open(root / '_work/batch_spins.log', 'a', buffering=1)
def say(*x): log.write(time.strftime('%H:%M:%S ') + ' '.join(map(str, x)) + '\n')
env = dict(os.environ, KYBOX_BUDGET='1500', U2NET_HOME=str(root / '_work/models'))
for i in range(a, b + 1):
    label = 's%03d' % i
    for attempt in range(6):
        if (root / 'PHOTOS/3-SPIN' / label / 'index.html').exists() or (root / '_work/spin_tmp' / label / 'FAILED').exists(): break
        t = time.time()
        r = subprocess.run([sys.executable, '-u', str(root / 'site/tools/spin_one.py'), vids[i - 1], label], capture_output=True, text=True, cwd=root, env=env)
        last = (r.stdout.strip().splitlines() or [r.stderr[-300:]])[-1]
        say(label, 'try', attempt + 1, '%ds' % (time.time() - t), last)
    else:
        say(label, 'GAVE UP after 6 tries')
say('BATCH DONE', a, b)
