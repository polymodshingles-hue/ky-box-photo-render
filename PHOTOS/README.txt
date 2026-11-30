PHOTOS - how this is organized (do not rename these folders)

0-DROP        THE inbox. New phone photos and videos land here, loose. Claude sorts them out.
1-ORIGINALS   Original photos, one folder per product (<slug>). NEVER edited or deleted. _MANIFEST.sha256 = hash of every file.
1b-VIDEOS     Original videos (spin shots), one folder per product. NEVER edited or deleted.
2-DONE        Finished, named photos per product. Only this goes to the website, later, on Shawn's say-so.
3-SPIN        Finished 360 spin viewers.
_archive      Old test shots, replaced finals, old review sheets. Keep.

Work files are in _work (masks, meta, processed). _work\_archive = old scripts and backups.
Instructions for the workhorse: WORKHORSE_PROMPT.md in the project root.
Run: python site/tools/process_all.py [slug]
