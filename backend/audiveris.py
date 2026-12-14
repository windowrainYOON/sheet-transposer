"""
Audiveris(OMR) 실행 및 결과(.omr 프로젝트)에서 원본 이미지 상의 위치 정보를 추출합니다.

.omr 파일은 zip이며 sheet#N/sheet#N.xml 에 오선·마디·음표의 픽셀 좌표가 들어 있습니다.
이 좌표로 (1) 코드 기호를 마디/박자에 배치하고 (2) 원본 가사를 새 악보의 음표 위치에 맞춥니다.
"""
import glob
import logging
import os
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

AUDIVERIS_BIN = os.environ.get(
    "AUDIVERIS_BIN", "/Applications/Audiveris.app/Contents/MacOS/Audiveris"
)
TIMEOUT_SEC = 600

# 가사/코드 영역에서 지워도 되는(=확실히 악보 기호인) 요소들
MASK_TAGS = {"head", "stem", "beam", "beam-hook", "flag", "ledger", "rest", "alter"}

Box = Tuple[int, int, int, int]  # x, y, w, h


class AudiverisError(Exception):
    pass


@dataclass
class MeasureGeom:
    index: int  # 페이지 내 마디 순번 (MusicXML 마디 순서와 동일)
    system: int
    left: float
    right: float
    # 마디 시작부터의 박자 위치(4분음표 단위) -> 음표/쉼표 묶음의 왼쪽 x
    anchors: Dict[Fraction, float] = field(default_factory=dict)


@dataclass
class SystemGeom:
    index: int
    left: float
    right: float
    top: float  # 첫 번째 오선 y
    bottom: float  # 다섯 번째 오선 y
    measures: List[int] = field(default_factory=list)


@dataclass
class PageGeom:
    width: int
    height: int
    interline: float
    systems: List[SystemGeom]
    measures: List[MeasureGeom]
    mask_boxes: List[Box]


def run_audiveris(image_path: str, out_dir: str) -> Tuple[str, str, str]:
    """Audiveris를 배치 모드로 실행하고 (mxl, omr, 로그) 경로를 반환합니다."""
    if not os.path.exists(AUDIVERIS_BIN):
        raise AudiverisError(
            f"Audiveris를 찾을 수 없습니다: {AUDIVERIS_BIN}\n"
            "https://github.com/Audiveris/audiveris/releases 에서 설치하거나 "
            "AUDIVERIS_BIN 환경변수로 경로를 지정하세요."
        )
    os.makedirs(out_dir, exist_ok=True)
    cmd = [AUDIVERIS_BIN, "-batch", "-export", "-output", out_dir, image_path]
    logger.info("Running Audiveris: %s", " ".join(cmd))
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise AudiverisError("Audiveris 처리 시간이 초과되었습니다.")

    log_path = os.path.join(out_dir, "audiveris.log")
    with open(log_path, "w") as f:
        f.write(result.stdout + result.stderr)

    stem = os.path.splitext(os.path.basename(image_path))[0]
    mxl = os.path.join(out_dir, f"{stem}.mxl")
    omr = os.path.join(out_dir, f"{stem}.omr")
    if not (os.path.exists(mxl) and os.path.exists(omr)):
        return "", "", log_path
    return mxl, omr, log_path


def resolution_too_low(log_path: str) -> bool:
    with open(log_path) as f:
        log = f.read()
    return "too low interline" in log or "resolution is too low" in log


def _bounds(el: ET.Element) -> Optional[Box]:
    b = el.find("bounds")
    if b is None:
        return None
    return int(b.get("x")), int(b.get("y")), int(b.get("w")), int(b.get("h"))


def _time_offset_ql(s: str) -> Fraction:
    # Audiveris의 time-offset은 온음표 단위 분수("3/16") -> 4분음표 단위로 변환
    return Fraction(s) * 4


def parse_omr(omr_path: str) -> PageGeom:
    with zipfile.ZipFile(omr_path) as z:
        names = [n for n in z.namelist() if n.endswith(".xml") and "/" in n]
        if not names:
            raise AudiverisError("OMR 결과에서 악보 정보를 찾을 수 없습니다.")
        root = ET.fromstring(z.read(sorted(names)[0]))

    pic = root.find("picture")
    width, height = int(pic.get("width")), int(pic.get("height"))
    interline = float(root.find("scale/interline").get("main"))

    # id -> 요소 (bounds가 있는 inter만)
    inters: Dict[str, ET.Element] = {}
    mask_boxes: List[Box] = []
    for el in root.iter():
        if el.get("id") is None or el.find("bounds") is None:
            continue
        inters[el.get("id")] = el
        if el.tag in MASK_TAGS:
            mask_boxes.append(_bounds(el))

    systems: List[SystemGeom] = []
    measures: List[MeasureGeom] = []
    for page in root.iter("page"):
        for sys_el in page.findall("system"):
            part = sys_el.find("part")
            staff = part.find("staff") if part is not None else None
            if staff is None:
                continue
            lines = staff.findall("lines/line")
            ys = [sum(float(p.get("y")) for p in ln.findall("point")) / len(ln.findall("point")) for ln in lines]
            sg = SystemGeom(
                index=len(systems),
                left=float(staff.get("left")),
                right=float(staff.get("right")),
                top=min(ys),
                bottom=max(ys),
            )
            stacks = {st.get("id"): st for st in sys_el.findall("stack")}
            for m_el in part.findall("measure"):
                st = stacks.get(m_el.get("id"))
                if st is None:
                    continue
                slot_time = {s.get("id"): _time_offset_ql(s.get("time-offset")) for s in st.findall("slot")}
                mg = MeasureGeom(
                    index=len(measures),
                    system=sg.index,
                    left=float(st.get("left")),
                    right=float(st.get("right")),
                )
                for entry in m_el.findall("voice/slots/entry"):
                    value = entry.find("value")
                    chord = inters.get(value.get("chord")) if value is not None else None
                    t = slot_time.get(entry.find("key").text)
                    if chord is None or t is None or value.get("status") != "BEGIN":
                        continue
                    x = float(_bounds(chord)[0])
                    mg.anchors[t] = min(x, mg.anchors.get(t, x))
                # 같은 줄의 마디는 세로줄을 공유하므로 앞 마디 끝 = 이 마디 시작
                # (Audiveris가 박자표 변경 마디 등에서 시작 위치를 잘못 기록하는 경우 보정)
                if sg.measures:
                    mg.left = measures[sg.measures[-1]].right
                measures.append(mg)
                sg.measures.append(mg.index)
            systems.append(sg)

    return PageGeom(width, height, interline, systems, measures, mask_boxes)


def find_outputs(out_dir: str) -> Tuple[str, str]:
    mxl = glob.glob(os.path.join(out_dir, "*.mxl"))
    omr = glob.glob(os.path.join(out_dir, "*.omr"))
    return (mxl[0] if mxl else ""), (omr[0] if omr else "")
