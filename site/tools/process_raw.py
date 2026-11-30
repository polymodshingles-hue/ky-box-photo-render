"""Process-first run: masks, renders and review sheets for every original, with no catalog (meta) needed.
Outputs stay in _work/processed; passed JPGs are also copied flat into PHOTOS/2-DONE and held ones into PHOTOS/2-HELD. Use process_all.py later, after cataloging, to name and deliver finals.
Usage: python site/tools/process_raw.py [PROJECT ...]   (resumable; rerun until it prints RAW DONE)"""
import os
import sys

os.environ['KYBOX_RAW'] = '1'
import pipeline as F
import make_masks
import make_review
import run_batch
import shutil


def export_flat():
    """Copy each rendered 2400 JPG flat into PHOTOS/2-DONE (passed, 001.jpg...) or PHOTOS/2-HELD (CHECK rows, H001.jpg...).
    Numbers follow sorted project/photo order. The map is PHOTOS/NUMBER-MAP.csv (number, project, original filename, status)."""
    report = F.read_json(F.REPORT, {})
    for folder in ('2-DONE', '2-HELD'):
        out = F.checked(F.ROOT / 'PHOTOS' / folder)
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob('*.jpg'):
            old.unlink()
    n = {'done': 0, 'CHECK': 0}
    rows = ['number,project,original,status,note']
    for key, row in sorted(report.items()):
        if row.get('status') not in n:
            continue
        project, name = key.split('/')
        n[row['status']] += 1
        label = f"{n['done']:03d}" if row['status'] == 'done' else f"H{n['CHECK']:03d}"
        folder = '2-DONE' if row['status'] == 'done' else '2-HELD'
        src = F.PROCESSED / project / (name.rsplit('.', 1)[0] + '.jpg')
        shutil.copy2(src, F.ROOT / 'PHOTOS' / folder / f'{label}.jpg')
        rows.append(f"{label},{project},{name},{row['status']},\"{row.get('qc', '')}\"")
    (F.ROOT / 'PHOTOS' / 'NUMBER-MAP.csv').write_text('\n'.join(rows) + '\n', encoding='utf-8')
    print('Flat export:', n['done'], 'passed in PHOTOS/2-DONE (001...),', n['CHECK'], 'held in PHOTOS/2-HELD (H001...). Map: PHOTOS/NUMBER-MAP.csv')


def main(selected):
    with F.writer():
        make_masks.run(selected)
        code = run_batch.run(selected)
        make_review.run(selected)
        if not selected:
            export_flat()
    print('RAW DONE (CHECK rows are held for review)' if not code else
          'RAW INCOMPLETE. See PENDING, CHECK and ERROR lines above; rerun if it timed out.')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
