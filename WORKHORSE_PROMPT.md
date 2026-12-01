# Photo workhorse: start here

## Paste this (short prompt)
> Read `WORKHORSE_PROMPT.md` in the project root and follow it. Process everything waiting in `PHOTOS/0-DROP` using the PROCESS-FIRST steps below. Never publish, never edit `catalog.json`, never delete or edit originals. Report when done using the format at the bottom.

## PROCESS-FIRST (current mode, engine v17c; read this before anything else)
Images are processed BEFORE any cataloging. No meta files, roles or titles are needed yet.
1. Intake: file each loose photo into `PHOTOS/1-ORIGINALS/<product-slug>/` (copy, verify the sha256, then move the loose copy to `PHOTOS/_archive/`). Videos go to `PHOTOS/1b-VIDEOS/`. Rebuild both `_MANIFEST.sha256` files.
2. Run, repeating until it prints `RAW DONE` or `RAW INCOMPLETE` without a timeout (each call is resumable, use `timeout 170`):
   `python3 -u site/tools/process_raw.py`
3. Passed JPGs are copied flat into `PHOTOS/2-DONE` (numbered `001.jpg`... (held: `H001.jpg`...; map in `PHOTOS/NUMBER-MAP.csv`)) and held ones into `PHOTOS/2-HELD`, automatically. Full outputs and review sheets stay in `_work/processed`.
4. `RAW INCOMPLETE` with only CHECK lines is normal: those photos are held. Report their filenames and reasons. Do NOT edit scripts, overrides, masks or meta, and do not try to fix held photos.
5. Cataloging (meta, roles, `process_all.py` into `2-DONE`) happens later, only after Shawn reviews the images.
Model: this runner needs only Haiku. Any code change is a separate job for Claude.

## What this is
A local pipeline that turns phone photos of rigid boxes (shot in the small booth) into website-gallery images. Engine version is in `site/tools/post_edit.py` (`ENGINE`, now v17b). Everything stays on this computer. Nothing goes to the website until Shawn says so.

## Folder map (PHOTOS)
| Folder | Meaning |
|---|---|
| `0-DROP` | The one inbox. New phone photos and videos land here, loose. |
| `1-ORIGINALS/<slug>/` | Original photos, one folder per product. Never edited, never deleted. `_MANIFEST.sha256` lists a hash of every file. |
| `1b-VIDEOS/<slug or date>/` | Original videos (spin shots). Never edited, never deleted. |
| `2-DONE/<slug>/` | Finished, named photos. Only this goes to the website, later, on Shawn's say-so. |
| `3-SPIN/<slug>/` | Finished 360 spin viewers. |
| `_archive/` | Old test shots, replaced finals, old review sheets. Keep. |
Work files live in `_work/` (masks, meta, processed, reports). `_work/_archive` holds old scripts and backups.

## Intake (your job; a person only reviews)
1. List `PHOTOS/0-DROP`. Look at every photo (contact sheet is fine). Group shots by product: same box, shot minutes apart.
2. Per product choose a slug (lowercase-hyphen). Copy photos into `PHOTOS/1-ORIGINALS/<slug>/`; verify the copy by hash; only then move the original out of `0-DROP`. Videos go to `PHOTOS/1b-VIDEOS/<slug>/`. If a file is not a clear match, leave it in `0-DROP` and list it in the report.
3. Write `_work/meta/<slug>.json`, copying the shape of an existing one (see `_work/meta/arrl-handbook.json`): title, box_style, industry, finishes, notes, and one entry per photo with `file`, `role` and `alt`. Roles: hero, front, back, side, open, insert, finish, set. Role `null` means excluded (blurry, duplicate, tent in frame). Every file in the folder must have an entry or the project is blocked as "unclassified". Set `brand_ok` to null; never guess.
4. Capture rules for the report: matte blue backdrop; light backdrop for blue/navy boxes; white card for glossy stock; lock exposure and white balance; keep headroom in foil highlights; box about 80% of frame; no tent walls in frame.

## Processing (run from the project root, one writer at a time)
1. Masks: `python site/tools/make_masks.py SLUG` (rembg; about 4 s per photo; peak about 2 GB).
2. Render: `python site/tools/process_all.py SLUG` (about 10 s per photo). Omit SLUG for everything. This renders, finalizes into `2-DONE`, and builds review sheets.
3. Exit 0 = complete. Exit 3 = something needs attention: read the PENDING / CHECK / ERROR / HOLD lines and `_work/pending.json`. Each device call is limited to about 170 s; rerun the same command, it resumes and skips finished work.
4. Review sheets: `_work/processed/reviews/<id>/` (white masters and dark cutouts). Inspect cutout edges at 100% on dark and light.
5. Spin from video: extract frames to `~/sp_full/f_001.jpg ...`, then `python site/tools/make_spin_masks.py ~/sp_full ~/sp_mask 0 1`, then `python site/tools/build_spin.py SLUG ~/sp_full ~/sp_mask`. Frames must be numbered and oriented the same; masks must be full-frame.

## Rules that do not bend
- Never edit or delete anything in `1-ORIGINALS`, `1b-VIDEOS` or `0-DROP` originals. Move only after a verified copy.
- Never publish. Never edit `catalog.json`. Never overwrite `2-DONE` by hand; the pipeline replaces a project only when all its photos pass, and keeps one previous version in `_work/previous`.
- When engine code changes, bump `ENGINE` or finished photos will not re-render.
- Silver stays silver. Real blue art is not desaturated. Cream does not go gray.
- Repairs go in `site/tools/overrides.json` with key `slug/filename.jpg` (for example `rect`, `straight_closed_edges`, `square_tips`, `see_through`, `keep_edge_pieces`, `skip`). Say what you changed and why.
- Python on this machine is 3.10. Windows/Ubuntu CI uses newer; keep code compatible with 3.10.

## Known limits (do not "fix" silently)
- Easy-chuck-woodturning needs a reshoot (box touches frame edge).
- Glossy boxes with white reflections can lose a bright edge; use the white card, or add `straight_closed_edges` for known straight boxes.
- Window and white-card gloss were not closely checked in acceptance. Look at them in review.

## Report format (reply with exactly this)
1. Intake: products created (slug, photo count, roles), files left in 0-DROP and why.
2. Results: per project done / CHECK / HOLD / ERROR, with source filename and affected variant for each problem.
3. Time per step and peak memory.
4. Manual repairs made (override key and reason).
5. What Shawn needs to look at, ranked, with file paths.

## SPINS (360 videos) - runs on the PC's Windows Python, detached
Videos wait in `PHOTOS/1b-VIDEOS/<folder>/`. One command per batch; it keeps running after the call returns (Windows side only, via PowerShell):

```
cd "C:\Users\shawn\ky box"; $sc=(Resolve-Path "_work\winenv\Scripts").Path; $env:PATH="$sc;$env:PATH"; $env:U2NET_HOME=(Resolve-Path _work\models).Path
Start-Process -FilePath "$sc\python.exe" -ArgumentList "-u","site\tools\batch_spins.py","FIRST","LAST" -WorkingDirectory (Get-Location) -WindowStyle Hidden
```
FIRST/LAST are video numbers (1-based, sorted order of the video folder); label is `s###`.
- Progress: `_work/batch_spins.log` (one line per try; `BATCH DONE` at the end). Do NOT start a second batch while one runs.
- Finished spins: `PHOTOS/3-SPIN/s###/`. Spins whose final masks are uneven are marked `_work/spin_tmp/s###/FAILED` (light box on white, bad mask): do not retry, list them for the human.
- Review sheets: `python site/tools/spin_sheet.py s004 s005` -> `_work/sheets/<label>.jpg`.
- Same filters as stills (lip trim, dust, hair/lint). Never publish, never edit originals or catalog.json.
- Log every spin in `PHOTOS/SPIN-MAP.csv` (spin,video,status,note).
