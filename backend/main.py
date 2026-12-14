"""
Lead Sheet Transposer API

1) POST /api/analyze            악보(이미지/PDF) 업로드 -> 분석(음표·코드·가사 위치), 원래 키 감지
2) GET  /api/jobs/{id}/render   목표 키로 옮긴 악보 SVG (페이지별)
3) GET  /api/jobs/{id}/musicxml 목표 키로 옮긴 MusicXML 다운로드 (MuseScore 등에서 수정용)
"""
import logging
import os
import shutil
import threading
import time
import uuid
from typing import Dict, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from music21 import key

import analysis
import audiveris
import pages as pages_mod
import renderer
import score_builder
from chord_transposer import MAJOR_TONICS, MINOR_TONICS, interval_for_target, key_label, key_options, to_m21

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

JOBS_DIR = os.environ.get(
    "SHEET_TRANSPOSER_JOBS", os.path.expanduser("~/Library/Caches/SheetTransposer/jobs")
)
JOB_TTL_SEC = 7 * 24 * 3600

app = FastAPI(title="Lead Sheet Transposer")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class Job:
    def __init__(self, job_id: str, meta: dict, results):
        self.id = job_id
        self.meta = meta
        self.results = results
        self.geoms = [audiveris.parse_omr(r.omr) for r in results]
        self.scores = [score_builder.load_score(r.mxl, r.chords) for r in results]
        self.lock = threading.Lock()


_jobs: Dict[str, Job] = {}


def _cleanup_old_jobs() -> None:
    os.makedirs(JOBS_DIR, exist_ok=True)
    now = time.time()
    for name in os.listdir(JOBS_DIR):
        path = os.path.join(JOBS_DIR, name)
        if os.path.isdir(path) and now - os.path.getmtime(path) > JOB_TTL_SEC:
            shutil.rmtree(path, ignore_errors=True)


_cleanup_old_jobs()


def _get_job(job_id: str) -> Job:
    if job_id in _jobs:
        return _jobs[job_id]
    work_dir = os.path.join(JOBS_DIR, os.path.basename(job_id))
    if not os.path.exists(os.path.join(work_dir, "job.json")):
        raise HTTPException(status_code=404, detail="분석 결과를 찾을 수 없습니다. 악보를 다시 올려 주세요.")
    meta, results = analysis.load_results(work_dir)
    job = Job(job_id, meta, results)
    _jobs[job_id] = job
    return job


def _key_info(k: key.Key) -> dict:
    return {"tonic": k.tonic.name.replace("-", "b"), "mode": k.mode, "label": key_label(k.tonic.name, k.mode)}


def _source_key(job: Job, source: Optional[str], mode: Optional[str]) -> key.Key:
    if source:
        m = mode if mode in ("major", "minor") else job.meta["key"]["mode"]
        valid = MINOR_TONICS if m == "minor" else MAJOR_TONICS
        if source not in valid and source not in MAJOR_TONICS + MINOR_TONICS:
            raise HTTPException(status_code=400, detail=f"알 수 없는 키: {source}")
        return key.Key(to_m21(source), m)
    k = job.meta["key"]
    return key.Key(to_m21(k["tonic"]), k["mode"])


@app.post("/api/analyze")
def analyze(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in pages_mod.SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="PNG, JPEG 또는 PDF 파일만 업로드할 수 있습니다.")

    job_id = uuid.uuid4().hex
    work_dir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(work_dir)
    src = os.path.join(work_dir, f"source{ext}")
    with open(src, "wb") as f:
        shutil.copyfileobj(file.file, f)

    started = time.time()
    try:
        page_paths = pages_mod.load_pages(src, work_dir)
        results = [analysis.analyze_page(p, work_dir, i) for i, p in enumerate(page_paths, start=1)]
    except (pages_mod.PageLoadError, audiveris.AudiverisError) as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.exception("analyze failed")
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"악보 분석 중 오류가 발생했습니다: {e}")

    first_score = score_builder.load_score(results[0].mxl, results[0].chords)
    all_chords = [c for r in results for c in r.chords]
    detected, key_note = score_builder.detect_key(first_score, all_chords)
    meta = {
        "filename": os.path.basename(file.filename or ""),
        "key": _key_info(detected),
        "notes": [key_note] if key_note else [],
        "seconds": round(time.time() - started, 1),
    }
    analysis.save_results(work_dir, results, meta)
    job = Job(job_id, meta, results)
    _jobs[job_id] = job
    return _job_summary(job)


def _job_summary(job: Job) -> dict:
    return {
        "job_id": job.id,
        "filename": job.meta.get("filename"),
        "seconds": job.meta.get("seconds"),
        "key": job.meta["key"],
        "pages": len(job.results),
        "chords": sum(len(r.chords) for r in job.results),
        "notes": job.meta.get("notes", []),
        "key_options": {"major": key_options("major"), "minor": key_options("minor")},
    }


@app.get("/api/jobs/{job_id}")
def job_info(job_id: str):
    return _job_summary(_get_job(job_id))


def _transposed(job: Job, target: str, direction: str, source: Optional[str], mode: Optional[str]):
    src_key = _source_key(job, source, mode)
    valid = MINOR_TONICS if src_key.mode == "minor" else MAJOR_TONICS
    if target not in valid + MAJOR_TONICS + MINOR_TONICS:
        raise HTTPException(status_code=400, detail=f"알 수 없는 키: {target}")
    itv = interval_for_target(src_key, target, direction)
    with job.lock:
        scores = [score_builder.transpose(s, itv) for s in job.scores]
    return src_key, itv, scores


def _interval_text(itv) -> str:
    if itv.semitones == 0:
        return "원래 키"
    names = {"P": "완전", "M": "장", "m": "단", "A": "증", "d": "감"}
    spec = names.get(itv.diatonic.specifierAbbreviation, "")
    return f"{spec}{abs(itv.generic.directed)}도 {'위' if itv.semitones > 0 else '아래'} ({abs(itv.semitones)}반음)"


@app.get("/api/jobs/{job_id}/render")
def render(
    job_id: str,
    target: str = Query(..., description="목표 키 으뜸음 (예: A, Bb, F#)"),
    direction: str = Query("auto", pattern="^(auto|up|down)$"),
    source: Optional[str] = Query(None, description="원래 키 수동 지정 (감지가 틀렸을 때)"),
    mode: Optional[str] = Query(None, pattern="^(major|minor)$"),
    highlight: bool = Query(False, description="박자 오류 의심 마디 표시"),
):
    job = _get_job(job_id)
    src_key, itv, scores = _transposed(job, target, direction, source, mode)
    out_pages = []
    for res, geom, score in zip(job.results, job.geoms, scores):
        bad = score_builder.bad_measures(score)
        svg = renderer.render_page(score, res, geom, bad if highlight else [])
        numbers = [score_builder.measure_list(score)[i].number for i in bad]
        out_pages.append({"svg": svg, "suspect_measures": numbers})
    tgt_key = key.Key(to_m21(target), src_key.mode)
    return {
        "source_key": _key_info(src_key),
        "target_key": _key_info(tgt_key),
        "interval": _interval_text(itv),
        "pages": out_pages,
    }


@app.get("/api/jobs/{job_id}/musicxml")
def download_musicxml(
    job_id: str,
    target: str,
    direction: str = Query("auto", pattern="^(auto|up|down)$"),
    source: Optional[str] = None,
    mode: Optional[str] = Query(None, pattern="^(major|minor)$"),
):
    job = _get_job(job_id)
    src_key, itv, scores = _transposed(job, target, direction, source, mode)
    xml = score_builder.to_musicxml(score_builder.join_pages(scores))
    base = os.path.splitext(job.meta.get("filename") or "score")[0]
    label = key_label(to_m21(target), src_key.mode)
    from urllib.parse import quote

    fname = quote(f"{base}_{label}.musicxml")
    return Response(
        content=xml,
        media_type="application/vnd.recordare.musicxml+xml",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )


# 빌드된 프론트엔드(frontend/dist)가 있으면 같은 서버에서 함께 서빙 (macOS 앱 실행용)
# API 라우트보다 뒤에 마운트해야 /api/* 요청이 먼저 처리됨
FRONTEND_DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "frontend", "dist")
if os.path.isdir(FRONTEND_DIST):
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
