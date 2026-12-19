"""DB를 쓰는 시험을 SQLite와 PostgreSQL에서 똑같이 돌리기 위한 도우미.

MSDS_TEST_DATABASE_URL이 없으면 SQLite(임시 파일), 있으면 그 PostgreSQL에 시험마다 빈 스키마를 만들어 쓰고 지운다.

  docker run -d --rm --name msds-pg-test -p 127.0.0.1:5439:5432 -e POSTGRES_PASSWORD=test -e POSTGRES_DB=msds_fake postgres:18.7-alpine
  PGPASSWORD=test MSDS_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5439/msds_fake python3 test/test_jobs.py
"""
import os
import uuid
from unittest import mock

from app.db import connect

SERVER = os.getenv("MSDS_TEST_DATABASE_URL")


def empty_postgres(test) -> str:
    """시험이 끝나면 사라지는 빈 DB(스키마)의 주소."""
    schema = f"t_{uuid.uuid4().hex[:12]}"

    def run(sql):
        conn = connect(SERVER)
        try:
            conn.execute(sql)
        finally:
            conn.close()
    run(f"CREATE SCHEMA {schema}")
    test.addCleanup(run, f"DROP SCHEMA {schema} CASCADE")
    return f"{SERVER}?options=-csearch_path%3D{schema}"


def use_test_db(test, sqlite_path):
    """시험이 쓸 DB(connect에 넘길 값). 앱도 같은 DB를 보도록 MSDS_DATABASE_URL을 맞춘다."""
    url = empty_postgres(test) if SERVER else None
    patch = mock.patch.dict(os.environ, {"MSDS_DATABASE_URL": url or ""})
    patch.start()
    test.addCleanup(patch.stop)
    return url or sqlite_path
