"""업로드 파일(이미지/PDF)을 OMR에 적합한 페이지 이미지(그레이스케일 PNG)로 변환합니다."""
import os
from typing import List

from PIL import Image, ImageOps

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
PDF_EXTENSIONS = {".pdf"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS

# Audiveris는 오선 간격이 너무 좁으면(저해상도) 처리를 거부하므로 폭을 이 정도로 맞춤
# (A4 300dpi ≈ 2480px)
MIN_WIDTH = 2000
TARGET_WIDTH = 2400
PDF_DPI = 300
MAX_PAGES = 10


class PageLoadError(Exception):
    pass


def _normalize(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        # 투명 배경은 흰색으로
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    img = img.convert("L")
    if img.width < MIN_WIDTH:
        scale = TARGET_WIDTH / img.width
        img = img.resize((TARGET_WIDTH, round(img.height * scale)), Image.LANCZOS)
    return img


def load_pages(src_path: str, out_dir: str) -> List[str]:
    """원본 파일을 페이지별 PNG로 저장하고 경로 목록을 반환합니다."""
    os.makedirs(out_dir, exist_ok=True)
    ext = os.path.splitext(src_path)[1].lower()
    images: List[Image.Image] = []

    if ext in PDF_EXTENSIONS:
        import pymupdf as fitz

        try:
            doc = fitz.open(src_path)
        except Exception as e:
            raise PageLoadError(f"PDF를 열 수 없습니다: {e}")
        if doc.page_count > MAX_PAGES:
            raise PageLoadError(f"최대 {MAX_PAGES}페이지까지 처리할 수 있습니다.")
        for page in doc:
            pix = page.get_pixmap(dpi=PDF_DPI, colorspace=fitz.csGRAY, alpha=False)
            images.append(Image.frombytes("L", (pix.width, pix.height), pix.samples))
    elif ext in IMAGE_EXTENSIONS:
        try:
            images.append(Image.open(src_path))
        except Exception as e:
            raise PageLoadError(f"이미지를 열 수 없습니다: {e}")
    else:
        raise PageLoadError("PNG, JPEG 또는 PDF 파일만 지원합니다.")

    paths = []
    for i, img in enumerate(images, start=1):
        path = os.path.join(out_dir, f"page-{i}.png")
        _normalize(img).save(path)
        paths.append(path)
    return paths


def upscale(path: str, factor: float) -> None:
    """Audiveris가 해상도 부족으로 거부한 경우 재시도용으로 이미지를 키웁니다."""
    img = Image.open(path)
    img.resize((round(img.width * factor), round(img.height * factor)), Image.LANCZOS).save(path)
