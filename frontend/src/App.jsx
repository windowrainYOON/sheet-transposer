import { useEffect, useMemo, useRef, useState } from 'react';
import './App.css';

const API_URL = import.meta.env.VITE_API_URL ?? 'http://localhost:8000';

const DIRECTIONS = [
  { value: 'auto', label: '가까운 쪽' },
  { value: 'up', label: '위로' },
  { value: 'down', label: '아래로' },
];

// 화면 표시용: b/# -> ♭/♯
const pretty = (s) => (s ?? '').replace(/b/g, '♭').replace(/#/g, '♯');

async function apiError(res) {
  const body = await res.json().catch(() => null);
  const detail = body?.detail;
  if (typeof detail === 'string') return detail;
  if (detail) return JSON.stringify(detail);
  return `요청 실패 (HTTP ${res.status})`;
}

function networkMessage(err) {
  // fetch 자체가 실패(TypeError) = 서버가 꺼져 있거나 연결이 끊김
  return err instanceof TypeError
    ? '서버에 연결할 수 없습니다. Sheet Transposer 앱이 실행 중인지 확인하세요.'
    : err.message;
}

function useElapsed(running) {
  const [sec, setSec] = useState(0);
  useEffect(() => {
    if (!running) return undefined;
    setSec(0);
    const t = setInterval(() => setSec((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [running]);
  return sec;
}

export default function App() {
  const [job, setJob] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState('');

  const [source, setSource] = useState(null); // { tonic, mode }
  const [target, setTarget] = useState(null);
  const [direction, setDirection] = useState('auto');
  const [highlight, setHighlight] = useState(false);

  const [result, setResult] = useState(null);
  const [rendering, setRendering] = useState(false);
  const fileInput = useRef(null);
  const renderSeq = useRef(0);
  const elapsed = useElapsed(analyzing);

  const keyOptions = useMemo(() => {
    if (!job || !source) return [];
    return job.key_options[source.mode];
  }, [job, source]);

  const openJob = (data) => {
    setJob(data);
    setSource({ tonic: data.key.tonic, mode: data.key.mode });
    setTarget(data.key.tonic);
    setDirection('auto');
    // 새로고침해도 분석 결과를 다시 열 수 있도록 주소에 기록
    window.history.replaceState(null, '', `?job=${data.job_id}`);
  };

  // 주소에 ?job=... 이 있으면 이전 분석 결과를 다시 엶 (+ 선택 키: &target=)
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const id = params.get('job');
    if (!id) return;
    fetch(`${API_URL}/api/jobs/${encodeURIComponent(id)}`)
      .then(async (res) => {
        if (!res.ok) throw new Error(await apiError(res));
        return res.json();
      })
      .then((data) => {
        openJob(data);
        if (params.get('target')) setTarget(params.get('target'));
      })
      .catch((err) => {
        setError(networkMessage(err));
        window.history.replaceState(null, '', window.location.pathname);
      });
  }, []);

  const upload = async (file) => {
    if (!file) return;
    setError('');
    setJob(null);
    setResult(null);
    setAnalyzing(true);
    const form = new FormData();
    form.append('file', file);
    try {
      const res = await fetch(`${API_URL}/api/analyze`, { method: 'POST', body: form });
      if (!res.ok) throw new Error(await apiError(res));
      openJob(await res.json());
    } catch (err) {
      setError(networkMessage(err));
    } finally {
      setAnalyzing(false);
      if (fileInput.current) fileInput.current.value = '';
    }
  };

  const query = useMemo(() => {
    if (!job || !source || !target) return null;
    const p = new URLSearchParams({
      target,
      direction,
      source: source.tonic,
      mode: source.mode,
    });
    return p.toString();
  }, [job, source, target, direction]);

  useEffect(() => {
    if (!query) return;
    const seq = ++renderSeq.current;
    setRendering(true);
    setError('');
    fetch(`${API_URL}/api/jobs/${job.job_id}/render?${query}&highlight=${highlight ? 1 : 0}`)
      .then(async (res) => {
        if (!res.ok) throw new Error(await apiError(res));
        return res.json();
      })
      .then((data) => {
        if (seq !== renderSeq.current) return; // 더 최근 요청이 있으면 무시
        setResult((prev) => {
          prev?.pages.forEach((p) => URL.revokeObjectURL(p.url));
          return {
            ...data,
            pages: data.pages.map((p) => ({
              ...p,
              url: URL.createObjectURL(new Blob([p.svg], { type: 'image/svg+xml' })),
            })),
          };
        });
      })
      .catch((err) => seq === renderSeq.current && setError(networkMessage(err)))
      .finally(() => seq === renderSeq.current && setRendering(false));
  }, [query, highlight, job]);

  const changeSourceKey = (value) => {
    const [tonic, mode] = value.split('|');
    setSource({ tonic, mode });
    // 장/단조가 바뀌면 목표 키 목록이 달라지므로 원래 키로 초기화
    setTarget(tonic);
  };

  const suspectCount = result?.pages.reduce((n, p) => n + p.suspect_measures.length, 0) ?? 0;
  const suspectText =
    result?.pages.length > 1
      ? result.pages
          .map((p, i) => (p.suspect_measures.length ? `${i + 1}쪽: ${p.suspect_measures.join(', ')}` : null))
          .filter(Boolean)
          .join(' / ')
      : result?.pages[0]?.suspect_measures.join(', ') + '번';
  const isOriginal = source && target === source.tonic;

  return (
    <div className="app">
      <header className="toolbar no-print">
        <div className="brand">
          <span className="logo">♪</span>
          <h1>Sheet Transposer</h1>
        </div>
        <label className="btn primary">
          {job ? '다른 악보 열기' : '악보 열기'}
          <input
            ref={fileInput}
            type="file"
            accept="image/png,image/jpeg,application/pdf,.png,.jpg,.jpeg,.pdf"
            onChange={(e) => upload(e.target.files[0])}
            disabled={analyzing}
            hidden
          />
        </label>
      </header>

      {error && <div className="error no-print">{error}</div>}

      {!job && !analyzing && (
        <div
          className="dropzone no-print"
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            upload(e.dataTransfer.files[0]);
          }}
          onClick={() => fileInput.current?.click()}
        >
          <p className="big">악보 이미지(PNG·JPG)나 PDF를 끌어다 놓거나 클릭해서 선택하세요</p>
          <p className="muted">음표·코드를 인식하고, 가사는 원본 그대로 옮겨 원하는 키로 바꿔 드립니다.</p>
        </div>
      )}

      {analyzing && (
        <div className="status no-print">
          <div className="spinner" />
          <p>악보를 분석하고 있습니다… {elapsed}초</p>
          <p className="muted">한 페이지에 보통 20~40초 걸립니다.</p>
        </div>
      )}

      {job && source && (
        <section className="controls no-print">
          <div className="row">
            <span className="label">원래 키</span>
            <select
              value={`${source.tonic}|${source.mode}`}
              onChange={(e) => changeSourceKey(e.target.value)}
              title="자동 감지가 틀렸다면 직접 고르세요"
            >
              {['major', 'minor'].flatMap((mode) =>
                job.key_options[mode].map((k) => (
                  <option key={`${k.value}|${mode}`} value={`${k.value}|${mode}`}>
                    {pretty(k.label)} {mode === 'major' ? '장조' : '단조'}
                    {k.value === job.key.tonic && mode === job.key.mode ? ' (감지됨)' : ''}
                  </option>
                ))
              )}
            </select>
            <span className="muted small">
              {job.filename} · {job.pages}페이지 · 코드 {job.chords}개 인식 · {job.seconds}초
            </span>
          </div>

          <div className="row">
            <span className="label">바꿀 키</span>
            <div className="keys">
              {keyOptions.map((k) => (
                <button
                  key={k.value}
                  className={`key ${target === k.value ? 'selected' : ''} ${
                    source.tonic === k.value ? 'original' : ''
                  }`}
                  onClick={() => setTarget(k.value)}
                >
                  {pretty(k.label)}
                </button>
              ))}
            </div>
          </div>

          <div className="row">
            <span className="label">방향</span>
            <div className="segmented">
              {DIRECTIONS.map((d) => (
                <button
                  key={d.value}
                  className={direction === d.value ? 'selected' : ''}
                  onClick={() => setDirection(d.value)}
                  disabled={isOriginal}
                >
                  {d.label}
                </button>
              ))}
            </div>
            {result && (
              <span className="interval">
                {pretty(result.source_key.label)} → <strong>{pretty(result.target_key.label)}</strong>
                <span className="muted"> · {result.interval}</span>
              </span>
            )}
          </div>

          <div className="row">
            <label className="check">
              <input type="checkbox" checked={highlight} onChange={(e) => setHighlight(e.target.checked)} />
              인식이 의심되는 마디 표시
            </label>
            <div className="spacer" />
            <a
              className={`btn ${!query ? 'disabled' : ''}`}
              href={query ? `${API_URL}/api/jobs/${job.job_id}/musicxml?${query}` : undefined}
            >
              MusicXML 저장
            </a>
            <button className="btn" onClick={() => window.print()} disabled={!result}>
              인쇄 / PDF
            </button>
          </div>

          {job.notes?.map((n) => (
            <p key={n} className="notice info">
              {n} 틀렸다면 위의 ‘원래 키’에서 직접 고르세요.
            </p>
          ))}

          {suspectCount > 0 && (
            <p className="notice">
              박자가 맞지 않는 마디 {suspectCount}개 ({suspectText})가 있습니다. 음표 인식이 틀렸을 수
              있으니 원본과 비교해 보세요. 정확히 고치려면 MusicXML로 저장해 MuseScore에서 수정할 수 있습니다.
            </p>
          )}
        </section>
      )}

      {result && (
        <main className={`pages ${rendering ? 'dim' : ''}`}>
          {result.pages.map((p, i) => (
            <img key={p.url} className="page" src={p.url} alt={`${i + 1}페이지`} />
          ))}
        </main>
      )}
    </div>
  );
}
