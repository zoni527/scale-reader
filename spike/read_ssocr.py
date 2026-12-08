import csv, re, subprocess, sys
from pathlib import Path
import cv2
import numpy as np

DATA = Path(sys.argv[1]); CROPS = Path(sys.argv[2]); OUT = Path(sys.argv[3])
OUT.mkdir(exist_ok=True)


def clean(crop, block):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    gray = cv2.resize(gray, (int(w * 200 / h), 200))
    gray = cv2.createCLAHE(2.0, (4, 4)).apply(gray)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 10)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    H, W = ink.shape
    keep = np.zeros_like(ink)
    tall = [s for s in stats[1:] if s[3] > 0.2 * H and s[0] > 0 and s[1] > 0 and s[0] + s[2] < W and s[1] + s[3] < H]
    if not tall:
        return None
    # Each LCD segment is its own blob. The vertical segments set the digit band;
    # keep every blob inside it except small square-ish ones (kg letters, decimal point)
    ref = max(s[3] for s in tall)
    top = min(s[1] for s in tall if s[3] >= 0.5 * ref)
    bottom = max(s[1] + s[3] for s in tall if s[3] >= 0.5 * ref)
    band = bottom - top
    for i in range(1, n):
        x, y, sw, sh, area = stats[i]
        if x == 0 or y == 0 or x + sw >= W or y + sh >= H:
            continue
        if y < top - 0.1 * band or y + sh > bottom + 0.1 * band:
            continue
        if max(sw, sh) < 0.3 * band or area < 40:
            continue
        keep[labels == i] = 255
    ys, xs = np.nonzero(keep)
    if len(xs) == 0:
        return None
    # only keep blobs in the band where most digit ink is (drops "Max 150kg" text)
    keep = keep[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    # undo the italic slant: pick the shear with the sharpest column profile
    best = None
    for shear in np.linspace(-0.35, 0.35, 15):
        hh, ww = keep.shape
        M = np.float32([[1, shear, -shear * hh if shear > 0 else 0], [0, 1, 0]])
        out = cv2.warpAffine(keep, M, (ww + int(abs(shear) * hh) + 1, hh))
        score = (out.sum(axis=0).astype(float) ** 2).sum()
        if best is None or score > best[0]:
            best = (score, out)
    img = cv2.copyMakeBorder(best[1], 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=0)
    return 255 - img  # black digits on white


def ssocr(path, extra):
    out = subprocess.run(["ssocr", "-a", "-d", "-1", "-c", "digits", *extra, str(path)],
                         capture_output=True, text=True).stdout.strip()
    return out


def as_weight(digits):
    digits = digits.replace("_", "").replace(".", "").replace("-", "")
    if re.fullmatch(r"[1-9]\d{2,3}", digits):
        w = f"{digits[:-1]}.{digits[-1]}"
        if 40 <= float(w) <= 150:  # Max. 150 kg
            return w
    return ""


rows = list(csv.DictReader(open(DATA / "truth.csv")))
ok = 0; got = 0; scored = 0
for i, r in enumerate(rows):
    crop = cv2.imread(str(CROPS / f"{r['asset_id']}.png"))
    if crop is None or crop.max() == 0:
        print(i, r["true_weight"], "NO CROP"); continue
    tried = []
    answer = ""
    for flip in (0, 1):
        c = cv2.rotate(crop, cv2.ROTATE_180) if flip else crop
        for block in (51, 101):
            img = clean(c, block)
            if img is None:
                continue
            f = OUT / f"{i}_{flip}_{block}.png"; cv2.imwrite(str(f), img)
            for extra in ([], ["closing", "2"], ["-n", "6", "closing", "4"]):
                raw = ssocr(f, extra)
                tried.append(raw)
                if not answer and as_weight(raw):
                    answer = as_weight(raw)
    truth = r["true_weight"]
    if truth != "???":
        scored += 1
        got += bool(answer)
        ok += answer != "" and float(answer) == float(truth)
    mark = "OK" if answer and truth != "???" and float(answer) == float(truth) else ("" if not answer else "WRONG")
    print(i, truth, "->", answer or "-", mark, " raw:", " ".join(t or "∅" for t in tried[:6]))
print(f"\ncorrect {ok}/{scored}, answered {got}")
