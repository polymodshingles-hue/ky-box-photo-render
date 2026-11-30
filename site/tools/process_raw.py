"""Process-first run: masks, renders and review sheets for every original, with no catalog (meta) needed.
Outputs stay in _work/processed. Use process_all.py later, after cataloging, to name and deliver finals.
Usage: python site/tools/process_raw.py [PROJECT ...]   (resumable; rerun until it prints RAW DONE)"""
import os
import sys

os.environ['KYBOX_RAW'] = '1'
import pipeline as F
import make_masks
import make_review
import run_batch


def main(selected):
    with F.writer():
        make_masks.run(selected)
        code = run_batch.run(selected)
        make_review.run(selected)
    print('RAW DONE (CHECK rows are held for review)' if not code else
          'RAW INCOMPLETE. See PENDING, CHECK and ERROR lines above; rerun if it timed out.')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
