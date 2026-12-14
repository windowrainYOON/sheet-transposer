"""
조를 옮긴 악보를 verovio로 SVG 렌더링하고, 원본의 가사·제목 이미지를 음표 위치에 맞춰 덧붙입니다.

가사 배치 원리:
  원본(.omr)과 새 악보(SVG) 모두에서 '마디 안 박자 위치 -> 음표의 x좌표'를 구해,
  같은 박자끼리 짝지은 기준점들 사이 구간별로 원본 가사 띠를 잘라 새 위치에 놓습니다.
  (음표가 서로 대응하지 않는 마디는 마디 양 끝만 기준으로 맞춤)
"""
import base64
import io
import os
import re
import threading
import xml.etree.ElementTree as ET
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

import verovio
from music21 import common, harmony, stream
from PIL import Image

from score_builder import measure_list, to_musicxml

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)
S = "{%s}" % SVG_NS
XHREF = "{%s}href" % XLINK_NS

PAGE_WIDTH = 2100
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
TRANSLATE_RE = re.compile(r"translate\(\s*(-?[\d.]+)[ ,]+(-?[\d.]+)\s*\)")
HIGHLIGHT_COLOR = "#ff3b30"
# verovio는 폰트 리소스 경로를 스레드별로 기억하므로 매번 명시하고, 동시 렌더링은 직렬화
VEROVIO_DATA = os.path.join(os.path.dirname(verovio.__file__), "data")
_verovio_lock = threading.Lock()


def _classes(el) -> set:
    return set((el.get("class") or "").split())


def _translate(el) -> Optional[Tuple[float, float]]:
    m = TRANSLATE_RE.search(el.get("transform") or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def _first_use_x(el) -> Optional[float]:
    xs = []
    for u in el.iter(S + "use"):
        t = _translate(u)
        if t:
            xs.append(t[0])
    return min(xs) if xs else None


def _y_extent(el) -> Tuple[float, float]:
    """요소 하위 그래픽의 대략적인 세로 범위"""
    ys = []
    for d in el.iter():
        tag = d.tag.replace(S, "")
        if tag == "path":
            nums = [float(v) for v in NUM_RE.findall(d.get("d") or "")]
            ys += nums[1::2]
        elif tag == "use":
            t = _translate(d)
            if t:
                ys.append(t[1])
        elif tag == "polygon":
            nums = [float(v) for v in NUM_RE.findall(d.get("points") or "")]
            ys += nums[1::2]
        elif tag in ("text", "tspan", "rect") and d.get("y"):
            try:
                ys.append(float(d.get("y")))
            except ValueError:
                pass
    return (min(ys), max(ys)) if ys else (0.0, 0.0)


def _layer_events(layer) -> List[Optional[float]]:
    """레이어 안의 음표/화음/쉼표를 순서대로 -> 각 x (보이지 않는 쉼표는 None)"""
    out: List[Optional[float]] = []

    def walk(el):
        for child in el:
            cls = _classes(child)
            if "chord" in cls:
                out.append(_first_use_x(child))
            elif "note" in cls:
                head = None
                for g in child.iter(S + "g"):
                    if "notehead" in _classes(g):
                        head = g
                        break
                out.append(_first_use_x(head if head is not None else child))
            elif "rest" in cls or "mRest" in cls or "multiRest" in cls:
                out.append(_first_use_x(child))
            elif "space" in cls:
                out.append(None)
            else:
                walk(child)

    walk(layer)
    return out


def _m21_events(m: stream.Measure) -> List[List[Fraction]]:
    """마디의 성부별 음표/쉼표 시작 박자 목록 (verovio 레이어 순서와 대응)"""
    voices = list(m.voices) or [m]
    out = []
    for v in voices:
        offs = []
        for n in v.notesAndRests:
            if isinstance(n, harmony.ChordSymbol):
                continue
            offs.append(Fraction(common.opFrac(n.offset)))
        out.append(offs)
    return out


class _Measure:
    def __init__(self, el, system_idx):
        self.el = el
        self.system = system_idx
        staff = next(g for g in el.iter(S + "g") if "staff" in _classes(g))
        lines = [p for p in staff.findall(S + "path")][:5]
        coords = [[float(v) for v in NUM_RE.findall(p.get("d"))] for p in lines]
        self.left = min(c[0] for c in coords)
        self.right = max(c[2] for c in coords)
        ys = sorted(c[1] for c in coords)
        self.top, self.bottom = ys[0], ys[-1]
        self.interline = (self.bottom - self.top) / 4
        self.layers = [g for g in staff.iter(S + "g") if "layer" in _classes(g)]


def _column_ink(path: str):
    import numpy as np

    arr = np.asarray(Image.open(path).convert("L"))
    return (arr < 160).sum(axis=0)


def _blank_runs(ink, a: int, b: int):
    runs, start = [], None
    for c in range(a, b + 1):
        if ink[c] == 0 and start is None:
            start = c
        elif ink[c] != 0 and start is not None:
            runs.append((start, c - 1))
            start = None
    if start is not None:
        runs.append((start, b))
    return runs


def _cut(ink, lo: float, hi: float, target: float, offset: float, min_run: float) -> Optional[float]:
    """
    원본 좌표 lo~hi 사이에서 자를 위치.
    한글 음절 내부의 좁은 틈(예: 'ㄹ|ㅣ')에서 자르지 않도록, min_run 이상 넓은 빈틈의
    가운데 중 target에 가까운 곳을 고름. 없으면 None.
    """
    a, b = int(max(lo + 1 - offset, 0)), int(min(hi - 1 - offset, len(ink) - 1))
    if b <= a:
        return None
    t = target - offset
    runs = _blank_runs(ink, a, b)
    wide = [r for r in runs if r[1] - r[0] + 1 >= min_run]
    if wide:
        r = min(wide, key=lambda r: abs((r[0] + r[1]) / 2 - t))
        return (r[0] + r[1]) / 2 + offset
    return None  # 자를 만한 틈이 없음 -> 앞뒤 조각을 이어 붙임


def _layout_row(slices, left_limit: float, right_limit: float) -> None:
    """
    한 줄의 가사 조각들을 원하는 위치(음표 아래)에 최대한 가깝게, 겹치지 않게 배치.
    자리가 모자라면 전체를 같은 비율로 좁힘.
    """
    if not slices:
        return
    avail = right_limit - left_limit
    total = sum(sl["w"] for sl in slices)
    if total > avail > 0:
        f = avail / total
        for sl in slices:
            # 기준점 기준으로 좁힘
            sl["x"] = sl["anchor"] - (sl["anchor"] - sl["x"]) * f
            sl["w"] *= f
    slices[0]["x"] = max(slices[0]["x"], left_limit)
    for i in range(1, len(slices)):
        prev = slices[i - 1]
        slices[i]["x"] = max(slices[i]["x"], prev["x"] + prev["w"])
    slices[-1]["x"] = min(slices[-1]["x"], right_limit - slices[-1]["w"])
    for i in range(len(slices) - 2, -1, -1):
        slices[i]["x"] = min(slices[i]["x"], slices[i + 1]["x"] - slices[i]["w"])


def _png_data_uri(path: str) -> Tuple[str, int, int]:
    img = Image.open(path)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(), img.width, img.height


def render_page(score: stream.Score, page, geom, highlight: List[int]) -> str:
    """
    score: 조를 옮긴 페이지 악보, page: analysis.PageResult, geom: audiveris.PageGeom,
    highlight: 표시할(박자 오류 의심) 마디 순번
    """
    with _verovio_lock:
        tk = verovio.toolkit(False)
        tk.setResourcePath(VEROVIO_DATA)
        tk.setOptions({
            "pageWidth": PAGE_WIDTH,
            "pageHeight": 60000,
            "adjustPageHeight": True,
            "breaks": "encoded",
            "header": "none",
            "footer": "none",
            "svgViewBox": True,
            "svgRemoveXlink": False,
        })
        if not tk.loadData(to_musicxml(score)):
            raise RuntimeError("악보 렌더링에 실패했습니다: " + tk.getLog()[:300])
        svg_text = tk.renderToSVG(1)
    root = ET.fromstring(svg_text)

    inner = next(el for el in root.iter(S + "svg") if "definition-scale" in _classes(el))
    vb = [float(v) for v in inner.get("viewBox").split()]
    margin = next(g for g in inner.iter(S + "g") if "page-margin" in _classes(g))
    mx, my = _translate(margin) or (0.0, 0.0)
    content_w = vb[2] - 2 * mx

    systems = [g for g in margin.iter(S + "g") if "system" in _classes(g)]
    rmeasures: List[_Measure] = []
    for si, sys_el in enumerate(systems):
        for g in sys_el.iter(S + "g"):
            if "measure" in _classes(g):
                rmeasures.append(_Measure(g, si))

    m21_measures = measure_list(score)
    defs = root.find(S + "defs")
    if defs is None:
        defs = ET.SubElement(root, S + "defs")

    # --- 박자 오류 의심 마디 표시 -------------------------------------------
    for idx in highlight:
        if idx < len(rmeasures):
            rm = rmeasures[idx]
            rect = ET.Element(S + "rect", {
                "x": str(rm.left), "y": str(rm.top - 1.5 * rm.interline),
                "width": str(rm.right - rm.left), "height": str(rm.bottom - rm.top + 3 * rm.interline),
                "fill": HIGHLIGHT_COLOR, "fill-opacity": "0.12", "stroke": "none",
                "class": "suspect",
            })
            rm.el.insert(0, rect)

    # --- 가사 띠 ---------------------------------------------------------------
    bands = {b.system: b for b in page.lyric_bands}
    band_ids: Dict[int, Tuple[str, int, int]] = {}
    band_ink = {b.system: _column_ink(b.path) for b in page.lyric_bands}
    for b in page.lyric_bands:
        uri, w, h = _png_data_uri(b.path)
        bid = f"lyrics-band-{page.index}-{b.system}"
        img = ET.SubElement(defs, S + "image", {"id": bid, "width": str(w), "height": str(h),
                                                 "preserveAspectRatio": "none"})
        img.set(XHREF, uri)
        band_ids[b.system] = (bid, w, h)

    overlays: Dict[int, ET.Element] = {}
    lyric_bottom: Dict[int, float] = {}
    if bands and len(rmeasures) == len(geom.measures) == len(m21_measures):
        # 렌더링된 오선별: 음표·기둥이 내려오는 최저 지점
        lowest: Dict[int, float] = {}
        for rm in rmeasures:
            lo = rm.bottom
            for layer in rm.layers:
                lo = max(lo, _y_extent(layer)[1])
            lowest[rm.system] = max(lowest.get(rm.system, lo), lo)

        # 오선별 가사 띠 세로 위치 결정
        sys_y: Dict[int, float] = {}
        for rm, om in zip(rmeasures, geom.measures):
            band = bands.get(om.system)
            if band is None:
                continue
            s = rm.interline / geom.interline
            osys = geom.systems[om.system]
            y = max(rm.bottom + s * (band.top - osys.bottom), lowest[rm.system] + 0.4 * rm.interline)
            sys_y[rm.system] = max(sys_y.get(rm.system, y), y)

        row_slices: Dict[int, list] = {}
        row_bounds: Dict[int, list] = {}
        for rm, om, m in zip(rmeasures, geom.measures, m21_measures):
            band = bands.get(om.system)
            if band is None or rm.system not in sys_y:
                continue
            bid, bw, bh = band_ids[om.system]
            osys = geom.systems[om.system]
            s = rm.interline / geom.interline

            # 기준점: 마디 양 끝 + 같은 박자의 음표
            rend_anchor: Dict[Fraction, float] = {}
            for layer, offs in zip(rm.layers, _m21_events(m)):
                xs = _layer_events(layer)
                if len(xs) != len(offs):
                    continue
                for off, x in zip(offs, xs):
                    if x is not None:
                        rend_anchor[off] = min(x, rend_anchor.get(off, x))
            pairs = [(om.left, rm.left)]
            for off in sorted(set(rend_anchor) & set(om.anchors)):
                pairs.append((om.anchors[off], rend_anchor[off]))
            pairs.append((om.right, rm.right))
            # 양쪽 모두 증가하는 순서만 사용
            mono = [pairs[0]]
            for p in pairs[1:]:
                if p[0] > mono[-1][0] and p[1] > mono[-1][1]:
                    mono.append(p)
            pairs = mono

            y = sys_y[rm.system]
            h = s * (band.bottom - band.top)
            lyric_bottom[rm.system] = max(lyric_bottom.get(rm.system, 0), y + h)

            ink = band_ink[om.system]
            off = int(osys.left)
            il_o = geom.interline
            rad = 0.8 * il_o
            min_run = 0.5 * il_o  # 띄어쓰기 수준의 틈 (음절 내부 자모 사이 틈보다 넓게)
            # 원본에서 자를 위치: 마디 경계 근처 + 기준점 사이의 넓은 빈틈
            first = _cut(ink, om.left - rad, om.left + rad, om.left, off, min_run)
            last = _cut(ink, om.right - rad, om.right + rad, om.right, off, min_run)
            cuts = [first if first is not None else om.left]
            anchors_for_slice = [pairs[0]]
            for k in range(len(pairs) - 1):
                a0, a1 = pairs[k][0], pairs[k + 1][0]
                c = _cut(ink, a0, a1, (a0 + a1) / 2, off, min_run)
                if c is None:
                    continue  # 자를 틈이 없으면 다음 기준점과 한 조각으로
                cuts.append(c)
                anchors_for_slice.append(pairs[k + 1])
            cuts.append(last if last is not None else om.right)

            for k, (a, A) in enumerate(anchors_for_slice):
                L, R = cuts[k], cuts[k + 1]
                # 글자가 있는 열만 남김 (빈 공간은 자리를 차지하지 않도록)
                li, ri = int(max(L - off, 0)), int(min(R - off, len(ink) - 1))
                cols = [c for c in range(li, ri + 1) if ink[c] > 0]
                if not cols:
                    continue
                L2, R2 = cols[0] - 1 + off, cols[-1] + 2 + off
                row_slices.setdefault(rm.system, []).append({
                    "anchor": A, "x": A - s * (a - L2), "w": s * (R2 - L2),
                    "vx": L2 - off, "vw": R2 - L2, "bid": bid, "bh": bh, "y": y, "h": h,
                })
            row_bounds.setdefault(rm.system, [rm.left, rm.right])
            row_bounds[rm.system][1] = rm.right

        for si, slices in row_slices.items():
            left_limit, right_limit = row_bounds[si]
            _layout_row(slices, left_limit, right_limit + 0.5 * rmeasures[0].interline)
            g = overlays.setdefault(si, ET.SubElement(systems[si], S + "g", {"class": "lyrics-overlay"}))
            for sl in slices:
                nested = ET.SubElement(g, S + "svg", {
                    "x": f"{sl['x']:.1f}", "y": f"{sl['y']:.1f}", "width": f"{sl['w']:.1f}", "height": f"{sl['h']:.1f}",
                    "viewBox": f"{sl['vx']:.1f} 0 {sl['vw']:.1f} {sl['bh']}", "preserveAspectRatio": "none",
                    "overflow": "hidden",
                })
                use = ET.SubElement(nested, S + "use")
                use.set(XHREF, "#" + sl["bid"])

    # --- 제목 영역 + 겹침 방지를 위한 오선 간 간격 조정 ------------------------
    shift = 0.0
    header_h = 0.0
    if page.header and rmeasures:
        uri, w, h = _png_data_uri(page.header)
        s = rmeasures[0].interline / geom.interline
        hs = min(s, content_w / w)
        header_h = h * hs
        img = ET.Element(S + "image", {
            "x": f"{(content_w - w * hs) / 2:.1f}", "y": f"{-header_h:.1f}",
            "width": f"{w * hs:.1f}", "height": f"{header_h:.1f}", "preserveAspectRatio": "none",
        })
        img.set(XHREF, uri)
        margin.insert(0, img)

    # 각 오선(가사 포함)이 다음 오선의 코드·음표와 겹치지 않도록 아래 오선들을 내림
    il = rmeasures[0].interline if rmeasures else 180.0
    prev_bottom = None
    for si, sys_el in enumerate(systems):
        top, bottom = _y_extent(sys_el)  # 가사 오버레이(중첩 svg)는 제외된 범위
        own_bottom = max(bottom, lyric_bottom.get(si, bottom))
        if prev_bottom is not None:
            need = prev_bottom + 3.5 * il - (top + shift)
            if need > 0:
                shift += need
        if shift:
            sys_el.set("transform", f"translate(0, {shift:.1f})")
        prev_bottom = own_bottom + shift

    last_bottom = prev_bottom if prev_bottom is not None else 0.0
    total_h = header_h + last_bottom + my + 300
    # 제목이 들어갈 자리만큼 전체를 아래로
    margin.set("transform", f"translate({mx}, {my + header_h})")
    inner.set("viewBox", f"0 0 {vb[2]} {total_h:.0f}")
    root.set("viewBox", f"0 0 {vb[2] / 10:.0f} {total_h / 10:.0f}")
    root.set("width", f"{vb[2] / 10:.0f}px")
    root.set("height", f"{total_h / 10:.0f}px")
    return ET.tostring(root, encoding="unicode")
