"""Compose 구성을 실제로 켜서 확인한다(가짜 모델). Docker가 필요하고 1~2분 걸린다. 저장소 루트에서 실행한다.

  python3 test/compose_check.py            # 이미지를 빌드하고 확인
  python3 test/compose_check.py --no-build

프로젝트 이름(msds-check · msds-check-restored)과 포트가 따로라 쓰고 있는 서버와 데이터는 건드리지 않는다. 끝나면 모두 지운다.
확인하는 것: 이미지 안의 파일, 접수 → 추출 → 확정, 워커 · DB · Redis 장애, 종료와 재시작, 백업과 복원.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORTS = {"msds-check": 18080, "msds-check-restored": 18081}
project = "msds-check"


def env():
    return {**os.environ, "COMPOSE_PROJECT_NAME": project, "COMPOSE_FILE": "compose.yaml", "COMPOSE_ENV_FILES": os.devnull,
            "MSDS_PORT": str(PORTS[project]), "POSTGRES_PASSWORD": "check", "MSDS_LEASE_SECONDS": "4", "MSDS_FAKE_SECONDS": "3"}


def run(*args, check=True, stdin=None):
    done = subprocess.run(args, cwd=ROOT, env=env(), capture_output=True, text=True, stdin=stdin)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(args)}\n{done.stdout[-2000:]}{done.stderr[-3000:]}")
    return done


def compose(*args, **kwargs):
    return run("docker", "compose", *args, **kwargs).stdout.strip()


def call(path, body=None, headers=None):
    """→ (상태 코드, 내용). 연결이 안 되면 0."""
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    request = urllib.request.Request(f"http://127.0.0.1:{PORTS[project]}{path}", data,
                                     headers or ({"Content-Type": "application/json"} if data else {}))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if "json" in response.headers.get("Content-Type", "") else raw
    except urllib.error.HTTPError as issue:
        return issue.code, issue.read()
    except OSError:
        return 0, b""


def pdf(name):
    """1~4항 제목이 있는 한 쪽짜리 PDF."""
    lines = ["SECTION 1: Identification", f"Product name: {name}", "SECTION 2: Hazard identification", "Signal word: Warning",
             "SECTION 3: Composition / information on ingredients", *["Water 7732-18-5 100 %"] * 12, "SECTION 4: First-aid measures", "Rinse."]
    text = "BT /F1 11 Tf 50 780 Td 16 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(text)} >>\nstream\n{text}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = "%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{content}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    return (out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n").encode()


def upload(name, padding=0):
    mark = uuid.uuid4().hex
    body = (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}.pdf"\r\n\r\n'.encode()
            + pdf(name) + b"%" * padding + f"\r\n--{mark}--\r\n".encode())
    return call("/extract", body, {"Content-Type": f"multipart/form-data; boundary={mark}"})


def submit(name):
    status, body = upload(name)
    expect(status == 202, f"접수 {name}: {status} {body}")
    return body["job"]["id"]


def expect(ok, what):
    if not ok:
        raise AssertionError(what)


def wait(check, what, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"{seconds}초 안에 되지 않음: {what}")


def job(job_id):
    status, body = call(f"/jobs/{job_id}")
    return body["job"] if status == 200 else {"status": None}


def running(job_id):
    wait(lambda: job(job_id)["status"] == "running", "처리 시작")


def finished(job_id):
    wait(lambda: job(job_id)["status"] in ("succeeded", "failed"), "처리 끝")
    found = sql(f"SELECT status || ' ' || attempt FROM extraction_jobs WHERE id = '{job_id}'").split()
    return found[0], int(found[1])


def sql(query):
    return compose("exec", "-T", "postgres", "psql", "-U", "msds", "-d", "msds_fake", "-Atc", query)


def snapshot():
    """모든 표의 내용과 파일의 해시."""
    tables = sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").split()
    files = compose("exec", "-T", "api", "sh", "-c", "cd /data && find . -type f -exec sha256sum {} + | sort -k 2")
    return {t: sql(f"SELECT md5(string_agg(t::text, '|' ORDER BY id)) FROM {t} AS t") for t in tables}, files


# ---------------------------------------------------------------- 확인
def check_image():
    listed = run("docker", "run", "--rm", "--entrypoint", "find", "msds-app", "/app", "-type", "f").stdout.split()
    names = [name.removeprefix("/app/") for name in listed]
    bad = [n for n in names if n.endswith((".pdf", ".safetensors", ".bin", ".gguf", ".db", ".sqlite")) or "/test/" in f"/{n}"
           or Path(n).name.startswith(".env") or n.startswith(("data/raw", "report/test_analysis", "cv/", "archive/", "docs/"))]
    expect(not bad, f"이미지에 있으면 안 되는 파일: {bad}")
    expect("report/test_manifest.csv" in names, "봉인 해시 목록이 이미지에 없음")
    extra = {n for n in names if n.startswith("report/")} - {"report/test_manifest.csv", "report/scores.csv"}
    expect(all(n.startswith("report/scores_prompt_") for n in extra), f"예상하지 못한 report 파일: {extra}")
    user = run("docker", "run", "--rm", "--entrypoint", "id", "msds-app", "-u").stdout.strip()
    expect(user == "1000", f"관리자 권한으로 실행됨: {user}")
    refused = run("docker", "run", "--rm", "--tmpfs", "/app/report", "msds-app", check=False)
    expect(refused.returncode != 0 and "봉인 해시" in refused.stderr, "봉인 해시 목록이 없는데 서버가 시작함")


def check_basic():
    status, page = call("/workspace.html?mode=api")
    expect(status == 200 and b"<html" in page, f"화면이 열리지 않음: {status}")
    status, body = upload("big", 5 * 1024 * 1024)
    expect(status == 202, f"5MB 업로드: {status} {body}")
    expect(finished(body["job"]["id"]) == ("succeeded", 1), "5MB 추출")
    status, body = upload("too-big", 30 * 1024 * 1024)
    expect(status == 422, f"30MB 초과: {status}")  # nginx가 아니라 앱이 사유와 함께 답한다
    documents = call("/documents")[1]["documents"]
    number = documents[0]["number"]
    expect(documents[0]["updated_at"][:13] == time.strftime("%Y.%m.%d %H", time.gmtime(time.time() + 9 * 3600)), "화면 시각이 한국 시각이 아님")
    expect(call(f"/files/{number}.pdf")[1][:5] == b"%PDF-", "PDF 보기")
    expect(call(f"/documents/{number}")[1]["document"]["number"] == number, "문서 1건 조회(MCP 서버용)")
    expect(len(call("/data?table=msds_documents")[1]["rows"]) == 1, "데이터 보기")
    expect(call("/compare", {"split": "val"})[1]["experiments"], "비교표")
    expect(call("/ask", {"question": "물의 CAS 번호는?"})[0] == 503, "/ask는 503이어야 함")
    body = {"document_id": number, "confirmed_fields": ["product_name"], "reviews": {"product_name": {"confirmed_value": "확정한 값"}}}
    expect(call("/confirm", body)[0] == 200, "확정 저장")


def check_worker_crash():
    job_id = submit("crash")
    running(job_id)
    code = ("import os, signal, pathlib\n"
            "for p in pathlib.Path('/proc').glob('[0-9]*'):\n"
            "    if b'app.worker' in (c := (p / 'cmdline').read_bytes()) and c.startswith(b'python'): os.kill(int(p.name), signal.SIGKILL)")
    compose("exec", "-T", "worker", "python", "-c", code, check=False)  # docker kill은 사람이 끈 것으로 보아 다시 켜지 않는다
    expect(finished(job_id) == ("succeeded", 2), "다시 켜진 워커가 이어받지 못함")


def check_graceful_stop():
    job_id, waiting = submit("stop"), submit("stop-next")
    running(job_id)
    # 가짜 작업은 몇 초라 Docker 기본값(10초)으로도 통과한다 → 작업 제한 300초 + 60초보다 긴지는 설정으로 본다
    grace = run("docker", "inspect", compose("ps", "-q", "worker"), "--format", "{{.Config.StopTimeout}}").stdout.strip()
    expect(grace.isdigit() and int(grace) > 360, f"워커 종료 대기 시간: {grace}초")
    compose("stop", "worker")
    expect((job(job_id)["status"], job(waiting)["status"]) == ("succeeded", "queued"), "하던 작업을 마치지 않고 끝남")
    compose("start", "worker")
    expect(finished(waiting) == ("succeeded", 1), "남은 작업")


def check_postgres_restart():
    job_id = submit("db")
    running(job_id)
    compose("restart", "postgres")
    expect(finished(job_id)[0] == "succeeded", "DB 재시작 뒤 작업")
    job_id = submit("db-down")
    running(job_id)
    compose("stop", "postgres")
    status, body = call("/documents")
    expect(status == 503 and "DB" in body.decode(), f"DB가 꺼진 동안: {status}")
    time.sleep(4)  # 저장하는 순간에 DB가 꺼져 있게
    compose("start", "postgres")
    expect(finished(job_id) == ("succeeded", 2), "DB가 다시 켜진 뒤 작업")


def check_redis_lost():
    compose("stop", "worker")
    ids = [submit("redis-1"), submit("redis-2")]
    compose("rm", "-sf", "redis")
    compose("up", "-d", "redis", "worker")
    expect([finished(i) for i in ids] == [("succeeded", 1)] * 2, "Redis를 새로 만든 뒤 작업")


def check_down_up():
    before = snapshot()
    compose("down")
    compose("up", "-d", "--wait")
    expect(snapshot() == before, "down 뒤 up에서 데이터가 달라짐")
    expect(call("/documents")[1]["documents"][-1]["reviews"]["product_name"]["confirmed_value"] == "확정한 값", "확정한 값")


def check_backup():
    global project
    before = snapshot()
    with tempfile.TemporaryDirectory() as tmp:
        run("scripts/compose_backup.sh", "save", f"{tmp}/b")
        refused = run("scripts/compose_backup.sh", "restore", f"{tmp}/b", check=False)
        expect(refused.returncode != 0 and "이미 데이터가 있습니다" in refused.stderr, "데이터가 있는데 복원함")
        compose("up", "-d", "--wait")
        expect(snapshot() == before, "거부한 복원이 데이터를 바꿈")
        project = "msds-check-restored"
        run("scripts/compose_backup.sh", "restore", f"{tmp}/b")
        expect(snapshot() == before, "복원한 데이터가 다름")
        count = len(call("/documents")[1]["documents"])
        expect(finished(submit("after-restore")) == ("succeeded", 1), "복원한 뒤 추출")
        expect(len(call("/documents")[1]["documents"]) == count + 1, "복원한 뒤 문서 번호가 겹침")


def check_no_duplicates():
    expect(sql("SELECT COUNT(*) FROM msds_documents") == sql("SELECT COUNT(*) FROM extraction_jobs WHERE status = 'succeeded'"),
           "작업 수와 저장된 문서 수가 다름")


def main():
    global project
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()

    def clean():
        global project
        for project in reversed(PORTS):
            compose("down", "-v", "--timeout", "5", check=False)
    clean()
    try:
        if not args.no_build:
            compose("build")
        check_image()
        print("통과 이미지", flush=True)
        compose("up", "-d", "--wait")
        for name, check in (("추출과 확정", check_basic), ("워커 강제 종료", check_worker_crash), ("워커 정상 종료", check_graceful_stop),
                            ("DB 재시작 · 중단", check_postgres_restart), ("Redis 분실", check_redis_lost),
                            ("중복 저장 없음", check_no_duplicates), ("껐다 켜기", check_down_up), ("백업과 복원", check_backup)):
            started = time.monotonic()
            check()
            print(f"통과 {name} {time.monotonic() - started:.0f}초", flush=True)
    except BaseException:
        print(compose("logs", "--no-color", "--tail", "60", check=False), file=sys.stderr)
        raise
    finally:
        clean()


if __name__ == "__main__":
    main()
