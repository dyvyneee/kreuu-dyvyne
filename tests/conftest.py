"""Set KREUU_TEST_POSTGRES_URL to run every test against Postgres (what production uses) instead of SQLite.
Each test that makes a throwaway database gets a fresh, empty Postgres schema."""
import os

TEST_PG = os.environ.get("KREUU_TEST_POSTGRES_URL", "")

if TEST_PG:
    import psycopg

    from app.core.store import sql

    _orig = sql.SQLStore.__init__

    def _fresh_postgres(self, database_url="sqlite:///kreuu.db"):
        if database_url.startswith("sqlite:///"):
            with psycopg.connect(TEST_PG, autocommit=True) as c:
                c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
            database_url = TEST_PG
        _orig(self, database_url)

    sql.SQLStore.__init__ = _fresh_postgres
