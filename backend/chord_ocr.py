"""
macOS Vision 프레임워크로 악보 이미지에서 코드 기호를 읽습니다. (추가 다운로드 불필요)

오선 위 코드 영역만 대상으로 하고, 음표 등 악보 기호는 미리 지운 이미지를 사용해
코드 글자가 높은 음표와 겹쳐 잘못 읽히는 것을 막습니다.
"""
import re
from dataclasses import dataclass
from typing import List

from chord_transposer import ParsedChord, split_chords

# 오선 첫 줄 위로 이 만큼(오선 간격 배수)이 코드 영역
CHORD_BAND_ABOVE = 7.0
CHORD_BAND_BELOW = 0.5


@dataclass
class OcrChord:
    chord: ParsedChord
    x: float  # 코드 글자 왼쪽 끝 (원본 이미지 px)
    y: float  # 글자 아래쪽 끝
    system: int


def _recognize(image_path: str, width: int, height: int):
    """Vision 문자 인식 -> [(문자열, 후보객체)]; 좌표 변환은 호출측에서."""
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(image_path)
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    req.setRecognitionLanguages_(["en-US"])
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f"Vision 문자 인식 실패: {err}")

    def to_px(rect):
        # Vision 좌표: 0~1 정규화, 원점 좌하단
        x = rect.origin.x * width
        y_bottom = (1 - rect.origin.y) * height
        w = rect.size.width * width
        h = rect.size.height * height
        return x, y_bottom - h, w, h

    results = []
    for obs in req.results() or []:
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        cand = cands[0]

        def box_for(start, length, cand=cand):
            rect_obs, _ = cand.boundingBoxForRange_error_((start, length), None)
            return to_px(rect_obs.boundingBox()) if rect_obs is not None else None

        results.append((str(cand.string()), to_px(obs.boundingBox()), box_for))
    return results


def _chords_in_text(text, line_box, box_for, system_idx, y_offset):
    out = []
    lx, ly, lw, lh = line_box
    pos = 0
    for token in text.split():
        start = text.index(token, pos)
        pos = start + len(token)
        # 반복 표기 꼬리표 제거: "CM7(x2)" -> "CM7"
        core = re.sub(r"\((?:x|X|×)\d+\)$", "", token)
        # 괄호로 감싼 대체 코드: "(F#)"
        if core.startswith("(") and core.endswith(")") and len(core) > 2:
            core_offset = 1
            core = core[1:-1]
        else:
            core_offset = 0
        parts = split_chords(core)
        if not parts:
            continue
        # Vision은 띄어쓰기 단위로만 위치를 주므로, 붙어 읽힌 코드들(예: 'F#m7(b5)B7')은
        # 단어 상자 안에서 글자 수 비율로 위치를 나눔
        wb = box_for(start, len(token))
        if not wb or wb[2] <= 0:
            wb = line_box
        for s_idx, e_idx, chord in parts:
            x = wb[0] + wb[2] * (s_idx + core_offset) / max(len(token), 1)
            out.append(OcrChord(chord=chord, x=x, y=wb[1] + wb[3] + y_offset, system=system_idx))
    return out


def read_chords(masked_image_path: str, original_image_path: str, geom, work_dir: str) -> List[OcrChord]:
    """
    오선마다 위쪽 코드 영역 띠만 잘라 인식합니다. (페이지 전체보다 누락이 적음)
    음표를 지운 이미지와 원본 이미지를 모두 읽어 합칩니다:
    - 지운 이미지: 높은 음표와 붙은 코드도 깨끗하게 읽힘
    - 원본 이미지: 빔 영역과 겹쳐 함께 지워진 코드 보완
    """
    import os

    from PIL import Image

    il = geom.interline
    images = {"masked": Image.open(masked_image_path), "original": Image.open(original_image_path)}
    result: List[OcrChord] = []
    for s in geom.systems:
        y0 = max(int(s.top - CHORD_BAND_ABOVE * il), 0)
        y1 = min(int(s.top + CHORD_BAND_BELOW * il), geom.height)
        found = {}
        for name, img in images.items():
            crop_path = os.path.join(work_dir, f"chordband-{name}-{s.index}.png")
            img.crop((0, y0, geom.width, y1)).save(crop_path)
            chords = []
            for text, box, box_for in _recognize(crop_path, geom.width, y1 - y0):
                chords += _chords_in_text(text, box, box_for, s.index, y0)
            found[name] = chords
            os.remove(crop_path)
        merged = list(found["masked"])
        for c in found["original"]:
            if all(abs(c.x - m.x) > 0.8 * il for m in merged):
                merged.append(c)
        result += merged
    return result
