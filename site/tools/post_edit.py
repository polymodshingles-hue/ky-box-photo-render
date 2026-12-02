#!/usr/bin/env python3
"""Local studio renderer. Run post_edit.py IN.jpg OUT_BASE, or --maskcheck DIR SHEET.jpg."""
import sys, os, json, glob, numpy as np, cv2
from pathlib import Path
import tempfile
from PIL import Image, ImageOps, ImageCms

SRGB_PROFILE = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
import pipeline as flow

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = "v17i"

def validate_output(path, source=None):
    dest = Path(path).resolve()
    protected = (flow.ORIGINALS, flow.ROOT / 'site')
    if dest == source or any(dest.is_relative_to(root) for root in protected):
        raise ValueError(f'Protected output destination: {dest}')

def mask_path(src):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), '_work', 'masks', os.path.basename(os.path.dirname(os.path.abspath(src))), os.path.splitext(os.path.basename(src))[0]+'.png')

def backdrop_sample(a, fg):
    """Backdrop color from a ring along the photo border, with the (widened) box mask excluded. Returns (rgb median or None, clean fraction of photo)."""
    _f = 8; a = a[::_f, ::_f]; fg = fg[::_f, ::_f]          # analysis at 1/8 scale: same colour within 1 level, ~100x faster
    h, w = a.shape[:2]; k = max(3, int(max(h, w)*.03))
    wide = cv2.dilate((fg > 127).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    ring = np.zeros((h, w), bool); bw = max(2, int(min(h, w)*.08)); ring[:bw] = True; ring[-bw:] = True; ring[:, :bw] = True; ring[:, -bw:] = True
    sel = ring & (wide == 0); frac = float(sel.mean())
    if frac < .02: return None, frac
    return np.median(a[sel].reshape(-1, 3).astype(float), 0), frac

def _chroma(a, m):
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); A, B = lab[..., 1]-128, lab[..., 2]-128
    return float(np.sqrt(A**2+B**2)[m].mean()) if m.any() else 0.0

def art_protect(a, fg):
    """1 = plain paper (bounce cast may be removed), 0 = printed art (leave its colour alone). Art = pixels whose a*/b* differ from the smooth paper colour around them."""
    m = fg > 127; h, w = m.shape; k = 128.0/max(h, w); sz = (max(8, int(w*k)), max(8, int(h*k)))
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB); ms = cv2.resize(m.astype(np.uint8), sz, interpolation=cv2.INTER_NEAREST) > 0
    if ms.sum() < 20: return np.ones((h, w), np.float32)
    out = []
    for c in (1, 2):
        s = cv2.resize(lab[..., c], sz, interpolation=cv2.INTER_AREA); s[~ms] = int(np.median(s[ms]))
        out.append(cv2.resize(cv2.medianBlur(s, 41), (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32))
    d = np.sqrt((lab[..., 1].astype(np.float32)-out[0])**2+(lab[..., 2].astype(np.float32)-out[1])**2)
    return cv2.GaussianBlur(1-np.clip((d-5)/5.0, 0, 1), (0, 0), 1.5)

def _atomic(img, path, fmt, **kw):
    """Save to a temp name then rename, so a killed run never leaves a truncated deliverable."""
    validate_output(path)
    kw.setdefault('icc_profile', SRGB_PROFILE)
    with tempfile.NamedTemporaryFile(dir=Path(path).parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        img.save(tmp, fmt, **kw)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def load(p):
    im = ImageOps.exif_transpose(Image.open(p)); icc = im.info.get('icc_profile')
    if icc:                                     # wide-gamut phone shots (Display P3) must be converted to sRGB, not just relabelled
        try:
            import io
            im = ImageCms.profileToProfile(im.convert('RGB'), ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile('sRGB'), outputMode='RGB')
        except (OSError, ValueError, ImageCms.PyCMSError) as exc:
            raise ValueError(f'Invalid embedded ICC profile in {p}') from exc
    return np.array(im.convert('RGB'))

def wb(a, med=None):
    """med = measured backdrop color (from the photo border, outside the box). None = old top-strip reading."""
    h, w, _ = a.shape
    if med is None:
        top = a[:int(h*.12), int(w*.25):int(w*.75)].reshape(-1, 3).astype(float)
        med = np.median(top, 0)
    med = np.maximum(np.asarray(med, float), 1)
    if med.max()-med.min() > 40:   # colored backdrop (blue/green): do not white-balance on it, that would tint the whole box
        return a
    g = np.clip(med.mean()/med, .8, 1.25)
    return np.clip(a*g, 0, 255).astype(np.uint8)

# ---------- cutout ----------
def _grabcut_refine(s, fg0, iters=4):
    m = np.full(fg0.shape, cv2.GC_BGD, np.uint8)
    k = max(3, int(min(fg0.shape)*.012))
    dil = cv2.dilate(fg0, np.ones((k*3, k*3), np.uint8)); ero = cv2.erode(fg0, np.ones((k*2, k*2), np.uint8))
    m[dil > 0] = cv2.GC_PR_BGD; m[fg0 > 0] = cv2.GC_PR_FGD; m[ero > 0] = cv2.GC_FGD
    bg = np.zeros((1, 65)); fg = np.zeros((1, 65))
    cv2.grabCut(cv2.cvtColor(s, cv2.COLOR_RGB2BGR), m, None, bg, fg, iters, cv2.GC_INIT_WITH_MASK)
    return ((m == cv2.GC_FGD) | (m == cv2.GC_PR_FGD)).astype(np.uint8)

def _clean(fgm):
    mask = np.pad((fgm > 0).astype(np.uint8) * 255, 1)
    outside = mask.copy()
    cv2.floodFill(outside, None, (0, 0), 255)
    return (mask | cv2.bitwise_not(outside))[1:-1, 1:-1]

def mask_flood(s, cut=0, rect=None):
    """Backdrop = smooth (low-gradient) pixels connected to the frame edge; box = what's left, then edge-refined."""
    lab = cv2.cvtColor(cv2.GaussianBlur(s, (0, 0), 2), cv2.COLOR_RGB2LAB).astype(np.float32)
    gx = sum(cv2.Sobel(lab[..., i], cv2.CV_32F, 1, 0) for i in range(3)); gy = sum(cv2.Sobel(lab[..., i], cv2.CV_32F, 0, 1) for i in range(3))
    mag = np.sqrt(gx**2+gy**2)
    cand = (mag < 14).astype(np.uint8)
    n, lb, st, _ = cv2.connectedComponentsWithStats(cand)
    sh, sw = cand.shape; bgm = np.zeros_like(cand)
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a > 400 and (x == 0 or y == 0 or x+w >= sw or y+h >= sh): bgm[lb == i] = 1
    fg0 = 1-bgm
    if rect:
        rm = np.zeros_like(fg0); rm[int(rect[1]*sh):int(rect[3]*sh), int(rect[0]*sw):int(rect[2]*sw)] = 1; fg0 = fg0 & rm
    fg0 = cv2.morphologyEx(fg0, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(fg0)
    if n < 2: return None
    if rect:
        keep = np.zeros_like(fg0); mx = st[1:, 4].max()
        for i in range(1, n):
            if st[i, 4] > .08*mx: keep[lb == i] = 1
        return _grabcut_refine(s, _clean(keep)//255)
    cen = lb[int(sh*.55), int(sw*.5)]
    if cen == 0:
        cen = 1+np.argmax(st[1:, 4])
    fg0 = (lb == cen).astype(np.uint8)
    if cut:   # sever thin/wide attachments (tent walls) that touch the box: erode, keep center piece(s), grow back inside the original
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*cut+1, 2*cut+1))
        core = cv2.erode(fg0, k); n2, l2, s2, _ = cv2.connectedComponentsWithStats(core)
        if n2 < 2: return None
        keep = np.zeros_like(core)
        c0 = l2[int(sh*.55), int(sw*.5)]
        big = [i for i in range(1, n2) if s2[i, 4] > .25*s2[1:, 4].max()]
        for i in (big if c0 == 0 else [c0]+[j for j in big if j != c0]): keep[l2 == i] = 1
        fg0 = cv2.dilate(keep, k) & fg0
    fg0 = _clean(fg0)//255
    return _grabcut_refine(s, fg0)

def mask_canny(s):
    sh, sw = s.shape[:2]
    g = cv2.GaussianBlur(cv2.cvtColor(s, cv2.COLOR_RGB2GRAY), (5, 5), 0)
    e = cv2.dilate(cv2.Canny(g, 12, 36), np.ones((5, 5), np.uint8))
    e[:, :int(sw*.06)] = 0; e[:, int(sw*.94):] = 0; e[:int(sh*.04)] = 0
    cs, _ = cv2.findContours(e, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE); best = None; ba = 0
    for c in cs:
        x, y, cw, ch = cv2.boundingRect(c)
        if cw*ch > ba and x > sw*.04 and x+cw < sw*.96: ba = cw*ch; best = (x, y, cw, ch)
    if best is None: return None
    x, y, cw, ch = best
    fg0 = np.zeros((sh, sw), np.uint8); fg0[y:y+ch, x:x+cw] = 1
    return _grabcut_refine(s, fg0)

def mask_bgdist(s):
    """Gray/colored backdrop: fit a smooth backdrop surface from the frame border, box = pixels that differ from it."""
    sh, sw = s.shape[:2]
    lab = cv2.cvtColor(cv2.GaussianBlur(s, (0, 0), 2), cv2.COLOR_RGB2LAB).astype(np.float32)
    yy, xx = np.mgrid[0:sh, 0:sw]; X = xx/sw; Y = yy/sh
    ring = np.zeros((sh, sw), bool); b = int(.06*min(sh, sw))
    ring[:b] = 1; ring[:, :b] = 1; ring[:, -b:] = 1; ring[-int(b*.6):] = 1
    A = np.stack([np.ones_like(X), X, Y, X*X, Y*Y, X*Y], -1)
    use = ring.copy(); dist = np.zeros((sh, sw), np.float32)
    for it in range(3):
        d2 = np.zeros((sh, sw), np.float32)
        for c in range(3):
            co, *_ = np.linalg.lstsq(A[use], lab[..., c][use], rcond=None)
            d2 += (lab[..., c]-A@co)**2
        dist = np.sqrt(d2); r = dist[ring]; thr = max(7.0, float(np.median(r)+4*r.std()))
        use = ring & (dist < thr)
    fg0 = (dist > thr).astype(np.uint8)
    fg0 = cv2.morphologyEx(fg0, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(fg0)
    if n < 2: return None
    keep = np.zeros_like(fg0); mx = st[1:, 4].max()
    for i in range(1, n):
        if st[i, 4] > .12*mx: keep[lb == i] = 1
    return _grabcut_refine(s, _clean(keep)//255)

def mask_edgefill(s):
    """Pale box on a gray backdrop: close the box outline from its edges, fill the inside, keep the big pieces."""
    sh, sw = s.shape[:2]
    g = cv2.GaussianBlur(cv2.cvtColor(s, cv2.COLOR_RGB2GRAY), (0, 0), 1.6)
    e = cv2.Canny(g, 6, 18)
    e[:, :int(sw*.03)] = 0; e[:, int(sw*.97):] = 0; e[:int(sh*.02)] = 0
    k = max(5, int(sw*.012)); e = cv2.morphologyEx(e, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k*2+1, k*2+1)))
    ff = e.copy(); mk = np.zeros((sh+2, sw+2), np.uint8); cv2.floodFill(ff, mk, (0, 0), 255)
    fill = (e | cv2.bitwise_not(ff)) > 0
    fill = cv2.morphologyEx(fill.astype(np.uint8), cv2.MORPH_OPEN, np.ones((k*2+1, k*2+1), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(fill)
    if n < 2: return None
    keep = np.zeros_like(fill); mx = st[1:, 4].max()
    for i in range(1, n):
        if st[i, 4] > .15*mx: keep[lb == i] = 1
    return _grabcut_refine(s, _clean(keep)//255)

def qc_mask(m):
    if m is None or m.sum() == 0: return False, 'empty'
    sh, sw = m.shape; ys, xs = np.where(m > 0)
    frac = m.sum()/(sh*sw)
    cs, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    c = max(cs, key=cv2.contourArea); sol = cv2.contourArea(c)/max(cv2.contourArea(cv2.convexHull(c)), 1)
    bw = (xs.max()-xs.min())/sw; bh = (ys.max()-ys.min())/sh
    why = []
    if not .03 < frac < .72: why.append(f'area {frac:.2f}')
    if xs.min() < sw*.01 or xs.max() > sw*.99 or ys.min() < sh*.01 or ys.max() > sh*.99: why.append('touches frame edge')
    if sol < .60: why.append(f'ragged {sol:.2f}')
    if bw > .9 or bh > .93: why.append('too big')
    return (not why), ', '.join(why) or 'ok'

def refine_hi(a, m, work=1800):
    """Snap the outline to the real edge at higher resolution (the analysis runs at 1000 px, which leaves stair-steps)."""
    h, w = a.shape[:2]; k = work/max(h, w)
    img = cv2.resize(a, (int(w*k), int(h*k)), interpolation=cv2.INTER_AREA)
    mm = (cv2.resize(m, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR) > 127).astype(np.uint8)
    r = max(3, int(work*.004)); gm = np.full(mm.shape, cv2.GC_BGD, np.uint8)
    gm[cv2.dilate(mm, np.ones((r*2+1, r*2+1), np.uint8)) > 0] = cv2.GC_PR_BGD; gm[mm > 0] = cv2.GC_PR_FGD
    gm[cv2.erode(mm, np.ones((r*2+1, r*2+1), np.uint8)) > 0] = cv2.GC_FGD
    bg = np.zeros((1, 65)); fg = np.zeros((1, 65))
    try: cv2.grabCut(cv2.cvtColor(img, cv2.COLOR_RGB2BGR), gm, None, bg, fg, 3, cv2.GC_INIT_WITH_MASK)
    except Exception: return m
    out = ((gm == cv2.GC_FGD) | (gm == cv2.GC_PR_FGD)).astype(np.uint8)*255
    out = cv2.medianBlur(out, 5)
    if out.sum() < .6*mm.sum()*255 or out.sum() > 1.4*mm.sum()*255: return m      # refinement drifted: keep the safe mask
    return cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR)

def mask_box(a, rect=None, method_force=None, cut=None):
    h, w, _ = a.shape; sc = 1000/max(h, w); s = cv2.resize(a, (int(w*sc), int(h*sc)), interpolation=cv2.INTER_AREA)
    sh, sw = s.shape[:2]; tried = []
    if method_force in ('flood', 'flood-cut', 'canny', 'bgdist', 'edgefill'):
        fn = {'flood': lambda z: mask_flood(z, 0), 'flood-cut': lambda z: mask_flood(z, int(z.shape[1]*(cut or .04))), 'canny': mask_canny, 'bgdist': mask_bgdist, 'edgefill': mask_edgefill}[method_force]
        m = fn(s); ok, why = qc_mask(m) if m is not None else (False, 'empty'); method = 'forced-'+method_force
        if m is None: m = np.zeros((sh, sw), np.uint8)
    elif rect:
        rl = rect if isinstance(rect[0], (list, tuple)) else [rect]; m = None
        for rr in rl:
            mi = mask_flood(s, 0, rr)
            if mi is not None: m = mi if m is None else (m | mi)
        method = 'rect-flood'
        ok, why = qc_mask(m) if m is not None else (False, 'empty')
        if m is None: m = np.zeros((sh, sw), np.uint8)
    else:
        for name, fn in (('flood', mask_flood), ('flood-cut', lambda z: mask_flood(z, int(z.shape[1]*.04))), ('bgdist', mask_bgdist), ('edgefill', mask_edgefill), ('canny', mask_canny)):
            m = fn(s); ok, why = qc_mask(m); tried.append(f'{name}:{why}')
            if ok and name == 'canny' and m.sum()/max(1, (np.ptp(np.where(m > 0)[0])+1)*(np.ptp(np.where(m > 0)[1])+1)) > .93: ok, why = False, 'boxy canny'
            if ok:
                method = name
                if name in ('flood', 'flood-cut', 'bgdist') and np.median(a[:int(h*.12), int(w*.25):int(w*.75)]) < 215:   # gray backdrop: add what the outline method sees too (e.g. second piece of a two-piece box)
                    m2 = mask_edgefill(s)
                    if m2 is not None and qc_mask(m2)[0]:
                        mu = (m > 0) | (m2 > 0); mu = _clean(mu.astype(np.uint8)*255)
                        if qc_mask(mu > 0)[0]: m = (mu > 0).astype(np.uint8); method = name+'+edge'
                break
        else:
            method = 'FAILED'  # keep last mask; flagged for a hand-set rect in overrides.json
            if m is None: m = np.zeros((sh, sw), np.uint8)
    m = _clean(m)
    mfull = cv2.resize(m, (w, h), interpolation=cv2.INTER_LINEAR)
    if method != 'FAILED': mfull = refine_hi(a, mfull)
    return mfull, method, (ok, why, tried)

# ---------- repair / clean / look ----------
def apply_repairs(a, ov):
    h, w, _ = a.shape
    for (l, t, r, b) in ov.get('repair', []):
        m = np.zeros((h, w), np.uint8); m[int(t*h):int(b*h), int(l*w):int(r*w)] = 255
        a = cv2.inpaint(a, m, 5, cv2.INPAINT_TELEA)
    for (sl, st, sr, sb, dl, dt) in ov.get('clone', []):
        x0, y0, x1, y1 = int(sl*w), int(st*h), int(sr*w), int(sb*h); pw, ph = x1-x0, y1-y0
        patch = a[y0:y1, x0:x1].copy(); cx, cy = int(dl*w)+pw//2, int(dt*h)+ph//2
        a = cv2.seamlessClone(patch, a, 255*np.ones(patch.shape[:2], np.uint8), (cx, cy), cv2.NORMAL_CLONE)
    return a

def clean_dust(a, fg, thr=40, maxarea=14):
    box = cv2.erode((fg > 127).astype(np.uint8), np.ones((7, 7), np.uint8))
    med = cv2.medianBlur(a, 7); d = np.abs(a.astype(np.int16)-med.astype(np.int16)).max(2)
    sp = ((d > thr) & (box > 0)).astype(np.uint8); n, lab, st, _ = cv2.connectedComponentsWithStats(sp)
    good = (st[:, 4] <= maxarea) & (np.maximum(st[:, 2], st[:, 3]) <= 5); good[0] = False       # one pass over the labels (was one full-image scan per speck: 80 s on textured paper)
    keep = good[lab].astype(np.uint8)
    if int(keep.sum()) > 5000: return a, -int(keep.sum())      # that many 'specks' is paper texture/weave, not dust: leave it alone (negative count = skipped)
    if not keep.any(): return a, 0
    keep = cv2.dilate(keep, np.ones((3, 3), np.uint8)); out = cv2.inpaint(a, keep*255, 3, cv2.INPAINT_TELEA)
    return out, int(keep.sum())


def straighten_outline(fg, eps=.002, max_cut=.012):
    """A box silhouette is a convex polygon: fit one to the hull and trim anything that sticks out past its straight edges
    (curled or unglued paper lips, loose threads). Only removes pixels; skipped when it would cut more than max_cut of the area (round shapes)."""
    m = (fg > 127).astype(np.uint8)
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cs: return fg, 0.0
    c = max(cs, key=cv2.contourArea); hull = cv2.convexHull(c)
    poly = cv2.approxPolyDP(hull, eps*cv2.arcLength(hull, True), True)
    if len(poly) < 4 or len(poly) > 8: return fg, 0.0
    pm = np.zeros_like(m); cv2.fillPoly(pm, [poly], 1)
    out = (m & pm)
    cut = float(m.sum()-out.sum())/max(1, float(m.sum()))
    if cut > max_cut: return fg, -cut
    res = fg.copy(); res[out == 0] = 0
    return res, cut

def clean_hairs(a, fg, k=None, min_len=4, max_len=120, max_w=None, thr_min=24):
    """Lint, hairs and dust on a flat paper or cloth surface: thin light (or dark, on light boxes) marks that sit alone on a plain patch.
    Printed text and artwork are protected by requiring a flat surround and no other marks nearby."""
    m = (fg > 127).astype(np.uint8); box = cv2.erode(m, np.ones((9, 9), np.uint8))
    if box.sum() < 1000: return a, 0
    g = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    ys0, xs0 = np.where(m > 0); size = max(ys0.max()-ys0.min(), xs0.max()-xs0.min())
    k = k or (max(9, int(size*.011)) | 1); max_w = max_w or max(6, int(size*.011))
    med_l = float(np.median(g[m > 0])); ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    light = med_l < 150
    resp = cv2.morphologyEx(g, cv2.MORPH_TOPHAT if light else cv2.MORPH_BLACKHAT, ker).astype(np.float32)
    inside = resp[box > 0]
    noise = float(np.median(np.abs(inside-np.median(inside))))*1.4826
    thr = max(thr_min, 3.0*noise, float(np.percentile(inside, 99.0)))
    cand = ((resp > thr) & (box > 0)).astype(np.uint8)
    n, lab, st, cen = cv2.connectedComponentsWithStats(cand, connectivity=8)
    if n <= 1: return a, 0
    gf = g.astype(np.float32); mu = cv2.blur(gf, (31, 31)); sd = np.sqrt(np.maximum(cv2.blur(gf*gf, (31, 31))-mu*mu, 0))
    sd_ref = float(np.median(sd[box > 0])); keep = np.zeros(n, bool)
    bigs = np.where(st[:, 4] >= 20)[0]; bigs = bigs[bigs > 0]; pts = cen[bigs]      # weave candidates are 1-6 px; lint and hairs are larger
    for i in range(1, n):
        x, y, w, h, ar = st[i]; ln = max(w, h)
        if ar < 20 or ln < min_len or ln > max_len or ar > 900: continue
        ys, xs = np.where(lab[y:y+h, x:x+w] == i)
        rect = cv2.minAreaRect(np.stack([xs, ys], 1).astype(np.float32)); sw = min(rect[1])
        if sw > max_w: continue
        cx, cy = cen[i]
        if sd[int(cy), int(cx)] > sd_ref*1.8+3: continue
        dist = np.hypot(pts[:, 0]-cx, pts[:, 1]-cy); near = ((dist < 45) & (dist > 0.5)).sum()
        if near > 6: continue
        keep[i] = True
    if keep.sum() == 0: return a, 0
    km = keep[lab].astype(np.uint8)
    km = cv2.dilate(km, np.ones((5, 5), np.uint8))
    out = cv2.inpaint(a, km*255, 4, cv2.INPAINT_TELEA)
    return out, int(keep.sum())

def flatten(a, fg, strength=.65, tone=None):
    m = (fg > 127).astype(np.float32); lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); L = lab[..., 0]
    ys, xs = np.where(m > 0); size = max(xs.max()-xs.min(), ys.max()-ys.min()); sg = max(15, size*.22)
    f = 8; hh, ww = L.shape; sm = (max(1, ww//f), max(1, hh//f))
    Ls = cv2.resize(L, sm, interpolation=cv2.INTER_AREA); ms = cv2.resize(m, sm, interpolation=cv2.INTER_AREA)
    num = cv2.GaussianBlur(Ls*ms, (0, 0), sg/f); den = cv2.GaussianBlur(ms, (0, 0), sg/f)+1e-4
    illum = cv2.resize(num/den, (ww, hh), interpolation=cv2.INTER_LINEAR); mean = (L*m).sum()/m.sum()
    L2 = np.clip(L*np.clip(mean/np.maximum(illum, 1), .8, 1.25)**strength, 0, 255)
    mean2 = (L2*m).sum()/m.sum(); med = float(np.median(L2[m > 0]))
    chroma = float(np.sqrt((lab[..., 1]-128)**2+(lab[..., 2]-128)**2)[m > 0].mean())
    dark_neutral = chroma <= 25 and med < 95; flatten.key = 50 if dark_neutral else 150
    if chroma > 25: tgt_med = med+(118-med)*.70 if med < 118 else med           # colorful box (red, green, orange): lift an under-exposed one, leave the rest
    elif dark_neutral: tgt_med = med*.92                                        # black / charcoal box: keep it deep, do not lift
    elif tone == 'white': tgt_med = max(med, med+(222-med)*.8)                  # override: this box is white, shot dim
    elif tone == 'silver': tgt_med = med                                        # override: metallic/gray box, keep its captured tone
    elif med > 125: tgt_med = med+(214-med)*float(np.clip(.25+(med-150)/40.0*.4, .25, .65))       # white box: clean light. Silver / light gray (median < 190) keep their metal tone
    else: tgt_med = med
    g = 1.0 if med >= 254.99 else np.log(max(tgt_med, 1)/255)/np.log(max(med, 1)/255); L2 = 255*(L2/255)**np.clip(g, .70, 1.45)
    if dark_neutral:                                                            # true black point
        lo = min(np.percentile(L2[m > 0], .5), 8); L2 = np.clip((L2-lo*.9)*(255/max(255-lo*.9, 1)), 0, 255)
    hi = np.percentile(L2[m > 0], 99.5)
    if hi < 235 and tone != 'silver': L2 = np.clip(L2*(245/max(hi, 1)), 0, 255)*.5+L2*.5
    lab[..., 0] = np.clip(L2, 0, 255)
    return cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2RGB)

def pop(a):
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB); L = lab[..., 0]
    dk = getattr(flatten, 'key', 120) < 95; cw = .10 if dk else .15
    lab[..., 0] = cv2.addWeighted(L, 1-cw, cv2.createCLAHE(clipLimit=1.8, tileGridSize=(6, 6)).apply(L), cw, 0)
    out = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB); hsv = cv2.cvtColor(out, cv2.COLOR_RGB2HSV).astype(np.float32)
    sat = hsv[..., 1]/255; hsv[..., 1] = np.clip(hsv[..., 1]*(1+.38*(1-sat)**.7*np.clip((sat-.04)/.08, 0, 1)), 0, 255); hsv[..., 2] = np.clip(hsv[..., 2]*(1.0 if dk else 1.03), 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)

def polish(a, fg):
    """Adobe-style finish: pale lift, clarity (local contrast), gentle S-curve, output sharpen. All masked to the box."""
    m = (fg > 127); 
    if m.sum() < 100: return a
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); L = lab[..., 0]
    chroma = float(np.sqrt((lab[..., 1]-128)**2+(lab[..., 2]-128)**2)[m].mean()); med = float(np.median(L[m]))
    key = getattr(flatten, 'key', 120)
    big = max(a.shape[:2]); r = max(8, big/60.0)             # clarity: large-radius unsharp on lightness
    mf = m.astype(np.float32); sc = 4.0/max(4.0, r/4.0); sz = (max(1, int(L.shape[1]*sc)), max(1, int(L.shape[0]*sc)))
    Ls = cv2.resize(L*mf, sz, interpolation=cv2.INTER_AREA); ms_ = cv2.resize(mf, sz, interpolation=cv2.INTER_AREA)       # blur over box pixels only, so backdrop never leaks into the box edge
    blur = cv2.resize(cv2.GaussianBlur(Ls, (0, 0), r*sc)/np.maximum(cv2.GaussianBlur(ms_, (0, 0), r*sc), 1e-3), (L.shape[1], L.shape[0]), interpolation=cv2.INTER_LINEAR)
    blur = np.where(m, blur, L); amt = .15 if key >= 95 else .12
    L = L+amt*(L-blur)
    x = np.clip(L/255, 0, 1); L = 255*np.clip(x+.9*x*(1-x)*(x-.5)*.5, 0, 1)   # mild S-curve
    lab[..., 0] = np.clip(L, 0, 255); out = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2RGB)
    of = out.astype(np.float32); bl = cv2.GaussianBlur(of*mf[..., None], (0, 0), 1.2)/np.maximum(cv2.GaussianBlur(mf, (0, 0), 1.2), 1e-3)[..., None]
    out = np.where(m[..., None], np.clip(of+.55*(of-bl), 0, 255), of).astype(np.uint8)
    return out

def edge_decolor(a, fg):
    """Pale boxes on a colored backdrop pick up a cyan/blue bounce strip on edges facing it. In a thin outer band, pull bright, lightly tinted blue-cyan pixels toward neutral."""
    h, w = fg.shape; m = (fg > 127).astype(np.uint8)
    _lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); _mm = m > 0
    if np.median(_lab[..., 0][_mm]) < 195 or np.sqrt((_lab[..., 1]-128)**2+(_lab[..., 2]-128)**2)[_mm].mean() > 22: return a   # only white/near-white boxes
    k = max(9, int(max(h, w)*.022))
    band = (m - cv2.erode(m, np.ones((k, k), np.uint8))).astype(np.float32)
    band = np.clip(cv2.GaussianBlur(band, (0, 0), k/2.2)*1.8, 0, 1)*(m > 0)
    hsv = cv2.cvtColor(a, cv2.COLOR_RGB2HSV).astype(np.float32); H, S, V = hsv[..., 0]*2, hsv[..., 1]/255, hsv[..., 2]/255
    sel = ((H > 165) & (H < 255) & (S < .5) & (V > .55)).astype(np.float32); sel = cv2.GaussianBlur(sel, (0, 0), 2)
    wgt = (band*sel*.85)[..., None]; g = a.astype(np.float32).mean(2, keepdims=True)*np.ones((1, 1, 3), np.float32)
    return np.clip(a.astype(np.float32)*(1-wgt)+g*wgt, 0, 255).astype(np.uint8)

def snap_edge(a, fg, r=None):
    """Re-decide the mask inside a thin band around its outline using local colour models of the backdrop (outside) and the box (inside).
    Returns (mask, moved): moved = share of the band that changed; -1 = result rejected (area off by >15%), original mask returned."""
    m = (fg > 127).astype(np.uint8); h, w = m.shape
    if r is None: r = max(6, int(max(h, w)*.005))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*r+1, 2*r+1))
    sure_fg = cv2.erode(m, ker); sure_bg = 1-cv2.dilate(m, ker); band = (sure_fg == 0) & (sure_bg == 0)
    if not band.any() or sure_fg.sum() < 100 or sure_bg.sum() < 100: return fg, 0.0
    y0, y1 = np.where(band.any(1))[0][[0, -1]]; x0, x1 = np.where(band.any(0))[0][[0, -1]]
    p = 6*r; y0, y1, x0, x1 = max(0, y0-p), min(h, y1+p+1), max(0, x0-p), min(w, x1+p+1)
    lab = cv2.cvtColor(cv2.GaussianBlur(a[y0:y1, x0:x1], (0, 0), 1.0), cv2.COLOR_RGB2LAB).astype(np.float32); lab[..., 0] *= .5
    def local(sel):
        weights = sel[y0:y1, x0:x1].astype(np.float32)
        height, width = weights.shape
        size = (max(1, width // 4), max(1, height // 4))
        def average(value):
            small = cv2.resize(value, size, interpolation=cv2.INTER_AREA)
            blurred = cv2.GaussianBlur(small, (0, 0), r / 2.0)
            return cv2.resize(blurred, (width, height), interpolation=cv2.INTER_LINEAR)
        density = average(weights)
        return average(lab * weights[..., None]) / np.maximum(density, 1e-4)[..., None], density
    cf, df = local(sure_fg); cb, db = local(sure_bg)
    d_f = np.sqrt(((lab-cf)**2).sum(2)); d_b = np.sqrt(((lab-cb)**2).sum(2))
    al = d_b/np.maximum(d_b+d_f, 1e-3)
    ok = (df > 1e-3) & (db > 1e-3) & (np.sqrt(((cf-cb)**2).sum(2)) > 12)        # only where box and backdrop really differ
    out = m.copy(); sub = out[y0:y1, x0:x1]; bsub = band[y0:y1, x0:x1] & ok
    sub[bsub] = (al[bsub] > .5).astype(np.uint8)
    moved = float((out != m).sum())/max(1, int(band.sum()))
    if not .85 < out.sum()/max(1, m.sum()) < 1.15: return fg, -1.0
    return (out*255).astype(np.uint8), moved

def fit_edge(a, fg, reach=.010, step=3):
    """v17h. Put the outline on the real box edge seen in the photo, as one smooth line (replaces regrow + snap_edge, which decided pixel by pixel and so ate glossy
    edges that mirror the backdrop, and added contact-shadow chunks). Walk the outline; at each point look a short way in and out along the normal for a SHARP colour
    step; then pick, by dynamic programming, the outermost sharp step that runs coherently along the outline (the line may drift at most 1 px per 3 px travelled, so it
    cannot go ragged, follow single pixels, or jump to artwork). Soft steps (shadows, out-of-focus) do not count. Where the photo shows no sharp step (pale box on a pale
    backdrop) the incoming outline is carried through smoothly. Returns (mask, mean shift in px, share of the outline that had edge evidence); (fg, -1, 0) if rejected."""
    m = (fg > 127).astype(np.uint8); h, w = m.shape
    ys, xs = np.where(m > 0)
    if len(xs) < 500: return fg, 0.0, 0.0
    size = max(xs.max()-xs.min(), ys.max()-ys.min())+1; r = max(8, int(size*reach)); g = 5
    lab = cv2.cvtColor(cv2.GaussianBlur(a, (0, 0), 1.0), cv2.COLOR_RGB2LAB).astype(np.float32); lab[..., 0] *= .7
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE); big = max(cv2.contourArea(c) for c in cs)
    out = np.zeros_like(m); tot = 0.0; ntot = 0; evid = 0.0
    offs = np.arange(-r-g, r+g+1, dtype=np.float32); K = 2*r+1; kk = np.arange(K, dtype=np.float32); lam = .35
    for c in cs:
        if cv2.contourArea(c) < .03*big or len(c) < 40*step:
            cv2.drawContours(out, [c], -1, 1, cv2.FILLED); continue
        p = c.reshape(-1, 2).astype(np.float32)
        ps = cv2.GaussianBlur(np.tile(p, (3, 1)).reshape(-1, 1, 2), (1, 0), 2.0, borderType=cv2.BORDER_REPLICATE).reshape(-1, 2)[len(p):2*len(p)][::step].copy()
        N = len(ps); t = np.roll(ps, -4, 0)-np.roll(ps, 4, 0); t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-6)
        nrm = np.stack([t[:, 1], -t[:, 0]], 1)
        qi = np.round(ps+nrm*4).astype(int); qi[:, 0] = np.clip(qi[:, 0], 0, w-1); qi[:, 1] = np.clip(qi[:, 1], 0, h-1)
        if m[qi[:, 1], qi[:, 0]].mean() > .5: nrm = -nrm                              # normal must point out of the box
        mx = ps[:, 0:1]+nrm[:, 0:1]*offs[None]; my = ps[:, 1:2]+nrm[:, 1:2]*offs[None]
        P = cv2.remap(lab, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)      # colour profiles across the outline
        def dif(d): return np.linalg.norm(P[:, g+d:g+d+K]-P[:, g-d:g-d+K], axis=2)
        def along(e): return cv2.blur(np.concatenate([e[-4:], e, e[:4]]), (1, 7))[4:-4]      # average along the outline: real edges add up, noise does not
        e1 = along(dif(1)); ew = along(dif(g))
        e1s = cv2.GaussianBlur(e1, (7, 1), 1.5)
        ridge = (e1 >= np.roll(e1, 1, 1)) & (e1 >= np.roll(e1, -1, 1))
        q = ridge & (e1 >= 4.0) & (e1 >= .27*ew)                                      # sharp step (a shadow edge is wide: small e1 against ew)
        qs = (e1s >= cv2.dilate(e1s, np.ones((1, 9), np.uint8))) & (e1s >= 7.0) & (ew >= 28.0)      # out-of-focus but strong edge: middle of the blur; weaker claim than a sharp one
        # never cut off something that is not backdrop: an inward candidate is dropped when the strip it would discard (between it and the incoming outline) holds flat
        # pixels that differ from the backdrop colour sampled just outside. This keeps thin glossy side panels and bright lips whose outer edge is too faint to detect.
        bgc = P[:, -3:].mean(1)
        nb = (along(np.linalg.norm(P[:, g:g+K]-bgc[:, None], axis=2)) > 5.0).astype(np.float32); nb[:, r+1:] = 0
        cum = np.cumsum(nb[:, ::-1], 1)[:, ::-1]
        def beyond(j): return np.concatenate([cum[:, j:], np.zeros((N, j), np.float32)], 1)      # non-backdrop px from k+j out to the incoming outline
        keep = ~((beyond(2) >= 3) & (beyond(2) >= .5*np.maximum(r-kk[None]-1, 1))); keeps = beyond(8) < 3      # a blurred edge owns its own +-8 px ramp
        U = np.maximum(q*keep*(1.0+.6*kk[None]/K)*np.clip(e1/8.0, .5, 1.0), qs*keeps*.4)                 # outer sharp edges preferred
        U = cv2.GaussianBlur(U.astype(np.float32), (5, 1), 1.0)
        def dp(start=None):
            S = np.full((N, K), -1e9, np.float32); B = np.zeros((N, K), np.int8)
            S[0] = U[0] if start is None else np.where(kk == start, U[0], -1e9)
            for i in range(1, N):
                prev = S[i-1]; cand = np.stack([np.roll(prev, 1)-lam, prev, np.roll(prev, -1)-lam]); cand[0, 0] = -1e9; cand[2, -1] = -1e9
                j = cand.argmax(0); S[i] = cand[j, np.arange(K)]+U[i]; B[i] = j-1
            return S, B
        S, B = dp(); k0 = int(S[-1].argmax()); S, B = dp(k0)                          # second pass closes the loop
        end = S[-1].copy(); end[np.abs(kk-k0) > 1] = -1e9; d = np.zeros(N, np.int32); d[-1] = int(end.argmax())
        for i in range(N-1, 0, -1): d[i-1] = d[i]+B[i, d[i]]
        df = cv2.GaussianBlur(np.tile((d-r).astype(np.float32), 3).reshape(-1, 1), (1, 0), 2.0).ravel()[N:2*N]
        cv2.fillPoly(out, [np.round((ps+nrm*df[:, None])*16).astype(np.int32)], 1, lineType=cv2.LINE_8, shift=4)
        tot += float(np.abs(df).sum()); ntot += N; evid += float((U[np.arange(N), d] > .2).sum())
    if not .90 < out.sum()/max(1, m.sum()) < 1.10: return fg, -1.0, 0.0
    return (out*255).astype(np.uint8), tot/max(1, ntot), evid/max(1, ntot)

def edge_extend(a, fg, px=None):
    """Colour decontamination: repaint the outer few pixels of the box with colour pulled from just inside it, so no backdrop colour sits in the feathered edge."""
    m = (fg > 127).astype(np.uint8)
    if px is None: px = max(4, int(max(m.shape)*.002))
    d = cv2.distanceTransform(m, cv2.DIST_L2, 3)
    core = (d > px).astype(np.float32); f = a.astype(np.float32)
    den = cv2.GaussianBlur(core, (0, 0), px); fill = cv2.GaussianBlur(f*core[..., None], (0, 0), px)/np.maximum(den, 1e-4)[..., None]
    wgt = (np.clip(1-(d-1)/px, 0, 1)*(den > 1e-3))[..., None]         # 1 at/outside the outline -> 0 at px inside
    return np.clip(f*(1-wgt)+fill*wgt, 0, 255).astype(np.uint8)

def sharp_corners(hull, short=.035, reach=3.0):
    """The AI mask rounds off the tips of box corners. Simplify the hull to a polygon; where two long edges are joined by a short chamfer edge, replace the chamfer by the point
    where the two long edges meet (only if that point is close: within reach x the chamfer length). Returns the polygon or None."""
    per = cv2.arcLength(hull, True)
    if per < 200: return None
    pts = cv2.approxPolyDP(hull, max(2.0, per*.0015), True).reshape(-1, 2).astype(np.float64)
    for _ in range(40):
        n = len(pts)
        if n < 4: break
        ln = np.hypot(*(np.roll(pts, -1, 0)-pts).T); i = int(np.argmin(ln))
        if ln[i] > short*per: break
        a, b = pts[(i-1) % n], pts[i]; c, d = pts[(i+1) % n], pts[(i+2) % n]
        d1, d2 = b-a, c-d; den = d1[0]*d2[1]-d1[1]*d2[0]
        if abs(den) < 1e-6: break
        t = ((d[0]-a[0])*d2[1]-(d[1]-a[1])*d2[0])/den; P = a+t*d1
        if np.hypot(*(P-(b+c)/2)) > reach*max(ln[i], 8.0): break
        j = (i+1) % n; pts = np.array([P if k == i else pts[k] for k in range(n) if k != j])
    return pts.round().astype(np.int32) if len(pts) >= 3 else None

def convex_fix(fg, min_solidity=.975, restore_tips=False, max_add=None):
    """Glossy edges that reflect the bright backdrop get cut out of the AI mask as dashes and notches. A box piece whose outline is already almost convex (solidity >= .975)
    is replaced by its convex hull, which restores straight edges and corners. Concave pieces (open lids, handles, sets) are left alone. Returns (mask, area_added_fraction)."""
    m = (fg > 127).astype(np.uint8); n, lb, st, _ = cv2.connectedComponentsWithStats(m, 8); out = m.copy(); added = 0
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] < 5000: continue
        c = (lb == i).astype(np.uint8); cs, _ = cv2.findContours(c, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cs: continue
        cc = max(cs, key=cv2.contourArea); hull = cv2.convexHull(cc); ha = cv2.contourArea(hull); ca = cv2.contourArea(cc)
        if ha > 0 and ca/ha >= min_solidity and (max_add is None or (ha-ca)/ca <= max_add):
            h = np.zeros_like(m); cv2.fillPoly(h, [hull], 1)
            sp = sharp_corners(hull, short=.07) if restore_tips else None
            if sp is not None: cv2.fillPoly(h, [sp], 1)          # rounded-off box corners get their sharp tip back (never removes area)
            added += int((h > out).sum()); out = np.maximum(out, h)
    return (out*255).astype(np.uint8), added/max(1, int(m.sum()))

def fill_notches(fg, max_depth=.02, max_ratio=.10):
    """v17h. Open boxes and sets are not convex, so convex_fix leaves them alone, and a pale or mirror-like lip that the AI mask missed stays missing (a shallow bite out of
    a straight edge). Fill every SHALLOW dent in the outline with its straight chord: depth under max_depth of the box size and under max_ratio of the dent's own length.
    Real concave corners (open lid against the base) are deep and stay. fit_edge afterwards pulls the line back wherever the photo shows a real edge. Returns (mask, area added)."""
    m = (fg > 127).astype(np.uint8); out = m.copy()
    ys, xs = np.where(m > 0)
    if len(xs) < 500: return fg, 0.0
    size = max(xs.max()-xs.min(), ys.max()-ys.min())+1
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    for c in cs:
        if cv2.contourArea(c) < 5000: continue
        try:
            dd = cv2.convexityDefects(c, cv2.convexHull(c, returnPoints=False))
        except cv2.error: continue
        if dd is None: continue
        for s0, e0, _f, dep in dd.reshape(-1, 4):
            dep = dep/256.0; span = float(np.hypot(*(c[e0, 0]-c[s0, 0]).astype(float)))
            if dep < 2 or dep > max_depth*size or dep > max_ratio*span: continue
            seg = c[s0:e0+1] if e0 > s0 else np.concatenate([c[s0:], c[:e0+1]])
            cv2.fillPoly(out, [seg], 1)
    return (out*255).astype(np.uint8), float(int(out.sum())-int(m.sum()))/max(1, int(m.sum()))

def reopen_gaps(img, pre, new, med=None, thr=7.0, edge_max=1.8, wall_min=21.0, min_area=.0015, dbg=None):
    """v17i. convex_fix / fill_notches close dents in the outline without looking at the photo, so the slit of backdrop between two boxes standing side by side was filled
    in and shipped as a blue wedge. Look at what those steps ADDED (new minus pre): added pixels that have the colour of the backdrop right next to them, and are reached
    from the backdrop without crossing anything else, are backdrop, and are taken out again (the backdrop colour is followed step by step into the slit, so a slit that
    runs from the dark backdrop down to the lit turntable is followed all the way). Small and thin dents stay filled (a glossy edge that mirrors the backdrop is thin and is not
    exactly backdrop coloured), and so does any dent whose fill line runs along a visible edge in the photo (a mirror-like lip the AI mask missed: the fill was right).
    Returns (mask, share of the box area reopened)."""
    if med is None or np.max(med)-np.min(med) <= 40: return new, 0.0      # only on a coloured backdrop: on grey/white a pale box side cannot be told from backdrop
    H, W = new.shape; sc = min(1.0, 1600.0/max(H, W)); sz = (max(1, int(W*sc)), max(1, int(H*sc)))
    p = cv2.resize(pre, sz, interpolation=cv2.INTER_NEAREST) > 127; n = cv2.resize(new, sz, interpolation=cv2.INTER_NEAREST) > 127
    added = n & ~p
    if added.sum() < 60: return new, 0.0
    ys, xs = np.where(n); size = max(xs.max()-xs.min(), ys.max()-ys.min())+1; sg = max(6.0, size*.012); pad = int(4*sg)
    ya, xa = np.where(added); y0, y1, x0, x1 = max(0, ya.min()-pad), min(sz[1], ya.max()+pad+1), max(0, xa.min()-pad), min(sz[0], xa.max()+pad+1)
    lab = cv2.cvtColor(cv2.GaussianBlur(cv2.resize(img, sz, interpolation=cv2.INTER_AREA), (0, 0), 1.0), cv2.COLOR_RGB2LAB).astype(np.float32); lab[..., 0] *= .5
    lab = lab[y0:y1, x0:x1]; o0 = (~n[y0:y1, x0:x1]).astype(np.float32)
    grad = sum(np.hypot(cv2.Sobel(lab[..., c], cv2.CV_32F, 1, 0), cv2.Sobel(lab[..., c], cv2.CV_32F, 0, 1)) for c in range(3))/8.0
    grad = cv2.dilate(grad, np.ones((5, 5), np.uint8))
    wall = cv2.dilate(p[y0:y1, x0:x1].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    mouth = (cv2.dilate(o0.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & (cv2.distanceTransform(1-p[y0:y1, x0:x1].astype(np.uint8), cv2.DIST_L2, 3) > 6)
    # anchor: the backdrop colour carried in from the real outside over a long range. Reopened pixels must share its hue (a*, b*), whatever their lightness; this stops
    # the step-by-step following from creeping across a soft edge into a pale box face.
    d0 = cv2.GaussianBlur(o0, (0, 0), 5*sg); far = [cv2.GaussianBlur(lab[..., c]*o0, (0, 0), 5*sg)/np.maximum(d0, 1e-4) for c in (1, 2)]
    inpal = (d0 > .01) & (np.hypot(lab[..., 1]-far[0], lab[..., 2]-far[1]) < 12.0)
    add = added[y0:y1, x0:x1] & inpal; outside = ~n[y0:y1, x0:x1]; removed = np.zeros_like(add); k3 = np.ones((3, 3), np.uint8)
    for _ in range(30):
        o = outside.astype(np.float32); den = cv2.GaussianBlur(o, (0, 0), sg)
        bg = cv2.GaussianBlur(lab*o[..., None], (0, 0), sg)/np.maximum(den, 1e-4)[..., None]
        cand = add & ~removed & (den > .08) & (np.linalg.norm(lab-bg, axis=2) < thr)
        if not cand.any(): break
        _, lb = cv2.connectedComponents(cand.astype(np.uint8), 8)
        touch = np.unique(lb[(cv2.dilate(outside.astype(np.uint8), k3) > 0) & cand])
        grow = np.isin(lb, touch[touch > 0])
        if not grow.any(): break
        removed |= grow; outside |= grow
    if not removed.any(): return new, 0.0
    r = max(2, int(round(size*.003)))
    thick = cv2.morphologyEx(removed.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*r+1, 2*r+1)))
    nn, lb, st, _ = cv2.connectedComponentsWithStats(removed.astype(np.uint8), 8); keep = np.zeros(nn, bool)
    for i in range(1, nn):
        ci = lb == i; io = ci & mouth                      # the line the fill drew across the dent, away from its two ends
        # a visible edge along that line is the real outline of a mirror-like lip the AI mask missed (the fill was right): keep it. Plain backdrop there = a gap.
        es = float(np.median(grad[io])) if io.sum() >= 8 else 99.0
        # ... and the walls of a gap are real box edges: the AI outline inside the dent sits on a strong edge (dark board against the backdrop). Where the AI outline
        # wanders through a pale side panel that has taken on the backdrop colour there is no such edge: that dent is box, keep it filled.
        iw = ci & wall; ew = float(np.median(grad[iw])) if iw.sum() >= 8 else 0.0
        keep[i] = st[i, cv2.CC_STAT_AREA] >= max(40, min_area*n.sum()) and thick[ci].sum() >= .35*st[i, cv2.CC_STAT_AREA] and es < edge_max and ew >= wall_min
        if dbg is not None: dbg.append((int(st[i, cv2.CC_STAT_AREA]), round(es, 2), round(ew, 2), bool(keep[i])))
    rem = keep[lb]
    if not rem.any(): return new, 0.0
    full = np.zeros(sz[::-1], np.uint8); full[y0:y1, x0:x1] = rem
    big = cv2.resize(full*255, (W, H), interpolation=cv2.INTER_LINEAR) > 127
    out = new.copy(); out[big & (pre <= 127)] = 0
    return out, float(rem.sum())/max(1, int(n.sum()))

def _side_lines(m, eps=.004):
    """Outline of the biggest piece as a polygon: returns (contour points, [(i0, i1, n_pts, line or None)] per polygon side, perimeter). line = (point, unit direction)
    fitted to the middle 70% of the outline between two polygon corners, or None when that stretch is not straight (curved lip, chord across an open lid)."""
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs: return None
    c = max(cs, key=cv2.contourArea).reshape(-1, 2)
    if len(c) < 200: return None
    hull = cv2.convexHull(c.reshape(-1, 1, 2)); per = cv2.arcLength(hull, True)
    poly = cv2.approxPolyDP(hull, eps*per, True).reshape(-1, 2)
    if not 3 <= len(poly) <= 10: return None
    idx = sorted(set(int(np.argmin(((c-p)**2).sum(1))) for p in poly)); sides = []
    for j, i0 in enumerate(idx):
        i1 = idx[(j+1) % len(idx)]; pts = c[i0:i1+1] if i1 > i0 else np.concatenate([c[i0:], c[:i1+1]])
        n = len(pts); mid = pts[int(.15*n):max(int(.85*n), int(.15*n)+1)].astype(np.float32); line = None
        if len(mid) >= 30:
            vx, vy, px, py = cv2.fitLine(mid, cv2.DIST_HUBER, 0, .01, .01).ravel()
            res = np.abs((mid[:, 0]-px)*vy-(mid[:, 1]-py)*vx)
            if np.median(res) < 1.5 and np.percentile(res, 90) < 4.0: line = (np.array([px, py], np.float64), np.array([vx, vy], np.float64))
        sides.append((i0, i1, float(np.hypot(*(c[i1]-c[i0]).astype(float))), line))
    return c, sides, per

def _meet(l1, l2):
    (p1, d1), (p2, d2) = l1, l2; den = d1[0]*d2[1]-d1[1]*d2[0]
    if abs(den) < .05: return None                       # nearly parallel
    t = ((p2[0]-p1[0])*d2[1]-(p2[1]-p1[1])*d2[0])/den
    return p1+t*d1

def complete_corners(a, fg, long=.10, short=.08):
    """v17i. When the AI mask loses a box corner (pale glossy top, blown highlight), the convex hull can only bridge the hole with a slanted chamfer: the corner is cut off.
    Where one to three short polygon sides sit between two long STRAIGHT sides, extend the two long sides to where they meet and add the part of that corner triangle that is not
    backdrop coloured (so a real chamfer, or the thin depth edge of a book seen front-on, adds nothing). Bottom corners are skipped (contact shadow is not backdrop coloured
    either). fit_edge afterwards puts the line on the real edge. Returns (mask, area added fraction)."""
    m = (fg > 127).astype(np.uint8); sl = _side_lines(m)
    if sl is None: return fg, 0.0
    c, sides, per = sl; n = len(sides); h, w = m.shape
    ys, xs = np.where(m > 0); top, bot = ys.min(), ys.max(); size = max(xs.max()-xs.min(), bot-top)+1; cen = np.array([xs.mean(), ys.mean()])
    tris = []; islong = [sd[3] is not None and sd[2] >= long*per for sd in sides]
    for j in range(n):                                    # a run of 1-3 short sides (the hull's bridge over the lost corner) between two long straight sides
        if not islong[j]: continue
        run = []; k = (j+1) % n
        while not islong[k] and len(run) < 4 and k != j: run.append(k); k = (k+1) % n
        if not 1 <= len(run) <= 3 or not islong[k]: continue
        ln = sum(sides[r][2] for r in run)
        if ln > 2*short*per or ln < 12 or max(sides[r][2] for r in run) > 1.2*short*per: continue
        P = _meet(sides[j][3], sides[k][3])
        if P is None: continue
        V = [c[sides[run[0]][0]].astype(np.float64)]+[c[sides[r][1]].astype(np.float64) for r in run]; mid = (V[0]+V[-1])/2
        if np.hypot(*(P-mid)) > 1.2*max(ln, 20) or np.dot(P-mid, mid-cen) <= 0: continue      # the corner must lie just outside the bridge
        if P[1] > bot-.10*(bot-top): continue
        tris.append(np.round(np.array([P]+V)).astype(np.int32))
    if not tris: return fg, 0.0
    tri = np.zeros_like(m); cv2.fillPoly(tri, tris, 1); tri &= (1-m)
    if tri.sum() < 30: return fg, 0.0
    y, x = np.where(tri > 0); sg = max(8.0, size*.02); pad = int(4*sg); y0, y1, x0, x1 = max(0, y.min()-pad), min(h, y.max()+pad+1), max(0, x.min()-pad), min(w, x.max()+pad+1)
    lab = cv2.cvtColor(cv2.GaussianBlur(a[y0:y1, x0:x1], (0, 0), 1.2), cv2.COLOR_RGB2LAB).astype(np.float32); lab[..., 0] *= .3      # chroma decides: a shadow is still backdrop
    k = max(5, int(size*.006)) | 1
    o = (cv2.dilate(np.maximum(m, tri)[y0:y1, x0:x1], np.ones((k, k), np.uint8)) == 0).astype(np.float32)
    den = cv2.GaussianBlur(o, (0, 0), sg); bg = cv2.GaussianBlur(lab*o[..., None], (0, 0), sg)/np.maximum(den, 1e-4)[..., None]
    nonbg = ((np.linalg.norm(lab-bg, axis=2) > 10.0) & (den > .02)).astype(np.uint8)
    out = m.copy(); added = 0
    for t in tris:
        one = np.zeros_like(m); cv2.fillPoly(one, [t], 1); one &= (1-m); sub = one[y0:y1, x0:x1]
        add = cv2.morphologyEx(sub & nonbg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        if sub.sum() < 30 or add.sum() < .5*sub.sum(): continue
        nn, lb = cv2.connectedComponents(add, 8); touch = np.unique(lb[(cv2.dilate(m[y0:y1, x0:x1], np.ones((5, 5), np.uint8)) > 0) & (add > 0)])
        add = np.isin(lb, touch[touch > 0]).astype(np.uint8)
        add = cv2.morphologyEx(add, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)) & sub
        out[y0:y1, x0:x1] |= add; added += int(add.sum())
    if added == 0 or added > .03*m.sum(): return fg, 0.0
    return (out*255).astype(np.uint8), added/max(1, int(m.sum()))

def trim_spikes(fg, long=.10, tol=1.5, min_out=6.0, max_out=.06, max_cut=.008):
    """v17i. An unglued flap or paper lip that sticks up past a box corner (the "horn"). The convex-hull trim cannot remove it because the tip of the lip IS a hull corner.
    Fit a straight line to the middle of each long side of the outline, let neighbouring lines meet, and cut whatever sticks out past either line near that corner.
    Only removes pixels; needs both sides straight; skipped unless something sticks out at least min_out px and at most max_out of the box size. Returns (mask, area cut fraction)."""
    m = (fg > 127).astype(np.uint8); sl = _side_lines(m)
    if sl is None: return fg, 0.0
    c, sides, per = sl; n = len(sides); h, w = m.shape
    ys, xs = np.where(m > 0); size = max(xs.max()-xs.min(), ys.max()-ys.min())+1; cen = np.array([xs.mean(), ys.mean()]); out = m.copy(); cut = 0
    for j in range(n):
        s0, s1 = sides[j], sides[(j+1) % n]                                   # they share the corner c[s0[1]]
        if s0[3] is None or s1[3] is None or s0[2] < long*per or s1[2] < long*per: continue
        P = _meet(s0[3], s1[3]); V = c[s0[1]].astype(np.float64)
        if P is None or np.hypot(*(P-V)) > max_out*size*1.5: continue
        rho = .45*min(s0[2], s1[2]); x0, x1, y0, y1 = int(max(0, P[0]-rho)), int(min(w, P[0]+rho+1)), int(max(0, P[1]-rho)), int(min(h, P[1]+rho+1))
        if x1-x0 < 8 or y1-y0 < 8: continue
        yy, xx = np.mgrid[y0:y1, x0:x1]; dist = np.full(xx.shape, -1e9, np.float32)
        for p0, d in (s0[3], s1[3]):
            nrm = np.array([d[1], -d[0]]); nrm = nrm if np.dot(cen-p0, nrm) < 0 else -nrm           # points away from the box
            dist = np.maximum(dist, ((xx-p0[0])*nrm[0]+(yy-p0[1])*nrm[1]).astype(np.float32))
        sel = (out[y0:y1, x0:x1] > 0) & (dist > tol) & ((xx-P[0])**2+(yy-P[1])**2 <= rho*rho)
        if not sel.any(): continue
        mo = float(dist[sel].max())
        if mo < min_out or mo > max_out*size or sel.sum() > max_cut*m.sum(): continue
        out[y0:y1, x0:x1][sel] = 0; cut += int(sel.sum())
    if cut == 0: return fg, 0.0
    nn, lb, st, _ = cv2.connectedComponentsWithStats(out, 8)                   # a cut can leave crumbs
    if nn > 2: out = ((st[:, 4] >= .02*st[1:, 4].max())[lb] & (lb > 0)).astype(np.uint8)
    return (out*255).astype(np.uint8), cut/max(1, int(m.sum()))

def defringe(a, fg, px=None):
    """v17i. The outline sits in the middle of the lens blur, so the outermost pixels of the box are part box, part backdrop: on a black box that is a light blue line.
    For each pixel in a thin rim, take the box colour just inside (F) and the backdrop colour just outside (B). A pixel that lies on the straight line between the two
    is a blend: give it back the box share it lost (c + (1-alpha)(F-B)). A pixel that is NOT on that line is real detail (white paper lip, printed border) and is left
    alone. Pixels just outside the outline get F, so the soft edge of the cutout carries no backdrop. Returns (image, share of rim pixels corrected)."""
    m = (fg > 127).astype(np.uint8)
    if px is None: px = max(4, int(max(m.shape)*.0016))
    din = cv2.distanceTransform(m, cv2.DIST_L2, 3); dout = cv2.distanceTransform(1-m, cv2.DIST_L2, 3)
    f = a.astype(np.float32); core = (din > px).astype(np.float32); far = (dout > 2).astype(np.float32); sg = float(px)
    dF = cv2.GaussianBlur(core, (0, 0), sg); F = cv2.GaussianBlur(f*core[..., None], (0, 0), sg)/np.maximum(dF, 1e-4)[..., None]
    dB = cv2.GaussianBlur(far, (0, 0), sg); B = cv2.GaussianBlur(f*far[..., None], (0, 0), sg)/np.maximum(dB, 1e-4)[..., None]
    rim = (din > 0) & (din <= px) & (dF > .02) & (dB > .02)
    fb = F-B; n2 = (fb**2).sum(2); al = np.clip(((f-B)*fb).sum(2)/np.maximum(n2, 1e-3), 0, 1)
    res = np.linalg.norm(f-(B+al[..., None]*fb), axis=2)
    ok = rim & (n2 > 30.0**2) & (res < 14.0) & (al < .92)
    wgt = cv2.GaussianBlur(ok.astype(np.float32), (0, 0), .8)*rim*np.clip(1.25-din/px, 0, 1)
    out = f+(wgt*(1-al))[..., None]*fb
    halo = (m == 0) & (dout <= px) & (dF > .02)                                # outside the outline, under the soft edge
    out[halo] = F[halo]
    return np.clip(out, 0, 255).astype(np.uint8), float(ok.sum())/max(1, int(rim.sum()))

def dark_sheen(a, fg, med, lmax=115.0, cfull=8.0, czero=13.0):
    """v17i. Glossy black board mirrors the blue backdrop over whole faces, far wider than the rim rim_decontaminate looks at (and its 'colour just inside' reference is
    blue as well, so it sees nothing wrong). On a coloured backdrop, DARK pixels whose colour leans the backdrop's way lose that lean. Only weak colour is touched
    (full strength up to chroma 8, nothing above 13: measured on the catalogue, sheen on black board sits at 2-7, navy print at 10 and up), so navy / royal blue print keeps its colour; lightness is not changed. Returns (image, share of box changed)."""
    if med is None or np.max(med)-np.min(med) <= 40: return a, 0.0
    ref = cv2.cvtColor(np.uint8(np.clip(med, 0, 255)).reshape(1, 1, 3), cv2.COLOR_RGB2LAB).astype(np.float32).reshape(3); u = ref[1:]-128; nu = float(np.hypot(*u))
    if nu < 8: return a, 0.0
    u /= nu; lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); A = lab[..., 1]-128; Bb = lab[..., 2]-128
    comp = A*u[0]+Bb*u[1]; ch = np.sqrt(A*A+Bb*Bb)
    wgt = np.clip((lmax-lab[..., 0])/40.0, 0, 1)*np.clip((czero-comp)/(czero-cfull), 0, 1)*np.clip((comp/np.maximum(ch, 1e-3)-.75)/.15, 0, 1)*(comp > 0)*(fg > 127)
    wgt = cv2.GaussianBlur(wgt.astype(np.float32), (0, 0), 1.0)*(fg > 127)
    lab[..., 1] -= wgt*comp*u[0]; lab[..., 2] -= wgt*comp*u[1]
    return cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB), float((wgt > .25).sum())/max(1, int((fg > 127).sum()))

def floor_reflection(a, fg, med, force=False):
    """v17i. A very glossy plain cover standing on the blue turntable mirrors it: the bottom of the cover turns grey-blue with a ragged upper border. Find a band that
    runs the full width of the box at its foot and is shifted towards the backdrop colour compared with the plain cover just above it, and give that band the cover's
    own colour back (hue fully, lightness mostly; fine texture kept). OPT-IN per photo ("floor_reflection": true in overrides.json): run on every photo it also
    recoloured real blue print at the foot of a box. Even when asked for, it only acts when the cover above the band is one plain colour and the backdrop is coloured. Returns (image, band height as a share of the box)."""
    if med is None or (np.max(med)-np.min(med) <= 40 and not force): return a, 0.0
    m = fg > 127; ys, xs = np.where(m)
    if len(ys) < 5000: return a, 0.0
    top, bot = ys.min(), ys.max(); Hb = bot-top+1
    ref0 = cv2.cvtColor(np.uint8(np.clip(med, 0, 255)).reshape(1, 1, 3), cv2.COLOR_RGB2LAB).astype(np.float32).reshape(3); u = ref0[1:]-128; u /= max(float(np.hypot(*u)), 1e-3)
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); comp = (lab[..., 1]-128)*u[0]+(lab[..., 2]-128)*u[1]      # lean towards the backdrop colour
    rows = np.arange(top, bot+1); prof = np.array([np.median(comp[y][m[y]]) if m[y].sum() > 20 else np.nan for y in rows])
    prof = np.where(np.isnan(prof), np.nanmedian(prof), prof); prof = cv2.GaussianBlur(prof.reshape(-1, 1).astype(np.float32), (1, 0), max(2.0, Hb*.004)).ravel()
    base = float(np.median(prof[int(.35*Hb):int(.62*Hb)])); hot = prof > base+5.0
    k = Hb-1-int(.012*Hb)                                  # walk up from just above the foot while the row is shifted
    if not hot[k]: return a, 0.0
    while k > 0 and hot[k-1]: k -= 1
    zh = (Hb-k)/Hb
    if not .04 <= zh <= .38: return a, 0.0
    b0, b1 = top+max(0, k-int(.14*Hb)), top+max(1, k-int(.03*Hb)); band = m[b0:b1]
    if band.sum() < 2000: return a, 0.0
    refpx = lab[b0:b1][band]; ref = np.median(refpx, 0); mad = np.median(np.abs(refpx[:, 1:]-ref[1:]), 0).max()
    if mad > 3.0 and not force: return a, 0.0              # the cover above is not one plain colour: could be artwork, leave it
    cref = (ref[1]-128)*u[0]+(ref[2]-128)*u[1]
    zone = m & (comp > cref+3.5); zone[:top+max(0, k-int(.04*Hb))] = False; zone[top+k+int(.03*Hb):] |= m[top+k+int(.03*Hb):]
    zone = cv2.morphologyEx(zone.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(zone, 8)
    if n < 2: return a, 0.0
    zone = (lb == 1+int(np.argmax(st[1:, cv2.CC_STAT_AREA])))
    zm = np.median(lab[zone], 0); w = cv2.GaussianBlur(zone.astype(np.float32), (0, 0), 3.0)*m
    out = lab.copy()
    for c in (1, 2): out[..., c] = lab[..., c]+w*((ref[c]+.4*(lab[..., c]-zm[c]))-lab[..., c])
    out[..., 0] = lab[..., 0]+w*.8*(ref[0]-zm[0])
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB), float(zh)

def cap_rim_glare(a, fg, cap=232.0):
    """v17i. A glossy top or side edge that is blown to pure white disappears into the white background, and the box looks as if a strip is missing. Where the rim is
    near white but the box just inside is NOT white, hold the rim just under paper white so the edge still reads. White boxes are untouched. Returns (image, rim share capped)."""
    m = (fg > 127).astype(np.uint8); R = max(6, int(max(m.shape)*.006)); d = cv2.distanceTransform(m, cv2.DIST_L2, 3)
    rim = (d > 0) & (d <= R); core = (d > R).astype(np.float32); f = a.astype(np.float32); sg = R*1.5
    den = cv2.GaussianBlur(core, (0, 0), sg); inner = cv2.GaussianBlur(f.mean(2)*core, (0, 0), sg)/np.maximum(den, 1e-4)
    hot = rim & (f.min(2) > cap) & (den > .02) & (inner < 222)
    if not hot.any(): return a, 0.0
    wgt = cv2.GaussianBlur(hot.astype(np.float32), (0, 0), 1.0)*rim*np.clip((222-inner)/20.0, 0, 1)
    mx = f.max(2); scale = np.where(mx > cap, cap/np.maximum(mx, 1), 1.0)
    out = f*(1-wgt[..., None]*(1-scale[..., None]))
    return np.clip(out, 0, 255).astype(np.uint8), float(hot.sum())/max(1, int(rim.sum()))

def smooth_fg(fg):
    """Removes the scalloped staircase on outlines: blur + re-threshold the mask (corners stay sharp at this radius)."""
    sg = max(2.5, max(fg.shape)*.0015); b = cv2.GaussianBlur(fg, (0, 0), sg)
    return ((b > 127)*255).astype(np.uint8)

def cast_fix(a, fg, prot=None):
    """Pale/neutral boxes shot on a colored backdrop keep a blue bounce cast. Remove the blue/cyan side of the tint only (cream stays warm, gray goes neutral)."""
    m = fg > 127; lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); A, B = lab[..., 1]-128, lab[..., 2]-128
    ch = np.sqrt(A**2+B**2)
    if np.median(lab[..., 0][m]) < 150 or ch[m].mean() > 22: return a
    w = np.clip((30-ch)/12.0, 0, 1)*(prot if prot is not None else 1)       # only low-chroma pixels; real artwork colors are left alone
    lab[..., 2] = 128+B+np.maximum(-B, 0)*.85*w              # blue -> neutral (b* negative = blue)
    lab[..., 1] = 128+A+np.maximum(-A, 0)*.5*w               # cyan/green-ish -> toward neutral
    return cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)

def haze_fix(a, fg, prot=None):
    """Glossy light surfaces (e.g. the top of a white panel) mirror the blue backdrop as a faint gray-green/cyan sheen. On LIGHT, nearly neutral pixels with a blue/cyan-side tint, pull the tint to neutral. Real pastel artwork has more color than this and is left alone."""
    m = fg > 127; lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); L, A, B = lab[..., 0], lab[..., 1]-128, lab[..., 2]-128
    ch = np.sqrt(A**2+B**2)
    side = np.clip(((-B)/5.0), 0, 1).clip(0, 1) + np.clip(((-A)-2)/5.0, 0, 1)*np.clip((4-B)/4.0, 0, 1)     # blue side or green/cyan side tint
    w = np.clip((L-70)/35.0, 0, 1)*np.clip((26-ch)/10.0, 0, 1)*np.clip(side, 0, 1)*m
    if prot is not None: w = w*prot
    w = cv2.GaussianBlur(w.astype(np.float32), (0, 0), 4)
    lab[..., 1] = 128+A*(1-.85*w); lab[..., 2] = 128+B*(1-.85*w)
    return cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)

def edge_define(a, fg):
    """White-on-white fix: bright box edges vanish on the white background. Cap blown highlights and darken a thin soft rim on bright edge pixels."""
    m = (fg > 127).astype(np.uint8); h, w = m.shape; k = max(5, int(max(h, w)*.0045))
    inner = (m - cv2.erode(m, np.ones((k, k), np.uint8))).astype(np.float32)
    rim = np.clip(cv2.GaussianBlur(inner, (0, 0), k*.7)*1.6, 0, 1)*(m > 0)
    f = a.astype(np.float32); L = f.mean(2)
    bright = np.clip((L-185)/45.0, 0, 1)
    f = f*(1-.15*rim*bright)[..., None]                     # soft darker rim only where the edge is bright
    top = 240.0; mx = f.max(2, keepdims=True); over = np.clip((mx-top)/(255-top), 0, 1)
    f = f*(1-.05*over)                                     # keep big flat whites just under paper-white
    return np.clip(f, 0, 255).astype(np.uint8)

def composite(a, fg):
    """Returns white-background composite, box bbox, and the soft mask + shadow alpha (for the transparent cutout)."""
    h, w, _ = a.shape; k = max(3, int(w*.0015)) | 1
    soft2 = np.clip((cv2.GaussianBlur(fg, (k*2+1, k*2+1), 0).astype(np.float32)/255-.08)/.84, 0, 1)
    soft = soft2[..., None]
    ys, xs = np.where(fg > 127); yb = ys.max(); xl, xr = xs.min(), xs.max()
    bh = yb-ys.min(); band = max(4, int(bh*.05)); drop = max(3, int(bh*.012)); m = (fg > 127).astype(np.uint8)
    edge = np.zeros_like(m, dtype=np.float32)
    floor = max(0, yb - band + 1)
    edge[floor:yb+1] = m[floor:yb+1]
    edge = cv2.warpAffine(edge, np.float32([[1, 0, 0], [0, 1, drop]]), (w, h))
    sh2 = np.clip(cv2.GaussianBlur(edge, (0, 0), max(6, (xr-xl)*.012))*.55, 0, .30); sh = sh2[..., None]
    comp = np.clip(a*soft+(255*(1-sh))*(1-soft), 0, 255).astype(np.uint8)
    return comp, (xl, ys.min(), xr, yb), soft2, sh2

def _square_canvas(arr, bbox, pad, fill):
    h, w = arr.shape[:2]; l, t, r, b = bbox; side = max(r-l, b-t); half = int(side/2*(1+2*pad)); cx, cy = (l+r)//2, (t+b)//2
    ch = arr.shape[2] if arr.ndim == 3 else 1
    canvas = np.empty((half*2, half*2, ch), arr.dtype); canvas[:] = fill
    sx0, sy0 = cx-half, cy-half; x0, y0, x1, y1 = max(0, sx0), max(0, sy0), min(w, cx+half), min(h, cy+half)
    canvas[y0-sy0:y1-sy0, x0-sx0:x1-sx0] = arr[y0:y1, x0:x1].reshape(y1-y0, x1-x0, ch)
    return canvas

def despill(a, fg, ch, prot=None):
    """Colored backdrop (blue/green): pull the backdrop color out of the box. Full strength on the outline, gentle inside on near-neutral pixels."""
    f = a.astype(np.float32); o = [i for i in range(3) if i != ch]
    lim = np.maximum(f[..., o[0]], f[..., o[1]]); excess = np.maximum(f[..., ch]-lim, 0)
    fgb = (fg > 127).astype(np.uint8); k = max(9, int(max(a.shape[:2])*.012))
    band = (fgb - cv2.erode(fgb, np.ones((k, k), np.uint8))).astype(np.float32)
    band = cv2.GaussianBlur(band, (0, 0), k/3.0); band = np.clip(band*2.2, 0, 1)
    inner = .6*np.clip((40-excess)/24.0, 0, 1)          # (smooth ramp, no hard step)  near-neutral surfaces tinted by bounce light; real blue/green artwork (big excess) is left alone
    if prot is not None: inner = inner*prot
    if float((excess[fgb > 0] > 15).mean()) > .10: inner = inner*0          # box has real blue/green artwork: only strip the thin fringe, never the interior
    keepblue = np.clip((120-excess)/70.0, 0, 1)             # strongly blue/green ink (big excess) is real artwork: spare it, only strip the weak spill fringe
    w = np.maximum(band*keepblue, inner)*(fgb > 0)
    f[..., ch] = f[..., ch]-excess*w
    return np.clip(f, 0, 255).astype(np.uint8)

def boundary_support(rgb, mask):
    height, width = mask.shape
    scale = min(1, 800 / max(height, width))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    image = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
    binary = (cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST) > 127).astype(np.uint8)
    outline = binary - cv2.erode(binary, np.ones((3, 3), np.uint8))
    if not outline.any():
        return 0.0
    channels = cv2.split(cv2.GaussianBlur(image, (3, 3), 0))
    edges = np.maximum.reduce([cv2.Canny(ch, 15, 45) for ch in channels])
    nearby = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    return float((nearby[outline > 0] > 0).mean())

def solidity(fg):
    """Area / convex-hull area of each box piece (pieces over 3% of the biggest). Returns the lowest value; 1.0 = fully convex."""
    n, lb, st, _ = cv2.connectedComponentsWithStats((fg > 127).astype(np.uint8), 8)
    if n < 2: return 1.0
    big = st[1:, cv2.CC_STAT_AREA].max(); low = 1.0
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] < .03*big: continue
        cs, _ = cv2.findContours((lb == i).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        c = max(cs, key=cv2.contourArea); ha = cv2.contourArea(cv2.convexHull(c))
        if ha > 0: low = min(low, cv2.contourArea(c)/ha)
    return float(low)

def pedestal_check(fg):
    """Turntable or tent in the cutout shows up as an abrupt change in outline width low on the shape: the width suddenly drops and stays low (a pedestal under a wide box) or jumps and stays high
    (a table wider than the box). The natural V of a box bottom seen at an angle is a gradual taper and is ignored. Returns a short description or None."""
    n, lb, st, _ = cv2.connectedComponentsWithStats((fg > 127).astype(np.uint8), 8)
    if n < 2: return None
    mm = lb == (1+int(np.argmax(st[1:, cv2.CC_STAT_AREA])))
    f = 4; mm = mm[::f, ::f]; rows = np.where(mm.any(1))[0]
    if len(rows) < 60: return None
    y0, y1 = rows[0], rows[-1]; h = y1-y0+1
    w = np.array([(lambda c: c[-1]-c[0]+1)(np.where(mm[y])[0]) if mm[y].any() else 0 for y in range(y0, y1+1)], float)
    k = max(3, int(h*.03))
    for y in range(int(h*.40), int(h*.82)):
        above = w[max(0, y-k):y].mean(); below = w[y:y+k].mean(); plateau = w[y+k:y+4*k].mean() if y+4*k <= h else None
        if above < 1 or plateau is None: continue
        if below < .72*above and plateau < .72*above: return 'width drops %.0f%% low on the shape (pedestal or turntable)' % (100*(1-plateau/above))
        if below > 1.30*above and plateau > 1.30*above: return 'width jumps %.0f%% low on the shape (turntable or table)' % (100*(plateau/above-1))
    return None

def curved_bottom(fg):
    """A box's lower outline is a few straight lines; a turntable shows as a large smooth arc. Fits the lowest outline of the biggest piece with three straight segments and returns the worst gap as a
    fraction of the shape height (near 0 for boxes, 0.06 or more when a round turntable is in the cutout)."""
    n, lb, st, _ = cv2.connectedComponentsWithStats((fg > 127).astype(np.uint8), 8)
    if n < 2: return 0.0
    mm = (lb == (1+int(np.argmax(st[1:, cv2.CC_STAT_AREA]))))[::4, ::4]
    cols = np.where(mm.any(0))[0]; rows = np.where(mm.any(1))[0]
    if len(cols) < 40 or len(rows) < 40: return 0.0
    x = np.arange(cols[0], cols[-1]+1); yb = np.array([np.where(mm[:, c])[0][-1] if mm[:, c].any() else np.nan for c in x], float)
    ok = ~np.isnan(yb); x, yb = x[ok], yb[ok]; h = rows[-1]-rows[0]+1
    if len(x) < 40: return 0.0
    yb = np.convolve(yb, np.ones(5)/5, mode='same'); x, yb = x[3:-3], yb[3:-3]
    best = 1e9; idx = list(range(10, len(x)-10, 4))
    def err(i, j):
        xs_, ys_ = x[i:j+1], yb[i:j+1]
        if len(xs_) < 3: return 0.0
        co = np.polyfit(xs_, ys_, 1); return float(np.abs(np.polyval(co, xs_)-ys_).max())
    for p in idx:                       # three straight segments: left edge, bottom, right edge (a 3/4-view box has these); an arc cannot be fit by them
        for q in idx:
            if q <= p+6: continue
            best = min(best, max(err(0, p), err(p, q), err(q, len(x)-1)))
    return float(best/h)

def backdrop_in_cutout(a, fg, med):
    """Colored (blue/green) backdrop only: a blob of pixels matching the backdrop colour INSIDE the cutout means the turntable top or backdrop was kept as part of the box. Returns the biggest such blob as a
    fraction of the cutout area (about 0 for normal photos)."""
    if med is None or np.max(med)-np.min(med) <= 40: return 0.0
    f = 4; s = a[::f, ::f]; m = (fg[::f, ::f] > 127).astype(np.uint8)
    if m.sum() < 100: return 0.0
    inner = cv2.erode(m, np.ones((5, 5), np.uint8))
    lab = cv2.cvtColor(s, cv2.COLOR_RGB2LAB).astype(np.float32); ref = cv2.cvtColor(np.uint8(np.clip(med, 0, 255)).reshape(1, 1, 3), cv2.COLOR_RGB2LAB).astype(np.float32).reshape(3)
    d = np.sqrt(((lab-ref)**2*np.array([.4, 1, 1], np.float32)).sum(2))
    hit = ((d < 14) & (inner > 0)).astype(np.uint8); hit = cv2.morphologyEx(hit, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(hit, 8)
    return float(st[1:, cv2.CC_STAT_AREA].max()/max(1, int(m.sum()))) if n > 1 else 0.0

def backdrop_noise(a, fg):
    """Std-dev of lightness in the backdrop ring outside the box (1/8 scale). A clean backdrop is smooth (< ~20); a tent wall, table edge or turntable in frame is not."""
    _f = 8; s = a[::_f, ::_f]; m = fg[::_f, ::_f]
    h, w = s.shape[:2]; k = max(3, int(max(h, w)*.03))
    wide = cv2.dilate((m > 127).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    ring = np.zeros((h, w), bool); bw = max(2, int(min(h, w)*.12)); ring[:bw] = True; ring[-bw:] = True; ring[:, :bw] = True; ring[:, -bw:] = True
    sel = ring & (wide == 0)
    if sel.mean() < .02: return 0.0
    L = cv2.cvtColor(cv2.GaussianBlur(s, (0, 0), 1), cv2.COLOR_RGB2GRAY).astype(np.float32)
    gx = cv2.Sobel(L, cv2.CV_32F, 1, 0); gy = cv2.Sobel(L, cv2.CV_32F, 0, 1); g = np.sqrt(gx**2+gy**2)
    return float(np.percentile(g[sel], 97))

def rim_decontaminate(a, fg, frac=.022, apply=True):
    """Blue backdrop light reflects off glossy edges as a blue strip. Inside a rim along the outline, pixels clearly bluer than the box colour just inside them get their colour (a*, b*)
    pulled to that inner colour; lightness (shading) is kept. Real blue art is untouched because its inner neighbours are blue too. Returns (image, share of rim pixels that were contaminated)."""
    m = (fg > 127).astype(np.uint8); R = max(8, int(max(m.shape)*frac))
    d = cv2.distanceTransform(m, cv2.DIST_L2, 3); rim = (d > 0) & (d <= R); core = (d > R).astype(np.float32)
    if core.sum() < 500 or not rim.any(): return a, 0.0
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32); sg = max(4.0, R*.8)
    den = cv2.GaussianBlur(core, (0, 0), sg); ok = den > .02; dn = np.maximum(den, 1e-4)
    inner = [cv2.GaussianBlur(lab[..., c]*core, (0, 0), sg)/dn for c in (1, 2)]
    # v17i: a dark rim pixel is compared with (and pulled to) the DARK colour inside, a light one with the light colour: a black border next to red/tan print was being
    # pulled to the average of all three and came out brown.
    dark = lab[..., 0] < 60
    for cls in (dark, ~dark):
        cw = core*cls; dc = cv2.GaussianBlur(cw, (0, 0), sg); use = cls & (dc > .03)
        if not use.any(): continue
        for i, c in enumerate((1, 2)): inner[i] = np.where(use, cv2.GaussianBlur(lab[..., c]*cw, (0, 0), sg)/np.maximum(dc, 1e-4), inner[i])
    warm = dark & (inner[1] > 131)                 # near-black is never pulled warmer than neutral (a black border beside brown print stays black)
    kk = np.where(warm, 3.0/np.maximum(inner[1]-128, 3.0), 1.0)
    inner = [128+(inner[0]-128)*kk, 128+(inner[1]-128)*kk]
    blueness = (inner[1]-lab[..., 2]) + .5*np.maximum(inner[0]-lab[..., 1], 0)
    contaminated = (blueness > 9) & (lab[..., 2] < 130) & ok & rim
    share = float(contaminated[rim].mean())
    if not apply: return a, share
    ramp = np.clip((R-d)/(R*.4), 0, 1)
    w = np.clip((blueness-9)/12.0, 0, 1)*ramp*(ok & rim)
    w = cv2.GaussianBlur(w.astype(np.float32), (0, 0), 1.5)*(m > 0)
    for c, i in ((1, 0), (2, 1)): lab[..., c] = lab[..., c]+w*(inner[i]-lab[..., c])
    return cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB), share


def regrow(a, fg, reach=.012, max_add=.08):
    """The AI outline sometimes sits a few pixels inside the true edge (pale or glossy edges next to a similar backdrop). Fit the smooth backdrop from the frame border, then add pixels that sit within
    reach of the outline, differ from that backdrop AND still look like the box colour just inside the outline. Returns (mask, area_added_fraction); rejected (original returned, -1) if it would add > max_add."""
    h, w = fg.shape; sc = 900.0/max(h, w); sw, sh = int(w*sc), int(h*sc)
    m = (cv2.resize(fg, (sw, sh), interpolation=cv2.INTER_AREA) > 127).astype(np.uint8)
    if m.sum() < 200: return fg, 0.0
    lab = cv2.cvtColor(cv2.GaussianBlur(cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA), (0, 0), 1.5), cv2.COLOR_RGB2LAB).astype(np.float32)
    kk = max(5, int(max(sw, sh)*.05)); far = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*kk+1, 2*kk+1))) == 0
    ring = np.zeros((sh, sw), bool); b = max(4, int(min(sw, sh)*.08)); ring[:b] = ring[-b:] = True; ring[:, :b] = ring[:, -b:] = True; ring &= far
    if ring.sum() < 300: return fg, 0.0
    yy, xx = np.mgrid[0:sh, 0:sw]; X = xx/sw; Y = yy/sh; A = np.stack([np.ones_like(X), X, Y, X*X, Y*Y, X*Y], -1)
    d2 = np.zeros((sh, sw), np.float32)
    for c in range(3):
        co, *_ = np.linalg.lstsq(A[ring], lab[..., c][ring], rcond=None); d2 += (lab[..., c]-A@co)**2
    dist = np.sqrt(d2); r = dist[ring]; thr = max(9.0, float(np.median(r)+4*r.std()))
    R = max(3, int(max(sw, sh)*reach)); ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*R+1, 2*R+1))
    near = (cv2.dilate(m, ker) > 0) & (m == 0); core = cv2.erode(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*R+1, 2*R+1))).astype(np.float32)
    if core.sum() < 100: return fg, 0.0
    sg = max(4.0, R*1.5); den = np.maximum(cv2.GaussianBlur(core, (0, 0), sg), 1e-4)
    inner = np.stack([cv2.GaussianBlur(lab[..., c]*core, (0, 0), sg)/den for c in range(3)], -1)
    dbox = np.sqrt(((lab-inner)**2*np.array([.5, 1, 1], np.float32)).sum(2))
    add = near & (dist > thr) & (dbox < 28)
    out = np.maximum(m, add.astype(np.uint8)); out = cv2.morphologyEx(out, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lb, st, _ = cv2.connectedComponentsWithStats(out, 8)
    if n > 2: out = (st[:, 4] >= .02*st[1:, 4].max())[lb].astype(np.uint8)*(lb > 0)
    frac = (int(out.sum())-int(m.sum()))/max(1, int(m.sum()))
    if frac > max_add or frac < 0: return fg, -1.0
    big = cv2.resize(out*255, (w, h), interpolation=cv2.INTER_LINEAR)
    return np.maximum(fg, ((big > 127)*255).astype(np.uint8)), frac

def _strip_core(img,m):
    """img RGB uint8, m bool mask (same size). Returns box mask with turntable removed."""
    h,w=m.shape
    ys,xs=np.where(m); y0,y1,x0,x1=ys.min(),ys.max(),xs.min(),xs.max(); bh=y1-y0
    lab=cv2.cvtColor(img,cv2.COLOR_RGB2LAB).astype(np.float32)
    # references: the outer left/right 22% of the mask is turntable (it is much wider than the box)
    low=m.copy(); cx0=x0+.22*(x1-x0); cx1=x1-.22*(x1-x0)
    colx=np.arange(w)[None,:]; low&=((colx<cx0)|(colx>cx1)); low[:int(y0+.55*bh)]=False
    refs=[]
    L=lab[low]
    if len(L)<200: return m
    # k-means (3) on lower pixels, keep clusters with large share
    Z=L.astype(np.float32); crit=(cv2.TERM_CRITERIA_EPS+cv2.TERM_CRITERIA_MAX_ITER,20,1.0)
    _,lbl,cen=cv2.kmeans(Z[::max(1,len(Z)//4000)],4,None,crit,3,cv2.KMEANS_PP_CENTERS)
    cnt=np.bincount(lbl.ravel(),minlength=4)
    refs=[cen[i] for i in range(4) if cnt[i]>.10*cnt.sum()]
    # blue top reference: strongly blue-cyan pixels in mask (b* low)
    bluemask=None
    D=np.min([np.linalg.norm(lab-r,axis=2) for r in refs],0)
    sim=m&(D<17)
    bl=m&(lab[...,2]<100)&(lab[...,1]>108)&(lab[...,1]<138)&(lab[...,0]>100)
    if bl.sum()>.06*m.sum():
        # box must not itself be strongly blue: look at the upper-middle of the mask
        cm=m.copy(); cm[:int(y0+.1*bh)]=False; cm[int(y0+.55*bh):]=False
        blue_ok = (np.median(lab[cm&~bl][:,2]) > 98) if (cm&~bl).sum()>50 else True
        if blue_ok: sim|=bl; bluemask=bl
    # connected to the bottom of the mask
    n,cc=cv2.connectedComponents(sim.astype(np.uint8),connectivity=4)
    keep=np.zeros_like(sim)
    bot=np.unique(cc[(np.arange(h)[:,None]>=y0+.85*bh)&sim])
    for k in bot:
        if k>0: keep|=(cc==k)
    # also turntable color regions touching the sides/bottom band large: remove all sim comps with centroid in lower 55%
    for k in range(1,n):
        c=(cc==k); a=c.sum()
        if a>.004*m.sum():
            yy=np.where(c)[0]
            if yy.mean()>y0+.55*bh: keep|=c
    if bluemask is not None: keep|=cv2.dilate(bluemask.astype(np.uint8),np.ones((5,5),np.uint8))>0
    box=m&~keep
    box=cv2.morphologyEx(box.astype(np.uint8),cv2.MORPH_OPEN,np.ones((5,5),np.uint8))
    n,cc,st,_=cv2.connectedComponentsWithStats(box,connectivity=8)
    if n<=1: return m
    k=1+np.argmax(st[1:,4]); box=(cc==k)
    box=cv2.morphologyEx(box.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((9,9),np.uint8))>0
    # box is convex-ish: fill with hull
    cs,_=cv2.findContours(box.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    c=max(cs,key=cv2.contourArea); hull=cv2.convexHull(c)
    hm=np.zeros((h,w),np.uint8); cv2.fillPoly(hm,[hull],1)
    return (hm>0)&m | box

def strip_turntable(raw, fg):
    """Remove a visible turntable (grey body, blue top, cable) from the cutout; returns a 0/255 uint8 mask at fg's size."""
    h, w = fg.shape
    sc = min(1.0, 900/max(h, w))
    sm = cv2.resize(raw, (int(w*sc), int(h*sc)), interpolation=cv2.INTER_AREA) if sc < 1 else raw
    mm = cv2.resize((fg > 0).astype(np.uint8), (sm.shape[1], sm.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
    b = _strip_core(np.ascontiguousarray(sm[..., :3]).astype(np.uint8), mm)
    up = cv2.resize(b.astype(np.uint8)*255, (w, h), interpolation=cv2.INTER_LINEAR) > 127
    return (up & (fg > 0)).astype(np.uint8)*255

def _run_once(src, out, long=2400, pad=.125, wide=True, options=None):
    name = os.path.basename(src)
    out = str(out)
    for ext in flow.VARIANTS:
        validate_output(out + ext, Path(src).resolve())
    ov = flow.options(Path(src).parent.name, name) if options is None else options
    if ov.get('skip'): raise ValueError('Photo is held by override')
    raw = load(src); problems = []; warn = []; fg = None; method = None; hole_frac = 0.0; mask_src = 'none'
    if 'focus_rect' in ov:
        l, t, r, b = ov['focus_rect']
        height, width = raw.shape[:2]
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
            raise ValueError('Invalid focus reference coordinates')
        patch = raw[round(t*height):round(b*height), round(l*width):round(r*width)]
        if min(patch.shape[:2]) < 8:
            raise ValueError('Focus reference is too small')
        detail = cv2.Laplacian(cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY), cv2.CV_32F)
        if np.percentile(np.abs(detail), 90) < ov['focus_min']:
            problems.append('Printed focus reference failed')
    _mp = mask_path(src)
    if not ov.get('method') and not ov.get('rect'):          # AI cutout is the only normal path; anything else is flagged
        if not os.path.exists(_mp): problems.append('no AI mask')
        else:
            try:
                with Image.open(_mp) as _mi:
                    if _mi.info.get('source_sha256') != flow.digest(src):
                        problems.append('Mask does not identify this original')
                    _m = np.array(_mi.convert('L'))      # PIL, not cv2.imread: cv2 cannot open non-ASCII paths on Windows
            except (OSError, SyntaxError): _m = None
            if _m is None: problems.append('AI mask unreadable')
            elif abs(_m.shape[1]/_m.shape[0]-raw.shape[1]/raw.shape[0]) > .02: problems.append('AI mask shape does not match the photo (remake the mask)')
            else:
                _m = cv2.resize(_m, (raw.shape[1], raw.shape[0]), interpolation=cv2.INTER_CUBIC); fg = ((_m > 127)*255).astype(np.uint8)
                if ov.get('remove_small_pieces'):
                    _n, _lb, _st, _ = cv2.connectedComponentsWithStats((fg > 0).astype(np.uint8), 8)
                    if _n > 2:
                        sizes = _st[:, cv2.CC_STAT_AREA]
                        keep = sizes >= .04 * sizes[1:].max()
                        keep[0] = False
                        fg = (keep[_lb] * 255).astype(np.uint8)
                if not ov.get('keep_edge_pieces'):      # tent walls/backdrop edges: drop small pieces that touch the frame border; interior pieces (lid, window) stay
                    _n, _lb, _st, _ = cv2.connectedComponentsWithStats((fg > 0).astype(np.uint8), 8)
                    if _n > 2:
                        _h, _w = fg.shape
                        _big = _st[1:, cv2.CC_STAT_AREA].max()
                        _mx, _my = _w * .01, _h * .01      # same band the 'touches frame edge' check uses
                        for _i in range(1, _n):
                            _x, _y, _ww, _hh, _a = _st[_i]
                            if _a < .04 * _big and (_x < _mx or _y < _my or _x + _ww > _w - _mx or _y + _hh > _h - _my):
                                fg[_lb == _i] = 0
                _fr = float((fg > 0).mean())
                if not .015 < _fr < .75: problems.append('ai mask area %.3f' % _fr); fg = None
                else:
                    _cs, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)       # B2: fill interior holes (white art read as backdrop)
                    _filled = np.zeros_like(fg); cv2.drawContours(_filled, _cs, -1, 255, cv2.FILLED)
                    hole_frac = float(((_filled > 0) & (fg == 0)).sum())/max(1, int((fg > 0).sum()))
                    openings = (_filled > 0) & (fg == 0)
                    if ov.get('strip_turntable'):
                        _filled = strip_turntable(raw, _filled); fg = _filled; openings = np.zeros_like(fg, bool); warn.append('turntable stripped from cutout')
                    if not ov.get('see_through'):
                        fg = _filled
                        if hole_frac > .15:
                            problems.append('Large interior mask holes')
                        elif hole_frac > .002:
                            warn.append('Interior mask holes filled')
                    if not ov.get('see_through') and not ov.get('no_hull'):      # v17d: close notches/gaps by default (boxes are convex); sharpen clipped corners
                        fg, _hadd = convex_fix(fg, min_solidity=.88, restore_tips=ov.get('square_tips', False), max_add=.05)
                        if _hadd > .004: warn.append('mask gaps closed (+%.1f%% area)' % (_hadd*100))
                        fg, _nadd = fill_notches(fg)
                        if _nadd > .002: warn.append('shallow dents in the outline filled (+%.1f%% area)' % (_nadd*100))
                        fg, _gap = reopen_gaps(raw, _filled, fg, backdrop_sample(raw, fg)[0])          # v17i: a filled dent that is plain backdrop (slit between two boxes) is opened again
                        if _gap > 0: warn.append('backdrop gap between pieces reopened (-%.1f%% area)' % (_gap*100))
                        if not ov.get('no_straighten'):
                            fg, _cut = straighten_outline(fg)
                            if _cut > .0015: warn.append('outline straightened (-%.1f%% area: lip trimmed)' % (_cut*100))
                        _sol = solidity(fg)
                        if ov.get('strip_turntable'):
                            _cs2, _ = cv2.findContours((fg > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                            if _cs2:
                                _c2 = max(_cs2, key=cv2.contourArea); _per = cv2.arcLength(_c2, True); _hp = cv2.arcLength(cv2.convexHull(_c2), True)
                                if _sol < .965 or _per > 1.05*_hp: problems.append('turntable strip left a ragged or partial outline (solidity %.2f, edge %.2f)' % (_sol, _per/max(_hp, 1)))
                        if _sol < .93: problems.append('mask not solid (%.2f): a chunk may be missing' % _sol)
                    if ov.get('straight_closed_edges'):
                        fg, _hadd = convex_fix(fg, restore_tips=ov.get('square_tips', False))
                        if ov.get('see_through'):
                            fg[openings] = 0
                    if boundary_support(raw, fg) < .10:
                        problems.append('AI outline has little support in the source photo')
                    _y, _x = np.where(fg > 0); _sh, _sw = fg.shape
                    if _x.min() < _sw*.01 or _x.max() > _sw*.99 or _y.min() < _sh*.01 or _y.max() > _sh*.99: problems.append('touches frame edge')
                    method = 'isnet'; mask_src = 'ai'
    if fg is None:
        a = apply_repairs(wb(raw), ov)
        fg, method, (_ok2, _why2, tried) = mask_box(a, ov.get('rect'), ov.get('method'), ov.get('cut'))
        mask_src = 'rules'
        if not _ok2: problems.append(_why2)
    if not np.any(fg > 127): raise ValueError('Empty foreground after cutout')
    if ov.get('trim'):   # keep only this part of the found box (fractions of its own bounding box: left, top, right, bottom); cuts a stray strip
        _y, _x = np.where(fg > 127); bl, br, bt, bb = _x.min(), _x.max(), _y.min(), _y.max(); tl, tt, tr, tb = ov['trim']; keep = np.zeros_like(fg)
        keep[int(bt+(bb-bt)*tt):int(bt+(bb-bt)*tb)+1, int(bl+(br-bl)*tl):int(bl+(br-bl)*tr)+1] = 1; fg = fg*keep
    if mask_src == "rules": fg = smooth_fg(fg)
    if not np.any(fg > 127): raise ValueError("Empty foreground after trimming")
    if ov.get('keystone'):                       # straight-on face shot from a slight angle: warp the 4-corner outline back to a rectangle
        _cs, _ = cv2.findContours((fg > 127).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE); _c = max(_cs, key=cv2.contourArea)
        _q = cv2.approxPolyDP(_c, .02*cv2.arcLength(_c, True), True)
        if len(_q) == 4:
            _q = _q.reshape(4, 2).astype(np.float32); _s = _q.sum(1); _d = np.diff(_q, axis=1).ravel()
            _o = np.array([_q[np.argmin(_s)], _q[np.argmin(_d)], _q[np.argmax(_s)], _q[np.argmax(_d)]], np.float32)       # tl, tr, br, bl
            if len(np.unique(_o, axis=0)) != 4: raise ValueError('Ambiguous keystone corners')
            _w = (np.linalg.norm(_o[1]-_o[0])+np.linalg.norm(_o[2]-_o[3]))/2; _h = (np.linalg.norm(_o[3]-_o[0])+np.linalg.norm(_o[2]-_o[1]))/2
            _cx, _cy = _q[:, 0].mean(), _q[:, 1].mean(); _dst = np.array([[_cx-_w/2, _cy-_h/2], [_cx+_w/2, _cy-_h/2], [_cx+_w/2, _cy+_h/2], [_cx-_w/2, _cy+_h/2]], np.float32)
            _M = cv2.getPerspectiveTransform(_o, _dst); _hh, _ww = fg.shape
            raw = cv2.warpPerspective(raw, _M, (_ww, _hh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
            fg = ((cv2.warpPerspective(fg, _M, (_ww, _hh), flags=cv2.INTER_LINEAR) > 127)*255).astype(np.uint8)
        else: problems.append('keystone: outline is not a 4-corner shape')
    _ped = pedestal_check(fg) if not ov.get('allow_base') else None
    if _ped: problems.append('turntable or tent in cutout: ' + _ped)
    ys, xs = np.where(fg > 127); H, W = fg.shape
    box_px = int(max(xs.max()-xs.min(), ys.max()-ys.min())+1)
    if box_px < 1500: problems.append('box only %d px (enlarged too much)' % box_px)
    elif box_px < 1900: warn.append('box %d px (enlarged %.2fx)' % (box_px, 1920/box_px))
    _rin = raw[fg > 127]; blown_in = float((_rin.min(1) >= 250).mean()) if len(_rin) else 0.0      # lost highlights are measured on the INPUT (edge_define hides them later)
    if (_rin >= 254).mean(axis=0).max() > .01: warn.append('Input channel clipping above 1%')
    if blown_in > .10: problems.append('%.1f%% of box blown out in the original photo' % (blown_in*100))
    elif blown_in > .01: warn.append('%.1f%% of box blown out in the original' % (blown_in*100))
    med, clean = backdrop_sample(raw, fg)                          # B8: backdrop color from the border outside the mask, one sample for wb and spill
    if med is None:
        problems.append('backdrop not measurable (%.1f%% clean)' % (clean*100)); a = apply_repairs(wb(raw), ov)
        _t = np.median(a[:int(a.shape[0]*.12), int(a.shape[1]*.25):int(a.shape[1]*.75)].reshape(-1, 3), 0)
    else:
        a = apply_repairs(wb(raw, ov.get('neutral_rgb', med)), ov); _t = med
    spill = int(np.argmax(_t)) if _t.max()-_t.min() > 40 else None
    _bic = backdrop_in_cutout(raw, fg, med) if not ov.get('allow_base') else 0.0
    if _bic > .03: problems.append('backdrop or turntable top inside the cutout (%.0f%% of box)' % (_bic*100))
    l, r, t, b = xs.min(), xs.max(), ys.min(), ys.max(); side = max(r-l, b-t); P = int(side*(pad+.12))
    cx, cy = (l+r)//2, (t+b)//2; half = side//2+P
    L, R, T, B = max(0, cx-half), min(W, cx+half), max(0, cy-half), min(H, cy+half)
    a, fg = a[T:B, L:R], fg[T:B, L:R]
    k = 3200/max(a.shape[:2])
    if k < 1: a = cv2.resize(a, None, fx=k, fy=k, interpolation=cv2.INTER_AREA); fg = cv2.resize(fg, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_LINEAR)
    fg0_area = int((fg > 127).sum())
    if ov.get('legacy_edge'):                    # v17g behaviour: per-pixel regrow + snap (kept for comparison only)
        if not ov.get('no_regrow'):
            fg, _rg = regrow(a, fg)
            if _rg > .004: warn.append('edge regrown (+%.1f%% area)' % (_rg*100))
            elif _rg < 0: warn.append('edge regrow rejected (would add too much)')
        fg, edge_moved = snap_edge(a, fg)
        if edge_moved < 0: warn.append('outline check rejected (area changed >15%): AI outline kept')
        elif edge_moved > .30: warn.append('AI mask was loose: outline moved in %.0f%% of the edge band' % (edge_moved*100))
    else:                                        # v17h: one smooth outline fitted to the sharp edge in the photo
        _poly = not ov.get('see_through') and not ov.get('no_hull') and not ov.get('no_straighten') and mask_src == 'ai'
        if _poly:
            fg, _cadd = complete_corners(a, fg)   # v17i: corner the AI mask lost, rebuilt from the two straight sides where the photo shows box there
            if _cadd > 0: warn.append('cut-off corner rebuilt (+%.1f%% area)' % (_cadd*100))
        fg, edge_moved, _evid = fit_edge(a, fg)
        if _poly and edge_moved >= 0:
            fg, _scut = trim_spikes(fg)           # v17i: flap / paper lip sticking out past a corner
            if _scut > 0: warn.append('lip sticking out past a corner trimmed (-%.2f%% area)' % (_scut*100))
        if edge_moved < 0: warn.append('edge fit rejected (area changed >10%): AI outline kept')
        else:
            if edge_moved > 6: warn.append('AI mask was loose: outline moved %.0f px on average' % edge_moved)
            if _evid < .40: warn.append('only %.0f%% of the outline has a visible edge in the photo (pale box on pale backdrop?): check' % (_evid*100))
    snap_area = int((fg > 127).sum())
    if spill is not None and ov.get('confirmed_neutral_stock') is True:
        _c0 = _chroma(a, fg > 127)
        _pr = art_protect(a, fg)
        a = despill(a, fg, spill, _pr); a = edge_decolor(a, fg); a = cast_fix(a, fg, _pr); a = haze_fix(a, fg, _pr)      # gloss_fix removed (B4): it turned real navy/blue art black
        _c1 = _chroma(a, fg > 127)
        if _c0 >= 8 and _c1 < .75*_c0: problems.append('color strength dropped %.0f%% (%.1f->%.1f)' % ((1-_c1/_c0)*100, _c0, _c1))
    a, _fr = defringe(a, fg)                      # v17i: half-backdrop pixels on the outline get their box colour back
    if ov.get('floor_reflection'):                # opt-in per photo (overrides.json): on its own it cannot tell a mirrored turntable from blue print at the foot of a box
        a, _refl = floor_reflection(a, fg, med, force=ov.get('floor_reflection') == 'force')      # v17i: turntable mirrored in the foot of a glossy plain cover
        if _refl > 0: warn.append('turntable reflection at the foot of the box recoloured (%.0f%% of height): check' % (_refl*100))
    a, _sheen = dark_sheen(a, fg, med)            # v17i: blue backdrop mirrored in glossy black
    if _sheen > .25: warn.append('blue sheen taken off dark gloss (%.0f%% of box)' % (_sheen*100))
    a, _rimshare = rim_decontaminate(a, fg)       # v17d: blue backdrop light on edges, always
    if _rimshare > .35: warn.append('heavy blue edge spill (%.0f%% of rim), fixed: check' % (_rimshare*100))
    nd = 0
    if ov.get('dust_cleanup', True):
        a, nd = clean_dust(a, fg)
        a, _nh = clean_hairs(a, fg)
        if _nh > 0: nd += _nh; warn.append('%d hair/lint marks removed' % _nh)
    if ov.get('tone', 'capture') in ('auto', 'white'):
        a = flatten(a, fg, tone=ov.get('tone'))
        a = pop(a)
        a = polish(a, fg)
        a = edge_define(a, fg)
    _px = a[fg > 127]; clip_frac = float(((_px.max(1) <= 4) | (_px.min(1) >= 251)).mean()) if len(_px) else 0.0
    if clip_frac > .05: problems.append('%.1f%% of box pure black/white' % (clip_frac*100))
    ok = not problems; why = '; '.join(problems) or 'ok'
    a, _glare = cap_rim_glare(a, fg)              # v17i: blown glossy edge would vanish on white
    if spill is not None: a = edge_extend(a, fg, px=1)
    comp, bbox, soft, sh = composite(a, fg)
    # --- master (white background)
    can = _square_canvas(comp, bbox, pad, 255)
    im = Image.fromarray(can).resize((long, long), Image.LANCZOS)
    _atomic(im, out+'.jpg', 'JPEG', quality=90, optimize=True, progressive=True, subsampling=0); _atomic(im, out+'.webp', 'WEBP', quality=82, method=4)
    # --- transparent cutout (shadow kept as faint black alpha)
    alpha = np.clip(soft+sh*(1-soft), 0, 1); col = np.where(alpha[..., None] > 1e-3, (a*soft[..., None])/np.maximum(alpha[..., None], 1e-3), 0)
    rgba = np.dstack([np.clip(col, 0, 255), alpha*255]).astype(np.uint8)
    cut = _square_canvas(rgba, bbox, pad, np.array([255, 255, 255, 0], np.uint8))
    cim = Image.fromarray(cut, 'RGBA').resize((long, long), Image.LANCZOS)
    _atomic(cim, out+'-cut.png', 'PNG', compress_level=3)
    # --- wide hero 3200x1800: product in the right 55%, left 45% clean
    if wide:
        cw, chh = 3200, 1800; bgc = (242, 243, 245)
        l2, t2, r2, b2 = bbox; sc = min(0.78*chh/max(1, (b2-t2)), 0.50*cw/max(1, (r2-l2)))
        pad_px = int(max(r2-l2, b2-t2)*.08); x0, y0, x1, y1 = max(0, l2-pad_px), max(0, t2-pad_px), min(rgba.shape[1], r2+pad_px), min(rgba.shape[0], b2+pad_px)
        crop = Image.fromarray(rgba[y0:y1, x0:x1])
        crop = crop.resize((max(1, int(crop.width*sc)), max(1, int(crop.height*sc))), Image.LANCZOS)
        bg = Image.new('RGBA', (cw, chh), bgc+(255,)); cxw = int(cw*(.45+.55/2)); cyw = int(chh*.52)
        bg.alpha_composite(crop, (cxw-crop.width//2, cyw-crop.height//2)); _atomic(bg.convert('RGB'), out+'-wide.jpg', 'JPEG', quality=88, optimize=True, progressive=True, subsampling=0)
    return {'file': name, 'size': im.size, 'cutout': method, 'qc_ok': bool(ok), 'qc': why, 'engine': ENGINE, 'warn': '; '.join(warn), 'mask_src': mask_src, 'hole_frac': round(hole_frac, 4), 'box_px': box_px, 'clip_frac': round(clip_frac, 4), 'edge_moved': round(edge_moved, 3), 'areas': [fg0_area, snap_area, int((fg > 127).sum())], 'blown_in': round(blown_in, 4), 'backdrop_clean': round(clean, 3), 'dust_px': nd, 'repairs': len(ov.get('repair', []))+len(ov.get('clone', [])), 'wide': bool(wide)}

def maskcheck(d, outp):
    fs = sorted(glob.glob(os.path.join(d, '*', '*.jpg'))); T = 300; cols = 8; rows = (len(fs)+cols-1)//cols
    sheet = Image.new('RGB', (cols*T, rows*(T+14)), 'white'); from PIL import ImageDraw; dr = ImageDraw.Draw(sheet); rep = []
    for i, f in enumerate(fs):
        a = wb(load(f)); h, w, _ = a.shape; sc = 600/max(h, w); s = cv2.resize(a, (int(w*sc), int(h*sc)), interpolation=cv2.INTER_AREA)
        with Image.open(mask_path(f)) as cached:
            m = np.asarray(cached.convert('L').resize((s.shape[1], s.shape[0])))
        method = 'cached AI'
        ok, why = qc_mask((m > 127).astype(np.uint8))
        ov_img = s.copy(); cs, _ = cv2.findContours((m > 127).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(ov_img, cs, -1, (255, 0, 0) if not ok else (0, 200, 0), 3)
        im = Image.fromarray(ov_img); im.thumbnail((T, T)); x, y = (i % cols)*T, (i//cols)*(T+14); sheet.paste(im, (x, y+14))
        dr.text((x+2, y+1), f"{i} {os.path.basename(os.path.dirname(f))[:14]} {method}{'' if ok else ' !'+why[:18]}", fill='red' if not ok else 'black')
        rep.append((i, f, method, ok, why))
    _atomic(sheet, outp, 'JPEG', quality=85)
    for r in rep:
        if not r[3]: print('CHECK', r)
    print('masks ok:', sum(1 for r in rep if r[3]), '/', len(rep))

if __name__ == '__main__':
    if sys.argv[1] == '--maskcheck': maskcheck(sys.argv[2], sys.argv[3])
    else:
        with flow.writer():
            result = run(sys.argv[1], sys.argv[2])
        print(result)
        sys.exit(0 if result['qc_ok'] else 3)


_TT_WORDS = ('turntable', 'tent', 'not solid', 'backdrop or turntable')
def run(src, out, long=2400, pad=.125, wide=True, options=None):
    """Render once; when the QC finds a turntable/tent/missing-chunk problem, retry with the turntable stripped and keep that only if it passes."""
    ov = flow.options(Path(src).parent.name, os.path.basename(src)) if options is None else options
    r = _run_once(src, out, long, pad, wide, ov)
    if r.get('qc_ok') or ov.get('strip_turntable') or ov.get('allow_base') or not any(k in r.get('qc', '') for k in _TT_WORDS):
        return r
    r2 = _run_once(src, out, long, pad, wide, dict(ov, strip_turntable=True))
    if r2.get('qc_ok'): return r2
    r1 = _run_once(src, out, long, pad, wide, ov)       # put the original render back
    r1['warn'] = (r1.get('warn', '') + '; turntable strip tried, still failed: ' + r2.get('qc', '')[:80]).strip('; ')
    return r1
