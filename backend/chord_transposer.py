"""코드 기호 해석, 키 목록, 원래 키 -> 목표 키 음정 계산."""
import re
from dataclasses import dataclass
from typing import List, Optional

from music21 import harmony, interval, key, pitch

ACC = r"(?:#|b|♯|♭)"
# 퀄리티 부분: m, maj7, sus4, (b5), add9, b9, #11, ø, ° ...
# 괄호 안은 텐션/추가음 표기만 허용: (add2) (b5) (#11) (sus4) (9,13) (omit3) ...
PAREN = r"\((?:add|sus|maj|omit|no|M|" + ACC + r"|\d|,)+\)"
QUALITY_TOKEN = r"(?:maj|min|dim|aug|sus|add|alt|m|M|°|ø|\+|\d+|" + PAREN + "|" + ACC + r"(?=\d))"
CHORD_RE = re.compile(
    r"(?P<root>[A-G])(?P<acc>" + ACC + r"?)(?P<quality>" + QUALITY_TOKEN + r"*)"
    r"(?:/(?P<bass>[A-G])(?P<bacc>" + ACC + r"?))?"
)


@dataclass
class ParsedChord:
    root: str  # 'F#'
    quality: str  # 'm7(b5)'
    bass: Optional[str]  # 'A' 또는 None

    @property
    def text(self) -> str:
        return self.root + self.quality + (f"/{self.bass}" if self.bass else "")


def _acc(s: str) -> str:
    return {"♯": "#", "♭": "b"}.get(s, s)


def split_chords(token: str) -> Optional[List[tuple]]:
    """
    공백 없는 토큰을 코드들로 분해합니다. (예: 'F#m7(b5)B7' -> 두 코드)
    토큰 전체가 코드로만 이루어지지 않으면(가사·잡음) None.
    반환: [(시작 인덱스, 끝 인덱스, ParsedChord), ...]
    """
    out, pos = [], 0
    while pos < len(token):
        m = CHORD_RE.match(token, pos)
        if not m or m.end() == pos:
            return None
        bass = m.group("bass")
        out.append((
            m.start(),
            m.end(),
            ParsedChord(
                root=m.group("root") + _acc(m.group("acc")),
                quality=m.group("quality").replace("♭", "b").replace("♯", "#"),
                bass=(bass + _acc(m.group("bacc"))) if bass else None,
            ),
        ))
        pos = m.end()
    return out or None


def _kind_for(quality: str) -> str:
    """퀄리티 문자열 -> MusicXML <kind> (화음 구성음 계산용; 표시는 원문 그대로 유지)"""
    q = quality
    table = [
        (("m7(b5)", "m7b5", "ø", "ø7"), "half-diminished"),
        (("dim7", "°7"), "diminished-seventh"),
        (("dim", "°"), "diminished"),
        (("aug", "+"), "augmented"),
        (("maj7", "M7", "maj9", "M9"), "major-seventh"),
        (("mM7", "m(maj7)"), "major-minor"),
        (("m7", "min7", "m9", "m11"), "minor-seventh"),
        (("m6",), "minor-sixth"),
        (("sus2",), "suspended-second"),
        (("sus4", "sus", "7sus4"), "suspended-fourth"),
        (("6",), "major-sixth"),
        (("9",), "dominant-ninth"),
        (("7", "7(b9)", "7(#9)", "13", "11"), "dominant"),
    ]
    for keys_, kind in table:
        if q in keys_:
            return kind
    if q.startswith("m") and not q.startswith("maj"):
        return "minor"
    if q.startswith("7"):
        return "dominant"
    return "major"


def make_chord_symbol(c: ParsedChord) -> harmony.ChordSymbol:
    root = pitch.Pitch(to_m21(c.root))
    bass = pitch.Pitch(to_m21(c.bass)) if c.bass else None
    cs = harmony.ChordSymbol(root=root, bass=bass, kind=_kind_for(c.quality))
    # 악보에 표시되는 퀄리티 텍스트는 원본 그대로 (예: "(add2)", "m7(b5)")
    cs.chordKindStr = c.quality
    return cs


# --- 키 선택 ---------------------------------------------------------------

# 실제 악보에서 흔히 쓰는 철자 (예: A# 대신 Bb)
MAJOR_TONICS = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MINOR_TONICS = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]


def to_m21(name: str) -> str:
    """'Bb' -> 'B-' (첫 글자는 음이름이므로 그대로)"""
    return name[0] + name[1:].replace("b", "-")


def from_m21(name: str) -> str:
    return name.replace("-", "b")


def key_label(tonic: str, mode: str) -> str:
    return from_m21(tonic) + ("m" if mode == "minor" else "")


def key_options(mode: str) -> List[dict]:
    tonics = MINOR_TONICS if mode == "minor" else MAJOR_TONICS
    return [{"value": t, "label": t + ("m" if mode == "minor" else "")} for t in tonics]


def interval_for_target(source: key.Key, target_tonic: str, direction: str = "auto") -> interval.Interval:
    """
    원래 키의 으뜸음 -> 목표 으뜸음 음정을 철자까지 정확히 계산합니다.
    (예: A -> F 아래로 = 장3도 아래, G -> A 위로 = 장2도)
    direction: 'auto'(가까운 쪽, 동률이면 위) / 'up' / 'down'
    """
    start = pitch.Pitch(source.tonic.name)
    start.octave = 4
    candidates = []
    for octave in (3, 4, 5):
        end = pitch.Pitch(to_m21(target_tonic))
        end.octave = octave
        itv = interval.Interval(noteStart=start, noteEnd=end)
        if -12 < itv.semitones < 12:
            candidates.append(itv)
    if direction == "up":
        ups = [c for c in candidates if c.semitones >= 0]
        return min(ups, key=lambda c: c.semitones)
    if direction == "down":
        downs = [c for c in candidates if c.semitones <= 0]
        return max(downs, key=lambda c: c.semitones)
    return min(candidates, key=lambda c: (abs(c.semitones), -c.semitones))


if __name__ == "__main__":
    for tok in ["G(add2)", "C/G", "F#m7(b5)B7", "Am7", "G(add2)/B", "Ebmaj7", "Gsus4", "foioero", "A", "B♭", "Bbm"]:
        r = split_chords(tok)
        print(tok, "->", [c.text for _, _, c in r] if r else None)
    for src, tgt, d in [("G", "A", "auto"), ("A", "F", "auto"), ("A", "F", "up"), ("C", "F#", "auto"),
                        ("E-", "D", "auto"), ("G", "G", "auto"), ("G", "G", "up"), ("G", "G", "down")]:
        print(src, "->", tgt, d, interval_for_target(key.Key(src), tgt, d).directedName)
