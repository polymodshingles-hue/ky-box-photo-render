"""One 360 spin from one video, resumable: spin_one.py VIDEO S001 [FRAMES=48].
Steps (each skips finished work, so a timed-out call can simply be rerun):
  1 frames  : ffmpeg, evenly spaced across the whole video, upright, 2160 wide  -> _work/spin_tmp/S001/full/f_001.jpg
  2 masks   : isnet masks (1080 wide)                                          -> _work/spin_tmp/S001/mask/
  3 strip   : removes the turntable from every mask (post_edit.strip_turntable)
  4 build   : build_spin.build -> PHOTOS/3-SPIN/S001/ (frames, poster.jpg, index.html)
Prints SPIN DONE when the spin exists, otherwise SPIN INCOMPLETE (rerun)."""
import os, sys, subprocess, json, time
from pathlib import Path
import numpy as np, cv2
from PIL import Image, ImageOps
sys.path.insert(0, str(Path(__file__).parent))
import pipeline as F, make_spin_masks, build_spin, post_edit as pe

T0 = time.time()
def left(): return 160 - (time.time() - T0)

def main(video, label, n=48):
    video = Path(video); work = F.ROOT / '_work' / 'spin_tmp' / label; full = work / 'full'; mask = work / 'mask'; fin = work / 'mask_final'
    for d in (full, mask, fin): d.mkdir(parents=True, exist_ok=True)
    frames = sorted(full.glob('f_*.jpg'))
    if len(frames) < n:
        dur = float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(video)]).decode().strip())
        for old in full.glob('*'): old.unlink()
        r = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(video), '-vf', f'fps={n}/{dur:.3f},scale=2160:-2', '-frames:v', str(n), '-q:v', '3', str(full / 'f_%03d.jpg')], capture_output=True, text=True, timeout=max(30, left()))
        frames = sorted(full.glob('f_*.jpg'))
        if len(frames) < n - 1: print('frames failed', r.stderr[-300:]); return 1
    todo = [f for f in frames if not (mask / (f.stem + '.png')).exists()]
    if todo:
        from rembg import new_session, remove
        os.environ.setdefault('U2NET_HOME', os.path.expanduser('~/models'))
        sess = new_session('isnet-general-use', providers=['CPUExecutionProvider'])
        for f in todo:
            if left() < 20: print('SPIN INCOMPLETE (masks %d/%d)' % (len(frames) - len(todo), len(frames))); return 1
            with Image.open(f) as im: im = ImageOps.exif_transpose(im).convert('RGB'); im = im.resize((1080, round(1080 * im.height / im.width)))
            m = remove(im, session=sess, only_mask=True); m.save((mask / (f.stem + '.png')).with_suffix('.tmp.png')); os.replace((mask / (f.stem + '.png')).with_suffix('.tmp.png'), mask / (f.stem + '.png'))
            todo = todo[1:]
        return main(video, label, n) if False else (print('SPIN INCOMPLETE (masks done, rerun for strip/build)') or 1)
    for f in frames:
        o = fin / (f.stem + '.png')
        if o.exists(): continue
        if left() < 10: print('SPIN INCOMPLETE (strip)'); return 1
        with Image.open(mask / (f.stem + '.png')) as mm: m = np.asarray(mm.convert('L'))
        with Image.open(f) as im: im = ImageOps.exif_transpose(im).convert('RGB'); im = im.resize((m.shape[1], m.shape[0]))
        raw = np.asarray(im)
        try: s = pe.strip_turntable(raw, ((m > 127) * 255).astype(np.uint8))
        except Exception: s = ((m > 127) * 255).astype(np.uint8)
        if s.sum() < .25 * ((m > 127) * 255).sum(): s = ((m > 127) * 255).astype(np.uint8)       # strip ate the box: keep the original mask for this frame
        Image.fromarray(s).save(o)
    # frames where the strip ate part of the box: rebuild them from the original mask, cut at the box base row and the box's usual width
    bb = {}
    for f in frames:
        with Image.open(fin / (f.stem + '.png')) as mm: b = mm.convert('L').point(lambda v: 255 if v > 127 else 0).getbbox()
        bb[f] = b
    hs = np.array([b[3] - b[1] for b in bb.values()]); ref_h = np.percentile(hs, 75)
    good = [b for b in bb.values() if (b[3] - b[1]) >= .88 * ref_h]
    areas = []
    for f in frames:
        with Image.open(fin / (f.stem + '.png')) as mm: areas.append(int((np.asarray(mm.convert('L')) > 127).sum()))
    areas = np.array(areas, float); N = len(areas)
    nb_med = np.array([np.median([areas[(i + d) % N] for d in range(-4, 5) if d]) for i in range(N)])
    bad = [f for i, f in enumerate(frames) if (bb[f][3] - bb[f][1]) < .88 * ref_h or areas[i] < .88 * nb_med[i]]
    good = [bb[f] for f in frames if f not in bad] or good
    if bad and good:
        ybot = int(np.median([b[3] for b in good])); xl = int(min(b[0] for b in good)); xr = int(max(b[2] for b in good))
        for f in bad:
            with Image.open(mask / (f.stem + '.png')) as mm: m = (np.asarray(mm.convert('L')) > 127)
            m[ybot + int(.01 * m.shape[0]):] = False; m[:, :xl] = False; m[:, xr:] = False
            Image.fromarray(m.astype(np.uint8) * 255).save(fin / (f.stem + '.png'))
        print('rebuilt', len(bad), 'frames from the base row')
    if left() < 60: print('SPIN INCOMPLETE (build next)'); return 1
    with F.writer(): build_spin.build(label, full, fin)
    print('SPIN DONE', label); return 0

if __name__ == '__main__':
    sys.exit(main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 48))
