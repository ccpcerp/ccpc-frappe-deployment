"""Read-only pre-migration screening for the two existing billing tables.

For an independently admitted DEVELOPMENT snapshot only. No connection setup,
DDL, cleanup, migration or production authority. Counts only; no identifiers.
This is not a substitute for a disposable full migration or backup.
"""
TABLES = (
    ("tabIntercompany Material Billing Item", "stock_entry_detail", True),
    ("tabIntercompany Material Billing Batch", "review_scope_key", False),
)


def inspect_existing_billing_constraints(db):
    """Check actual MariaDB collation semantics before adding unique indexes.

    Missing new scope column is expected on the Equipment-only source.
    A missing source column/table or unexpected type is a HOLD. NULL scope
    keys are permissible for legacy batches; blank source claims are not.
    The caller must establish read-only snapshot and target identity.
    """
    result = {}
    for table, field, required in TABLES:
        cols = db.sql(
            "SELECT DATA_TYPE AS kind, CHARACTER_MAXIMUM_LENGTH AS length, "
            "COLLATION_NAME AS collation FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND BINARY TABLE_NAME=%s AND BINARY COLUMN_NAME=%s",
            (table, field), as_dict=True)
        if not cols:
            exists = db.sql("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                            "WHERE TABLE_SCHEMA=DATABASE() AND BINARY TABLE_NAME=%s "
                            "AND TABLE_TYPE='BASE TABLE'", (table,), as_dict=True)
            allowed = not required and exists[0]["n"] == 1
            result[field] = {"column_present": False, "expected_new_column": allowed,
                             "pass": allowed}
            continue
        if len(cols) != 1 or cols[0]["kind"] != "varchar" or not cols[0]["collation"]:
            result[field] = {"column_present": True, "schema_supported": False, "pass": False}
            continue
        # Identifiers come exclusively from the constant allowlist above.
        # GROUP BY uses the actual field collation, including case, accent and
        # trailing-space equivalence where applicable; SQL NULL is excluded
        # because MariaDB UNIQUE allows multiple NULL values.
        q = "`" + field + "`"
        t = "`" + table + "`"
        counts = db.sql("SELECT COUNT(*) AS total, "
                        "COALESCE(SUM(" + q + " IS NULL),0) AS nulls, "
                        "COALESCE(SUM(" + q + " IS NOT NULL AND CHAR_LENGTH(TRIM(" + q +
                        "))=0),0) AS blanks FROM " + t, as_dict=True)[0]
        duplicates = db.sql("SELECT COUNT(*) AS groups_count, COALESCE(SUM(n),0) AS rows_count "
                            "FROM (SELECT COUNT(*) AS n FROM " + t + " WHERE " + q +
                            " IS NOT NULL GROUP BY " + q + " HAVING COUNT(*)>1) AS collisions",
                            as_dict=True)[0]
        total, nulls, blanks = (int(counts[k]) for k in ("total", "nulls", "blanks"))
        groups, rows = (int(duplicates[k]) for k in ("groups_count", "rows_count"))
        result[field] = {
            "column_present": True, "schema_supported": True,
            "collation": cols[0]["collation"], "column_length": int(cols[0]["length"]),
            "total_rows": total, "null_rows": nulls, "blank_rows": blanks,
            "duplicate_groups": groups, "duplicate_rows": rows,
            "pass": groups == 0 and blanks == 0 and (not required or nulls == 0),
        }
    return {"fields": result, "existing_constraint_screen_pass": all(
            v["pass"] for v in result.values()), "migration_authorized": False}
