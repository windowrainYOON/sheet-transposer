"""인식된 MusicXML에 코드를 넣고, 키를 감지하고, 조를 옮깁니다."""
import copy
from fractions import Fraction
from typing import List, Optional, Tuple

import re

from music21 import common, converter, dynamics, expressions, harmony, interval, key, meter, metadata, stream

from chord_transposer import ParsedChord, make_chord_symbol


def load_score(mxl_path: str, chords) -> stream.Score:
    score = converter.parse(mxl_path)
    # 제목·파트명은 원본 이미지의 제목 영역을 그대로 쓰므로 비움 (파일명 "page-1" 등이 찍히는 것 방지)
    score.metadata = metadata.Metadata()
    for p in score.parts:
        p.partName = None
        p.partAbbreviation = None
        for inst in p.recurse().getElementsByClass("Instrument"):
            inst.partName = None
            inst.instrumentName = None
    for cs in list(score.recurse().getElementsByClass(harmony.ChordSymbol)):
        cs.activeSite.remove(cs)
    # 리드시트에는 거의 없는데 OMR이 가사·잡티를 오인해 자주 만드는 기호 제거
    # (셈여림, 악센트·스타카토 등 주법, 페르마타, 텍스트 지시어)
    for el in list(score.recurse().getElementsByClass(
            (dynamics.Dynamic, expressions.Fermata, expressions.TextExpression))):
        if el.activeSite is not None:
            el.activeSite.remove(el)
    for n in score.recurse().notes:
        n.articulations = []
        n.expressions = [e for e in n.expressions if not isinstance(e, expressions.Fermata)]

    measures = measure_list(score)
    for c in chords:
        if c.measure >= len(measures):
            continue
        cs = make_chord_symbol(ParsedChord(root=c.root, quality=c.quality, bass=c.bass))
        measures[c.measure].insert(common.opFrac(Fraction(c.offset)), cs)
    return score


# --- 원래 키 판단 보조 --------------------------------------------------------


def _chord_class(quality: str) -> str:
    q = quality
    if "dim" in q or "°" in q or "ø" in q or "m7(b5)" in q or "m7b5" in q:
        return "dim"
    if q.startswith("m") and not q.startswith("maj"):
        return "min"
    return "maj"


def _pc(name: str) -> int:
    from music21 import pitch

    from chord_transposer import to_m21

    return pitch.Pitch(to_m21(name)).pitchClass


def measure_list(score: stream.Score) -> List[stream.Measure]:
    return list(score.parts[0].getElementsByClass(stream.Measure)) if score.parts else []


def detect_key(score: stream.Score, chords) -> Tuple[key.Key, Optional[str]]:
    """
    원래 키를 판단합니다. 반환: (키, 안내 문구 또는 None)

    리드시트를 쓰는 사람은 '코드 기준 키'로 생각하므로, 첫 코드와 마지막 코드가 같은 화음이고
    그 화음이 조표와 어울리면(I·IV·V 또는 vi·ii·iii) 그 화음을 으뜸화음으로 봅니다.
    (예: 조표는 샵 5개(B장조)지만 E로 시작해 E로 끝나는 곡 -> E장조)
    """
    from chord_transposer import to_m21

    ks = score.recurse().getElementsByClass(key.KeySignature).first()
    if ks is None:
        k = score.analyze("key")
        return key.Key(k.tonic.name, k.mode), None
    major = ks.asKey("major")
    minor = ks.asKey("minor")

    ordered = sorted(chords, key=lambda c: (c.measure, Fraction(c.offset)))
    if not ordered:
        try:
            analyzed = score.analyze("key")
            if analyzed.mode == "minor" and analyzed.sharps == ks.sharps:
                return minor, None
        except Exception:
            pass
        return major, None

    first, last = ordered[0], ordered[-1]
    if _pc(first.root) == _pc(last.root):
        root, cls = last.root, _chord_class(last.quality)
        deg = (_pc(root) - major.tonic.pitchClass) % 12
        found = None
        if cls == "maj" and deg in (0, 5, 7):
            found = key.Key(to_m21(root), "major")
        elif cls == "min" and deg in (9, 2, 4):
            found = key.Key(to_m21(root), "minor")
        if found is not None:
            note = None
            if found.sharps != ks.sharps:
                sig = major.tonic.name.replace("-", "b")
                note = (
                    f"악보의 조표는 {sig}장조이지만, 코드 진행(시작과 끝이 {root}{'m' if cls == 'min' else ''})을 "
                    "기준으로 원래 키를 정했습니다."
                )
            return found, note

    def is_tonic_minor(c) -> bool:
        return _pc(c.root) == minor.tonic.pitchClass and _chord_class(c.quality) == "min"

    # 곡은 보통 으뜸화음으로 끝나므로 마지막 코드를 우선
    if is_tonic_minor(last):
        return minor, None
    if _pc(last.root) == major.tonic.pitchClass:
        return major, None
    if is_tonic_minor(first):
        return minor, None
    return major, None


def transpose(score: stream.Score, itv: interval.Interval) -> stream.Score:
    if itv.semitones == 0 and itv.name == "P1":
        out = copy.deepcopy(score)
    else:
        # 음표·조표·코드 기호(ChordSymbol)가 함께 이조됨
        out = score.transpose(itv)
    # 이조 후 코드 근음/베이스에 붙은 제자리표(♮) 제거: F -> G 가 'G♮'로 표시되는 문제
    for cs in out.recurse().getElementsByClass(harmony.ChordSymbol):
        for p in (cs.root(), cs.bass()):
            if p is not None and p.accidental is not None and p.accidental.alter == 0:
                p.accidental = None
    # OMR이 MusicXML로 표현할 수 없는 길이를 만든 경우 쪼개서 내보내기 실패 방지
    for el in list(out.recurse().notesAndRests):
        if el.duration.type == "complex" and not isinstance(el, harmony.ChordSymbol):
            el.splitAtDurations()
    return out


def bad_measures(score: stream.Score) -> List[int]:
    """박자 합이 박자표와 맞지 않는 마디(인식 오류 가능성) 순번 목록"""
    ts = score.recurse().getElementsByClass(meter.TimeSignature).first()
    bar = ts.barDuration.quarterLength if ts else 4.0
    ms = measure_list(score)
    out = []
    for i, m in enumerate(ms):
        voices = list(m.voices) or [m]
        lengths = [
            sum(n.quarterLength for n in v.notesAndRests if not isinstance(n, harmony.ChordSymbol))
            for v in voices
        ]
        length = max(lengths) if lengths else 0
        if abs(length - bar) < 1e-6:
            continue
        # 첫 마디(못갖춘마디)·마지막 마디는 짧아도 정상
        if length < bar and (i == 0 or i == len(ms) - 1):
            continue
        out.append(i)
    return out


def join_pages(scores: List[stream.Score]) -> stream.Score:
    """여러 페이지 악보를 하나의 MusicXML로 합칩니다. (다운로드용)"""
    if len(scores) == 1:
        return scores[0]
    out = copy.deepcopy(scores[0])
    part = out.parts[0]
    number = len(measure_list(out))
    for s in scores[1:]:
        for m in measure_list(s):
            m2 = copy.deepcopy(m)
            number += 1
            m2.number = number
            part.append(m2)
    return out


def to_musicxml(score: stream.Score) -> str:
    from music21.musicxml.m21ToXml import GeneralObjectExporter

    xml = GeneralObjectExporter(score).parse().decode("utf-8")
    # 파트 이름("Voice" 등)이 오선 앞에 찍히지 않도록 비움
    xml = re.sub(r"<part-name>[^<]*</part-name>", '<part-name print-object="no"></part-name>', xml)
    xml = re.sub(r"<part-abbreviation>[^<]*</part-abbreviation>", "", xml)
    xml = re.sub(r"<(root|bass)-alter>0</(root|bass)-alter>", "", xml)
    return xml
