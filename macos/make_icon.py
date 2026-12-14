"""Sheet Transposer 앱 아이콘(1024x1024 PNG)을 생성합니다.  사용법: python make_icon.py out.png"""
import sys
from PIL import Image, ImageDraw, ImageFilter

S = 4  # 슈퍼샘플링 배율 (안티앨리어싱)
W = 1024 * S


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def main(out):
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))

    # macOS 아이콘 그리드: 1024 캔버스 안에 824 크기의 둥근 사각형
    margin, radius = 100 * S, 185 * S
    body = (margin, margin, W - margin, W - margin)

    # 그림자
    shadow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (body[0], body[1] + 12 * S, body[2], body[3] + 12 * S), radius, fill=(0, 0, 0, 110))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(18 * S)))

    # 남색 -> 보라 세로 그라디언트 배경
    grad = Image.new("RGBA", (W, W))
    gd = ImageDraw.Draw(grad)
    top, bottom = (58, 63, 196), (131, 56, 190)
    for y in range(W):
        gd.line([(0, y), (W, y)], fill=lerp(top, bottom, y / W) + (255,))
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle(body, radius, fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)

    # 오선 (반투명)
    staff_left, staff_right = 190 * S, 834 * S
    for i in range(5):
        y = (360 + i * 72) * S
        d.line([(staff_left, y), (staff_right, y)], fill=(255, 255, 255, 60), width=7 * S)

    # 빔으로 이어진 8분음표 두 개
    white = (255, 255, 255, 255)

    def head(cx, cy):
        h = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        ImageDraw.Draw(h).ellipse((cx - 78 * S, cy - 56 * S, cx + 78 * S, cy + 56 * S), fill=white)
        return h.rotate(22, center=(cx, cy), resample=Image.BICUBIC)

    n1 = (330 * S, 690 * S)
    n2 = (590 * S, 620 * S)
    for n in (n1, n2):
        img = Image.alpha_composite(img, head(*n))
    d = ImageDraw.Draw(img)
    stem_w = 26 * S
    s1x, s2x = n1[0] + 64 * S, n2[0] + 64 * S
    beam_y1, beam_y2 = 300 * S, 230 * S
    d.rectangle((s1x - stem_w, beam_y1 + 30 * S, s1x, n1[1] - 10 * S), fill=white)
    d.rectangle((s2x - stem_w, beam_y2 + 30 * S, s2x, n2[1] - 10 * S), fill=white)
    beam_h = 64 * S
    d.polygon([(s1x - stem_w, beam_y1), (s2x, beam_y2), (s2x, beam_y2 + beam_h),
               (s1x - stem_w, beam_y1 + beam_h)], fill=white)

    # 조옮김 화살표 (위/아래, 앰버색)
    amber = (255, 196, 61, 255)
    ax = 760 * S
    aw, ah, shaft = 70 * S, 70 * S, 26 * S
    # 위쪽 화살표
    d.polygon([(ax, 430 * S), (ax - aw, 430 * S + ah), (ax + aw, 430 * S + ah)], fill=amber)
    d.rectangle((ax - shaft // 2, 430 * S + ah - 2 * S, ax + shaft // 2, 560 * S), fill=amber)
    # 아래쪽 화살표
    d.rectangle((ax - shaft // 2, 610 * S, ax + shaft // 2, 740 * S - ah + 2 * S), fill=amber)
    d.polygon([(ax, 740 * S), (ax - aw, 740 * S - ah), (ax + aw, 740 * S - ah)], fill=amber)

    img.resize((1024, 1024), Image.LANCZOS).save(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "icon.png")
