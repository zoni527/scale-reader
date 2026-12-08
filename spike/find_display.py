import csv, sys
from pathlib import Path
import cv2
import numpy as np

DATA = Path(sys.argv[1])
OUT = Path(sys.argv[2])

def find(img):
    scale = 1000 / max(img.shape[:2])
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    a = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)[:, :, 1].astype(np.int16) - 128
    a = cv2.blur(a.astype(np.float32), (9, 9))
    greenish = a <= 0  # LCD a* -11..-1; skin/floor >= +6, socks +2..+3
    best = None
    for block, offset in [(101, 5), (151, 5), (201, 5), (151, 15), (251, 10), (301, 5)]:
        local = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, block, -offset)
        mask = ((local > 0) & greenish).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((21, 21), np.uint8))  # fill in digits
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            area = cv2.contourArea(c)
            if area < 2000 or area > 0.25 * gray.size:
                continue
            (cx, cy), (w, h), ang = cv2.minAreaRect(c)
            long, short = max(w, h), min(w, h)
            if short < 40 or not 1.8 <= long / short <= 3.8:
                continue
            fill = area / (w * h)
            if fill < 0.7:
                continue
            # surroundings must be darker (the scale's grey plastic)
            ring = np.zeros_like(gray); inner = np.zeros_like(gray)
            box = cv2.boxPoints(((cx, cy), (w * 1.5, h * 1.5), ang)).astype(np.int32)
            cv2.fillPoly(ring, [box], 255)
            cv2.drawContours(inner, [c], -1, 255, -1)
            ring[inner > 0] = 0
            if ring.sum() == 0:
                continue
            contrast = cv2.mean(gray, inner)[0] - cv2.mean(gray, ring)[0]
            sat_ring = cv2.mean(hsv[:, :, 1], ring)[0]
            score = contrast * fill - 0.3 * sat_ring  # floor/skin around = saturated
            if best is None or score > best[0]:
                best = (score, ((cx / scale, cy / scale), (w / scale, h / scale), ang))
    return best

def warp(img, rect):
    (cx, cy), (w, h), ang = rect
    if w < h:  # make the long side horizontal
        w, h, ang = h, w, ang - 90
    M = cv2.getRotationMatrix2D((cx, cy), ang, 1.0)
    rot = cv2.warpAffine(img, M, (img.shape[1], img.shape[0]))
    return cv2.getRectSubPix(rot, (int(w), int(h)), (cx, cy))

rows = list(csv.DictReader(open(DATA / "truth.csv")))
OUT.mkdir(exist_ok=True)
tiles = []
for i, r in enumerate(rows):
    img = cv2.imread(str(DATA / r["upright"]))
    best = find(img)
    if best is None:
        crop = np.zeros((100, 250, 3), np.uint8)
    else:
        crop = warp(img, best[1])
    cv2.imwrite(str(OUT / f"{r['asset_id']}.png"), crop)
    t = cv2.resize(crop, (300, 120))
    cv2.putText(t, f"{i} {r['true_weight']}", (3, 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)
    tiles.append(t)
while len(tiles) % 5:
    tiles.append(np.zeros_like(tiles[0]))
sheet = np.vstack([np.hstack(tiles[i:i + 5]) for i in range(0, len(tiles), 5)])
cv2.imwrite(str(OUT.parent / "crops_sheet.jpg"), sheet)
