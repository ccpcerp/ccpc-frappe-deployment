"""Actual MariaDB checks on disposable synthetic tables, not production data."""
import os
import sys
from pathlib import Path
import pymysql

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ccpc_billing_schema_readiness import inspect_existing_billing_constraints

ITEM = "`tabIntercompany Material Billing Item`"
BATCH = "`tabIntercompany Material Billing Batch`"


class ReadAdapter:
    def __init__(self, connection):
        self.connection = connection

    def sql(self, query, params=(), as_dict=False):
        assert as_dict and query.lstrip().upper().startswith("SELECT ")
        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall()


def main():
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
    db = pymysql.connect(host="127.0.0.1", port=3306, user="ci_billing",
        password=os.environ["CI_BILLING_DB_PASSWORD"], database="ci_billing_schema",
        cursorclass=pymysql.cursors.DictCursor, autocommit=True)
    try:
        def sql(query, args=()):
            with db.cursor() as cur:
                cur.execute(query, args)
                return cur.fetchall()

        def screen():
            sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            try:
                result = inspect_existing_billing_constraints(ReadAdapter(db))
                assert result["migration_authorized"] is False
                return result
            finally:
                sql("ROLLBACK")

        assert sql("SELECT DATABASE() AS db")[0]["db"] == "ci_billing_schema"
        assert not sql("SHOW TABLES")
        sql("CREATE TABLE " + ITEM + " (name VARCHAR(140) PRIMARY KEY, stock_entry_detail VARCHAR(140)) "
            "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
        sql("CREATE TABLE " + BATCH + " (name VARCHAR(140) PRIMARY KEY) "
            "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
        sql("INSERT INTO " + ITEM + " VALUES ('a','ROW-A'),('b','ROW-B')")
        good = screen()
        assert good["existing_constraint_screen_pass"]
        assert good["fields"]["review_scope_key"]["expected_new_column"]
        print("CCPC_SCHEMA_LEGACY_CLEAN_PASS", flush=True)

        # Case and trailing-space equivalence under the real column collation.
        sql("INSERT INTO " + ITEM + " VALUES ('c','row-a '),('d',NULL),('e','')")
        bad = screen()["fields"]["stock_entry_detail"]
        assert not bad["pass"] and bad["duplicate_groups"] == 1 and bad["duplicate_rows"] == 2
        assert bad["null_rows"] == 1 and bad["blank_rows"] == 1
        try:
            sql("ALTER TABLE " + ITEM + " ADD UNIQUE INDEX stock_entry_detail (stock_entry_detail)")
        except pymysql.err.IntegrityError as exc:
            assert exc.args[0] == 1062
        else:
            raise AssertionError("Database unexpectedly accepted duplicate unique index")
        print("CCPC_SCHEMA_COLLATION_DUPLICATE_AND_NATIVE_DDL_REJECTION_PASS", flush=True)

        sql("DELETE FROM " + ITEM + " WHERE name IN ('c','d','e')")
        sql("ALTER TABLE " + ITEM + " ADD UNIQUE INDEX stock_entry_detail (stock_entry_detail)")
        assert screen()["existing_constraint_screen_pass"]
        sql("ALTER TABLE " + BATCH + " ADD COLUMN review_scope_key VARCHAR(140)")
        sql("INSERT INTO " + BATCH + " VALUES ('a',NULL),('b',NULL)")
        good = screen()
        assert good["existing_constraint_screen_pass"]
        assert good["fields"]["review_scope_key"]["null_rows"] == 2
        sql("ALTER TABLE " + BATCH + " ADD UNIQUE INDEX review_scope_key (review_scope_key)")
        print("CCPC_SCHEMA_MULTIPLE_LEGACY_NULL_KEYS_PASS", flush=True)

        sql("INSERT INTO " + BATCH + " VALUES ('c','')")
        assert not screen()["existing_constraint_screen_pass"]
        print("CCPC_SCHEMA_BLANK_KEY_HOLD_PASS", flush=True)
        sql("ALTER TABLE " + ITEM + " DROP COLUMN stock_entry_detail")
        assert not screen()["fields"]["stock_entry_detail"]["pass"]
        print("CCPC_SCHEMA_MISSING_REQUIRED_COLUMN_HOLD_PASS", flush=True)
    finally:
        db.close()


if __name__ == "__main__":
    main()
