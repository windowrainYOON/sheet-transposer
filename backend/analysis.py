"""
페이지 분석: Audiveris(음표) + Vision(코드) + 원본 이미지(가사·제목 영역 잘라내기).

분석은 페이지당 수십 초가 걸리므로 한 번만 수행하고 결과를 작업 폴더에 저장합니다.
키를 바꿀 때는 저장된 결과로 다시 그리기만 합니다.
"""
import json
import os
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import List, Optional

import numpy as np
from PIL import Image, ImageDraw

import audiveris
import chord_ocr
import pages as pages_mod

# 가사 영역 탐색 범위 (오선 간격 배수)
LYRIC_SEARCH_START = 0.6  # 오선 맨 아래 줄 아래부터
LYRIC_SEARCH_MAX = 12.0  # 마지막 줄의 탐색 한도
LYRIC_GAP_MERGE = 0.9  # 이 간격 이하로 떨어진 글줄은 한 덩어리
LYRIC_VERSE_GAP = 2.0  # 높이가 비슷한 글줄(여러 절 가사)은 이 간격까지 한 덩어리
INK_THRESHOLD = 160


@dataclass
class ChordPlacement:
    measure: int  # 페이지 내 마디 순번
    offset: str  # 마디 내 박자 위치(4분음표 단위, 분수 문자열)
    root: str
    quality: str
    bass: Optional[str]


@dataclass
class Band:
    """원본 이미지에서 잘라 둔 가사 띠 (오선별)"""
    system: int
    path: str
    top: float  # 원본 이미지 y
    bottom: float


@dataclass
class PageResult:
    index: int
    image: str
    masked: str
    mxl: str
    omr: str
    chords: List[ChordPlacement] = field(default_factory=list)
    lyric_bands: List[Band] = field(default_factory=list)
    header: Optional[str] = None  # 제목 영역 이미지
    header_height: float = 0


def _mask_music(image_path: str, geom, out_path: str) -> Image.Image:
    """음표·기둥·빔 등 악보 기호 영역을 흰색으로 지운 이미지"""
    img = Image.open(image_path).convert("L")
    draw = ImageDraw.Draw(img)
    pad = 2
    for x, y, w, h in geom.mask_boxes:
        draw.rectangle([x - pad, y - pad, x + w + pad, y + h + pad], fill=255)
    img.save(out_path)
    return img


def _assign_chords(ocr: List[chord_ocr.OcrChord], geom) -> List[ChordPlacement]:
    """코드 글자의 x 위치로 마디와 박자(가장 가까운 음표)를 찾습니다."""
    out = []
    il = geom.interline
    taken = set()
    for oc in sorted(ocr, key=lambda o: (o.system, o.x)):
        system = geom.systems[oc.system]
        cands = [geom.measures[i] for i in system.measures]
        if not cands:
            continue
        # 글자 왼쪽 끝이 속한 마디 (마디 경계 살짝 앞에 쓰인 경우도 허용)
        measure = None
        for m in cands:
            if m.left - 0.5 * il <= oc.x < m.right - 0.5 * il:
                measure = m
                break
        if measure is None:
            measure = min(cands, key=lambda m: min(abs(oc.x - m.left), abs(oc.x - m.right)))
        if measure.anchors:
            offset = min(measure.anchors, key=lambda t: abs(measure.anchors[t] - oc.x))
            # 붙어 읽힌 코드(예: 'GC/D')가 같은 음표로 몰리면 뒤 코드를 다음 음표로
            if (measure.index, offset) in taken:
                later = sorted(t for t in measure.anchors if t > offset and (measure.index, t) not in taken)
                if not later:
                    continue
                offset = later[0]
        else:
            offset = Fraction(0)
            if (measure.index, offset) in taken:
                continue
        taken.add((measure.index, offset))
        out.append(ChordPlacement(
            measure=measure.index, offset=str(offset),
            root=oc.chord.root, quality=oc.chord.quality, bass=oc.chord.bass,
        ))
    return out


def _ink_rows(arr: np.ndarray, x0: int, x1: int, y0: int, y1: int) -> np.ndarray:
    region = arr[y0:y1, x0:x1]
    return (region < INK_THRESHOLD).sum(axis=1)


def _find_lyric_band(arr: np.ndarray, geom, system_idx: int, chord_tops: List[float]):
    """오선 아래에서 가사 글줄 띠(top, bottom)를 찾습니다. 없으면 None."""
    il = geom.interline
    s = geom.systems[system_idx]
    y0 = int(s.bottom + LYRIC_SEARCH_START * il)
    if system_idx + 1 < len(geom.systems):
        nxt = geom.systems[system_idx + 1]
        # 다음 줄 코드(또는 코드 영역) 위까지
        limit = min([nxt.top - 4.5 * il] + [t - 0.3 * il for t in chord_tops if t > s.bottom])
    else:
        limit = s.bottom + LYRIC_SEARCH_MAX * il
    y1 = int(min(limit, geom.height))
    if y1 - y0 < il:
        return None

    rows = _ink_rows(arr, int(s.left), int(s.right), y0, y1)
    ink = rows > max(2, 0.002 * (s.right - s.left))
    # 글줄 덩어리 찾기
    bands, start = [], None
    for i, v in enumerate(ink):
        if v and start is None:
            start = i
        elif not v and start is not None:
            bands.append([start, i])
            start = None
    if start is not None:
        bands.append([start, len(ink)])
    if not bands:
        return None
    merged = [bands[0]]
    for b in bands[1:]:
        prev = merged[-1]
        gap = b[0] - prev[1]
        h_prev, h_cur = prev[1] - prev[0], b[1] - b[0]
        # 여러 절 가사: 높이가 비슷한 글줄은 간격이 조금 넓어도 한 덩어리로
        similar = min(h_prev, h_cur) >= 0.8 * il and abs(h_prev - h_cur) <= 0.5 * max(h_prev, h_cur)
        if gap <= LYRIC_GAP_MERGE * il or (similar and gap <= LYRIC_VERSE_GAP * il):
            prev[1] = b[1]
        else:
            merged.append(b)
    # 글자 높이(≥ 0.8 오선 간격)를 갖는 덩어리 중 잉크가 가장 많은 것 = 가사
    def mass(b):
        return rows[b[0]:b[1]].sum()
    text_like = [b for b in merged if b[1] - b[0] >= 0.8 * il] or merged
    best = max(text_like, key=mass)
    pad = 0.25 * il
    return y0 + best[0] - pad, y0 + best[1] + pad


def analyze_page(image_path: str, work_dir: str, index: int) -> PageResult:
    omr_dir = os.path.join(work_dir, f"omr-{index}")
    mxl, omr, log = audiveris.run_audiveris(image_path, omr_dir)
    if not mxl and audiveris.resolution_too_low(log):
        pages_mod.upscale(image_path, 1.6)
        mxl, omr, log = audiveris.run_audiveris(image_path, omr_dir)
    if not mxl:
        raise audiveris.AudiverisError(
            f"{index}페이지에서 악보를 인식하지 못했습니다. 더 선명한(고해상도) 이미지를 사용해 보세요."
        )

    geom = audiveris.parse_omr(omr)
    masked_path = os.path.join(work_dir, f"page-{index}-masked.png")
    masked = _mask_music(image_path, geom, masked_path)

    ocr = chord_ocr.read_chords(masked_path, image_path, geom, work_dir)
    result = PageResult(index=index, image=image_path, masked=masked_path, mxl=mxl, omr=omr)
    result.chords = _assign_chords(ocr, geom)

    arr = np.asarray(masked)
    chord_tops_by_system = {}
    for oc in ocr:
        chord_tops_by_system.setdefault(oc.system, []).append(oc.y - 1.5 * geom.interline)
    for s in geom.systems:
        nxt_tops = chord_tops_by_system.get(s.index + 1, [])
        band = _find_lyric_band(arr, geom, s.index, nxt_tops)
        if band is None:
            continue
        top, bottom = band
        crop = masked.crop((int(s.left), int(top), int(s.right) + 1, int(bottom)))
        path = os.path.join(work_dir, f"page-{index}-lyrics-{s.index}.png")
        crop.save(path)
        result.lyric_bands.append(Band(system=s.index, path=path, top=top, bottom=bottom))

    # 제목·작곡가 영역: 첫 오선의 코드 영역 위쪽 전체
    if geom.systems:
        first = geom.systems[0]
        first_chords = chord_tops_by_system.get(0, [])
        header_bottom = min([first.top - 4.5 * geom.interline] + first_chords)
        if header_bottom > 2 * geom.interline:
            original = Image.open(image_path).convert("L")
            hdr = original.crop((0, 0, geom.width, int(header_bottom)))
            # 내용이 있는 경우에만
            if (np.asarray(hdr) < INK_THRESHOLD).sum() > 50:
                path = os.path.join(work_dir, f"page-{index}-header.png")
                hdr.save(path)
                result.header = path
                result.header_height = header_bottom
    return result


def save_results(work_dir: str, results: List[PageResult], meta: dict) -> None:
    with open(os.path.join(work_dir, "job.json"), "w") as f:
        json.dump({"meta": meta, "pages": [asdict(r) for r in results]}, f, ensure_ascii=False, indent=1)


def load_results(work_dir: str):
    with open(os.path.join(work_dir, "job.json")) as f:
        data = json.load(f)
    results = []
    for p in data["pages"]:
        p["chords"] = [ChordPlacement(**c) for c in p["chords"]]
        p["lyric_bands"] = [Band(**b) for b in p["lyric_bands"]]
        results.append(PageResult(**p))
    return data["meta"], results
