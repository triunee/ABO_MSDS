"""추출 서버 측정 — 큐를 넣기 전(동기)과 후(Redis 큐 + 워커)를 같은 방법으로 재고 CSV로 남긴다.

  # 1) 코드 폴더마다 한 번씩(옛 커밋과 새 커밋을 각각 git worktree로 받아 둔다)
  python3 scripts/bench_extract.py run --repo <옛 코드> --label before --pdfs <val PDF 폴더> --out <결과 폴더>
  python3 scripts/bench_extract.py run --repo <새 코드> --label after  --pdfs <val PDF 폴더> --out <결과 폴더>
  # 2) 비교표: <결과 폴더>/summary.csv · summary.md
  python3 scripts/bench_extract.py compare --out <결과 폴더>

RunPod에서는 scripts/runpod/bench.sh가 준비부터 비교까지 한 번에 돌린다.

- 서버와 워커를 스스로 켜고 끈다. --repo에 app/worker.py가 있으면 큐 방식, 없으면 동기 방식(serve --preload)으로 본다.
- 큐 방식은 Redis가 켜져 있어야 한다(MSDS_REDIS_URL).
- 문서는 data/splits.csv의 val만 쓴다. PDF 폴더에 val이 아닌 PDF가 있으면 시작하지 않는다.
- DB는 결과 폴더 안의 새 폴더를 쓴다. 실제 DB(data/db)는 건드리지 않는다.
- MSDS_BACKEND=fake로 돌리면 흐름만 시험한다. 결과에 "가짜 모델"이라고 남고, 시간은 성능 수치가 아니다.

재는 것: 모델 준비 시간 · 문서당 추출 시간과 토큰 · GPU 메모리 · 동시 요청 · 추론 중 GET /documents 응답 시간 ·
서버 강제 종료 때 사라진 문서 수 · 워커 강제 종료 뒤 재처리(큐 방식만) · 모델 출력이 전후로 같은지
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
LIBRARIES = ("torch", "transformers", "peft", "bitsandbytes", "accelerate", "fastapi", "uvicorn", "rq", "redis")
TIMEOUT = 1800  # 동기 방식은 앞 문서가 끝나야 응답하므로 넉넉히 둔다
POLL = 0.2      # 큐 방식에서 결과를 확인하는 간격(초). 완료 시간에 이만큼의 오차가 있다
REQUEST_FIELDS = ("label", "backend", "phase", "round", "doc_id", "status", "accept_s", "total_s", "queue_s", "process_s",
                  "inference_s", "input_tokens", "output_tokens", "hit_max_new_tokens", "attempt", "document_id", "raw_sha256")


# ---------------------------------------------------------------- 문서
def val_ids() -> list[str]:
    with open(ROOT / "data" / "splits.csv", encoding="utf-8-sig", newline="") as f:
        return sorted(r["doc_id"] for r in csv.DictReader(f) if r["split"] == "val")


def load_pdfs(folder: Path, allow_missing: bool) -> dict[str, bytes]:
    """doc_id → PDF 내용. val이 아닌 PDF가 있으면 이름을 밝히지 않고 멈춘다(test 문서일 수 있다)."""
    allowed = val_ids()
    found = {p.stem: p for p in folder.iterdir() if p.suffix.lower() == ".pdf" and not p.name.startswith("._")}
    others = len(set(found) - set(allowed))
    if others:
        sys.exit(f"[거부] val이 아닌 PDF가 {others}개 있습니다. val PDF만 따로 담은 폴더를 주세요: {folder}")
    missing = [d for d in allowed if d not in found]
    if missing and not allow_missing:
        sys.exit(f"[거부] val PDF가 없습니다: {', '.join(missing)} (없는 채로 재려면 --allow-missing)")
    if not found:
        sys.exit(f"[거부] PDF가 없습니다: {folder}")
    return {d: found[d].read_bytes() for d in allowed if d in found}


# ---------------------------------------------------------------- HTTP
def get(url: str, timeout: float = 30) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read())


def upload(url: str, doc_id: str, data: bytes) -> tuple[Any, dict]:
    """→ (HTTP 상태 또는 오류 이름, 응답 JSON)"""
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{doc_id}.pdf"\r\n'
            f"Content-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(url + "/extract", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as issue:
        return issue.code, {}
    except (OSError, ValueError) as issue:  # 서버가 죽어 연결이 끊긴 경우 포함
        return type(issue).__name__, {}


def wait_until(check: Callable[[], Any], seconds: float, what: str, processes=(), interval: float = 0.05) -> Any:
    deadline = time.perf_counter() + seconds
    while True:
        try:
            value = check()
            if value:
                return value
        except OSError:
            pass
        if any(p.poll() is not None for p in processes):
            raise RuntimeError(f"{what}: 프로세스가 먼저 끝났습니다. 결과 폴더의 로그를 확인하세요")
        if time.perf_counter() > deadline:
            raise RuntimeError(f"{what}: {seconds:.0f}초 안에 끝나지 않았습니다")
        time.sleep(interval)


# ---------------------------------------------------------------- 서버 · 워커
class Server:
    def __init__(self, repo: Path, out: Path, port: int):
        self.repo, self.out, self.port = repo, out, port
        self.url = f"http://127.0.0.1:{port}"
        self.queued = (repo / "app" / "worker.py").is_file()
        self.data = out / "db"
        self.api: Optional[subprocess.Popen] = None
        self.worker: Optional[subprocess.Popen] = None

    def _spawn(self, name: str, *args: str) -> subprocess.Popen:
        with open(self.out / f"{name}.log", "ab") as log:
            return subprocess.Popen([sys.executable, "-m", *args], cwd=self.repo, stdout=log, stderr=log,
                                    env={**os.environ, "MSDS_DATABASE_URL": "",  # 이전 커밋과 같은 조건(SQLite)으로 잰다
                                         "MSDS_DATA_DIR": str(self.data), "PYTHONUNBUFFERED": "1"})

    def start_api(self) -> None:
        with socket.socket() as s:  # 다른 서버가 쓰는 포트면 그 서버를 재게 되므로 먼저 확인한다
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", self.port))
            except OSError:
                sys.exit(f"[거부] 포트 {self.port}를 다른 프로그램이 쓰고 있습니다. --port를 바꾸세요")
        extra = [] if self.queued else ["--preload"]
        self.api = self._spawn("api", "app.main", "serve", "--port", str(self.port), *extra)
        wait_until(lambda: get(self.url + "/documents"), TIMEOUT, "서버 시작", [self.api])

    def start_worker(self) -> None:
        self.worker = self._spawn("worker", "app.worker")

    def start(self) -> float:
        """→ 켠 때부터 첫 추론이 가능할 때까지 걸린 초"""
        if not self.queued:
            t0 = time.perf_counter()
            self.start_api()
            return time.perf_counter() - t0
        self.start_api()
        t0 = time.perf_counter()
        self.start_worker()
        wait_until(lambda: get(self.url + "/jobs")["worker"] == "ready", TIMEOUT, "워커 시작", [self.worker])
        return time.perf_counter() - t0

    @staticmethod
    def kill(process: subprocess.Popen) -> None:
        process.send_signal(signal.SIGKILL)
        process.wait()

    def stop(self) -> None:
        for process in (self.worker, self.api):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(60)
                except subprocess.TimeoutExpired:
                    self.kill(process)

    # 저장된 값
    def query(self, sql: str, *args) -> list[tuple]:
        conn = sqlite3.connect(self.data / "msds.sqlite", timeout=30)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def last_document(self) -> int:
        return self.query("SELECT COALESCE(MAX(id), 0) FROM msds_documents")[0][0]

    def saved(self, document_id: int) -> tuple[str, dict]:
        raw = self.query("SELECT raw_json FROM msds_documents WHERE id = ?", document_id)[0][0]
        return raw, json.loads((self.data / "meta" / f"{document_id}.json").read_text(encoding="utf-8"))

    # 요청 1건
    def extract(self, doc_id: str, data: bytes, on_accept: Callable[[dict], None] = lambda job: None) -> dict:
        t0 = time.perf_counter()
        status, body = upload(self.url, doc_id, data)
        row: dict[str, Any] = {"doc_id": doc_id, "status": status, "accept_s": time.perf_counter() - t0}
        document_id = (body.get("document") or {}).get("id")
        if body.get("job"):
            on_accept(body["job"])
            job = self.wait_job(body["job"]["id"])
            document_id = (job["document"] or {}).get("id")
            job = job["job"]
            row.update(status=job["status"], attempt=job["attempt"], queue_s=between(job["created_at"], job["started_at"]),
                       process_s=between(job["started_at"], job["finished_at"]))
        elif status == 200:
            row["status"] = "succeeded"
        row["total_s"] = time.perf_counter() - t0
        if document_id:
            raw, meta = self.saved(int(document_id))
            row.update(document_id=document_id, raw_sha256=hashlib.sha256(raw.encode()).hexdigest(), raw=raw, meta=meta,
                       inference_s=meta.get("seconds"), **{k: meta.get(k) for k in ("input_tokens", "output_tokens", "hit_max_new_tokens")})
        return row

    def wait_job(self, job_id: str) -> dict:
        def ended():
            body = get(f"{self.url}/jobs/{job_id}")
            return body if body["job"]["status"] in ("succeeded", "failed") else None
        return wait_until(ended, TIMEOUT, "작업 완료", interval=POLL)


def between(start: Optional[str], end: Optional[str]) -> Optional[float]:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() if start and end else None


# ---------------------------------------------------------------- 추론 중에 함께 재는 것
class Probe:
    """GET /documents 응답 시간과 GPU 메모리를 일정 간격으로 잰다."""

    def __init__(self, url: str, rows: list[dict], phase: str, interval: float = 0.5):
        self.url, self.rows, self.phase, self.interval = url, rows, phase, interval
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stopped.is_set():
            t0 = time.perf_counter()
            try:
                get(self.url + "/documents", timeout=60)
                ok = True
            except (OSError, ValueError):
                ok = False
            self.rows.append({"phase": self.phase, "ok": ok, "seconds": time.perf_counter() - t0, "gpu_mb": gpu_memory()})
            self.stopped.wait(self.interval)

    def __enter__(self) -> "Probe":
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.stopped.set()
        self.thread.join()


def nvidia_smi(fields: str) -> Optional[str]:
    if not shutil.which("nvidia-smi"):
        return None
    result = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"], capture_output=True, text=True)
    return result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else None


def gpu_memory() -> Optional[int]:
    value = nvidia_smi("memory.used")
    return int(value) if value and value.isdigit() else None


# ---------------------------------------------------------------- 측정
def conditions(args, server: Server, pdfs: dict[str, bytes]) -> dict:
    def git(*command: str) -> str:
        return subprocess.run(["git", *command], cwd=server.repo, capture_output=True, text=True).stdout.strip()

    def version(name: str) -> Optional[str]:
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return None
    experiment = json.loads((server.repo / "eval" / "experiment.json").read_text(encoding="utf-8"))
    return {"label": args.label, "mode": "큐 + 워커" if server.queued else "동기", "measured_at": datetime.now(timezone.utc).isoformat(),
            "commit": git("rev-parse", "HEAD"), "modified_files": len(git("status", "--porcelain", "--untracked-files=no").splitlines()),
            "gpu": nvidia_smi("name,memory.total,driver_version"), "python": platform.python_version(), "platform": platform.platform(),
            "libraries": {name: version(name) for name in LIBRARIES},
            **{k: experiment.get(k) for k in ("adapter", "adapter_sha256", "prompt_version", "max_new_tokens")},
            "runs": args.runs, "concurrent": min(args.concurrent, len(pdfs)), "poll_seconds": POLL,
            "documents": {doc_id: hashlib.sha256(data).hexdigest() for doc_id, data in pdfs.items()}}


def run(args) -> None:
    pdfs = load_pdfs(args.pdfs, args.allow_missing)
    out = args.out / args.label
    if out.exists():
        sys.exit(f"[거부] 이미 있습니다: {out} (지우거나 다른 --label · --out을 쓰세요)")
    (out / "raw").mkdir(parents=True)
    server = Server(args.repo.resolve(), out.resolve(), args.port)
    info = conditions(args, server, pdfs)
    requests: list[dict] = []
    probes: list[dict] = []
    events: dict[str, Any] = {}

    def say(text: str) -> None:
        print(f"[{args.label}] {text}", flush=True)

    def record(phase: str, n: int, row: dict) -> None:
        meta = row.pop("meta", {})
        raw = row.pop("raw", None)
        info.setdefault("backend", meta.get("backend") or None)
        if phase == "single" and n == 1 and raw is not None:
            (out / "raw" / f"{row['doc_id']}.txt").write_text(raw, encoding="utf-8")
        requests.append({"label": args.label, "backend": info["backend"], "phase": phase, "round": n, **row})

    def save() -> None:
        write_csv(out / "requests.csv", requests, REQUEST_FIELDS)
        write_csv(out / "probes.csv", probes, ("phase", "ok", "seconds", "gpu_mb"))
        (out / "run.json").write_text(json.dumps({"conditions": info, "events": events}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    several = list(pdfs.items())[:args.concurrent]
    try:
        say(f"{info['mode']} 방식 · {info['commit'][:7]} · 문서 {len(pdfs)}건 — 모델을 올리는 중")
        events["ready_s"] = server.start()
        events["gpu_loaded_mb"] = gpu_memory()
        record("warmup", 0, server.extract(*next(iter(pdfs.items()))))  # 첫 추론은 집계에서 뺀다
        with Probe(server.url, probes, "idle", 0.1):
            time.sleep(args.idle_seconds)
        for n in range(1, args.runs + 1):
            say(f"1건씩 {n}/{args.runs}")
            with Probe(server.url, probes, "single"):
                for doc_id, data in pdfs.items():
                    record("single", n, server.extract(doc_id, data))
            save()
        for n in range(1, args.runs + 1):
            say(f"동시 {len(several)}건 {n}/{args.runs}")
            t0 = time.perf_counter()
            with Probe(server.url, probes, "concurrent"), ThreadPoolExecutor(len(several)) as pool:
                rows = list(pool.map(lambda item: server.extract(*item), several))
            events.setdefault("concurrent_all_s", []).append(time.perf_counter() - t0)
            for row in rows:
                record("concurrent", n, row)
            save()
        say(f"{len(several)}건 처리 중 서버 강제 종료")
        events["api_killed"] = kill_api(server, several, args.kill_after)
        save()
        if server.queued:
            say("추론 중 워커 강제 종료")
            events["worker_killed"] = kill_worker(server, *several[0], args.kill_after)
    finally:
        server.stop()
        save()
    failed = [r for r in requests if r["status"] != "succeeded"]
    say(f"끝 → {out}" + (f" · 실패한 요청 {len(failed)}건(requests.csv의 status)" if failed else ""))


def documents_after(server: Server, last: int) -> dict:
    hashes = [r[0] for r in server.query("SELECT file_hash FROM msds_documents WHERE id > ?", last)]
    return {"saved": len(set(hashes)), "duplicated": len(hashes) - len(set(hashes))}


def kill_api(server: Server, several: list, kill_after: float) -> dict:
    """여러 건을 동시에 올리고 추론이 도는 동안 서버를 kill -9 한 뒤 다시 켠다."""
    last = server.last_document()
    with ThreadPoolExecutor(len(several)) as pool:
        sent = [pool.submit(upload, server.url, *item) for item in several]
        if server.queued:
            for future in sent:  # 모두 접수된 뒤에 죽인다
                future.result()
        time.sleep(kill_after)
        before = documents_after(server, last)["saved"]
        server.kill(server.api)
        answers = [future.result() for future in sent]
    server.start_api()
    ids = [body["job"]["id"] for _, body in answers if body.get("job")]
    for job_id in ids:
        server.wait_job(job_id)
    result = documents_after(server, last)
    return {"sent": len(several), "accepted": sum(status in (200, 202) for status, _ in answers), "saved_before_kill": before,
            **result, "lost": len(several) - result["saved"]}


def kill_worker(server: Server, doc_id: str, data: bytes, kill_after: float) -> dict:
    """추론 중인 워커를 kill -9 하고 바로 다시 켠다."""
    last = server.last_document()
    job_id = upload(server.url, doc_id, data)[1]["job"]["id"]
    wait_until(lambda: get(f"{server.url}/jobs/{job_id}")["job"]["status"] == "running", TIMEOUT, "추론 시작", [server.worker])
    time.sleep(kill_after)
    running = get(f"{server.url}/jobs/{job_id}")["job"]["status"] == "running"
    server.kill(server.worker)
    killed_at = datetime.now(timezone.utc).isoformat()
    server.start_worker()
    job = server.wait_job(job_id)["job"]
    return {"killed_while_running": running, "status": job["status"], "attempt": job["attempt"],
            "restarted_after_s": between(killed_at, job["started_at"]) if job["attempt"] > 1 else None, **documents_after(server, last)}


# ---------------------------------------------------------------- 비교표
def write_csv(path: Path, rows: list[dict], fields) -> None:
    def text(value):
        return round(value, 3) if isinstance(value, float) else value
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({k: text(v) for k, v in row.items()} for row in rows)


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def numbers(rows: list[dict], field: str, **where) -> list[float]:
    return [float(r[field]) for r in rows if r.get(field) not in (None, "") and all(r[k] == v for k, v in where.items())]


def summarize(folder: Path) -> list[tuple[str, str, Any, Any]]:
    """측정 폴더 하나 → [(항목, 단위, 값, 잰 횟수)]"""
    rows = read_csv(folder / "requests.csv")
    probes = read_csv(folder / "probes.csv")
    events = json.loads((folder / "run.json").read_text(encoding="utf-8"))["events"]
    result: list[tuple[str, str, Any, Any]] = []

    def add(name: str, unit: str, values: list[float], how: Callable = statistics.median) -> None:
        result.append((name, unit, round(how(values), 3) if values else None, len(values)))

    def single(name: str, unit: str, value: Any) -> None:
        result.append((name, unit, round(value, 3) if isinstance(value, float) else value, None if value is None else 1))

    ok = {"status": "succeeded"}
    single("모델 준비 시간", "초", events.get("ready_s"))
    for label, field in (("추론 시간", "inference_s"), ("올린 뒤 결과까지", "total_s")):
        values = numbers(rows, field, phase="single", **ok)
        add(f"1건씩 · {label} 중앙값", "초", values)
        add(f"1건씩 · {label} 최댓값", "초", values, max)
    add("1건씩 · 접수 응답 중앙값", "초", numbers(rows, "accept_s", phase="single", **ok))
    add("입력 토큰 중앙값", "개", numbers(rows, "input_tokens", phase="single", **ok))
    add("출력 토큰 중앙값", "개", numbers(rows, "output_tokens", phase="single", **ok))
    single("GPU 메모리 · 모델을 올린 직후", "MB", events.get("gpu_loaded_mb"))
    add("GPU 메모리 · 추론 중 최대", "MB", [v for p in ("single", "concurrent") for v in numbers(probes, "gpu_mb", phase=p)], max)
    for label, field in (("접수 응답", "accept_s"), ("건별 완료", "total_s")):
        values = numbers(rows, field, phase="concurrent", **ok)
        add(f"동시 요청 · {label} 중앙값", "초", values)
        add(f"동시 요청 · {label} 최댓값", "초", values, max)
    add("동시 요청 · 전체 완료 중앙값", "초", events.get("concurrent_all_s", []))
    for label, phase in (("쉬는 중", "idle"), ("동시 추론 중", "concurrent")):
        values = numbers(probes, "seconds", phase=phase, ok="True")
        add(f"GET /documents · {label} 중앙값", "초", values)
        add(f"GET /documents · {label} 최댓값", "초", values, max)
    single("GET /documents 실패", "번", sum(p["ok"] != "True" for p in probes))
    single("실패한 추출 요청", "건", sum(r["status"] != "succeeded" for r in rows))
    api, worker = events.get("api_killed") or {}, events.get("worker_killed") or {}
    for name, key in (("올린 문서", "sent"), ("사라진 문서", "lost"), ("중복 저장", "duplicated")):
        single(f"서버 강제 종료 · {name}", "건", api.get(key))
    single("워커 강제 종료 · 다시 시작까지", "초", worker.get("restarted_after_s"))
    single("워커 강제 종료 · 시도 횟수", "번", worker.get("attempt"))
    single("워커 강제 종료 · 저장된 문서", "건", worker.get("saved"))
    single("워커 강제 종료 · 중복 저장", "건", worker.get("duplicated"))
    return result


def same_outputs(before: Path, after: Path) -> tuple[list[str], list[str]]:
    """1건씩 잰 모델 출력이 모든 반복에서 같은 문서, 하나라도 다른 문서"""
    outputs: dict[str, set[str]] = {}
    sides: dict[str, set[str]] = {}
    for side in (before, after):
        for row in read_csv(side / "requests.csv"):
            if row["phase"] == "single":
                outputs.setdefault(row["doc_id"], set()).add(row["raw_sha256"] or f"없음-{side.name}")
                sides.setdefault(row["doc_id"], set()).add(side.name)
    same = sorted(d for d, seen in outputs.items() if len(seen) == 1 and len(sides[d]) == 2)
    return same, sorted(set(outputs) - set(same))


def compare(args) -> None:
    before, after = args.out / args.before, args.out / args.after
    info, events = zip(*((r["conditions"], r["events"]) for r in
                         (json.loads((side / "run.json").read_text(encoding="utf-8")) for side in (before, after))))
    differ = [k for k in ("gpu", "libraries", "adapter_sha256", "prompt_version", "max_new_tokens", "runs", "concurrent", "documents", "backend")
              if info[0].get(k) != info[1].get(k)]
    if differ:
        sys.exit(f"[거부] 두 측정의 조건이 달라 비교할 수 없습니다: {', '.join(differ)}")
    table = [(name, unit, value, other[2], n, other[3])
             for (name, unit, value, n), other in zip(summarize(before), summarize(after))]
    same, different = same_outputs(before, after)
    table.append(("모델 출력이 전후로 같은 문서", "건", None, len(same), None, len(same) + len(different)))
    write_csv(args.out / "summary.csv", [dict(zip(("항목", "단위", "변경 전", "변경 후", "변경 전 횟수", "변경 후 횟수"), row)) for row in table],
              ("항목", "단위", "변경 전", "변경 후", "변경 전 횟수", "변경 후 횟수"))
    fake = info[0].get("backend") == "fake"
    shown = [f"| {name}({unit}) | {'—' if a is None else a} | {'—' if b is None else b} |" for name, unit, a, b, _, _ in table]
    libraries = ", ".join(f"{k} {v}" for k, v in info[0]["libraries"].items() if v)
    lines = ["# 추출 서버 측정: 큐를 넣기 전과 후", ""]
    if fake:
        lines += ["> **가짜 모델로 측정 흐름만 시험한 결과다. 시간은 성능 수치가 아니다.** "
                  "특히 동기 방식에서 가짜 모델은 여러 건을 동시에 처리하지만, 실제 모델은 한 번에 한 건만 처리한다.", ""]
    lines += [f"- 변경 전: {info[0]['mode']}, 커밋 `{info[0]['commit'][:7]}` · 변경 후: {info[1]['mode']}, 커밋 `{info[1]['commit'][:7]}`",
              f"- GPU: {info[0]['gpu'] or '없음'} · Python {info[0]['python']} · {libraries}",
              f"- 어댑터 `{info[0]['adapter']}` · 프롬프트 {info[0]['prompt_version']} · max_new_tokens {info[0]['max_new_tokens']}",
              f"- val {len(info[0]['documents'])}건 × {info[0]['runs']}회, 동시 {info[0]['concurrent']}건 × {info[0]['runs']}회. 첫 추론은 뺐다",
              "", "| 항목 | 변경 전 | 변경 후 |", "|---|---|---|", *shown, "",
              "- 워커가 1개라 동시 요청의 전체 완료 시간은 줄지 않는 것이 정상이다. 큐의 목적은 빠른 접수와 작업 유실 방지다.",
              f"- 큐 방식의 완료 시간에는 결과를 {POLL}초마다 확인하는 오차가 들어 있다.",
              "- 강제 종료 시험은 한 번씩만 했다."]
    if any((event.get("worker_killed") or {}).get("killed_while_running") is False for event in events):
        lines.append("- **워커가 추론을 마친 뒤에 죽었다.** 워커 강제 종료 결과는 쓰지 말고 --kill-after를 줄여 다시 잰다.")
    if different:
        lines.append(f"- **출력이 다른 문서:** {', '.join(different)} — `raw/`를 비교해 원인을 확인한다.")
    if any(i["modified_files"] for i in info):
        lines.append("- **커밋하지 않은 수정이 있는 코드로 쟀다.**")
    (args.out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--repo", type=Path, required=True, help="잴 코드 폴더")
    r.add_argument("--label", required=True, help="결과 폴더 이름(before · after)")
    r.add_argument("--pdfs", type=Path, required=True, help="{doc_id}.pdf가 있는 폴더. val만")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--runs", type=int, default=3, help="1건씩 · 동시 요청을 각각 몇 번 반복할지")
    r.add_argument("--concurrent", type=int, default=5)
    r.add_argument("--kill-after", type=float, default=3, help="강제 종료 전에 추론이 돌게 두는 시간(초)")
    r.add_argument("--idle-seconds", type=float, default=5)
    r.add_argument("--port", type=int, default=8100)
    r.add_argument("--allow-missing", action="store_true", help="없는 val PDF가 있어도 잰다")
    r.set_defaults(func=run)
    c = sub.add_parser("compare")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--before", default="before")
    c.add_argument("--after", default="after")
    c.set_defaults(func=compare)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
