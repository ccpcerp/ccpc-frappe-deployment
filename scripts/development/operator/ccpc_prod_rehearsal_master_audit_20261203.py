#!/usr/bin/env python3
"""Offline read-only selected master preservation audit; never execute dump SQL."""
import gzip
import hashlib
import io
import os
import re
import subprocess
import traceback
from pathlib import Path

ROOT = Path("/var/lib/ccpc-recovery-frappe-restore-prod-20261202/pre-migrate-20261203")
DB = "ccpc_restore_prod_20261202"
# Old count, new count, selected stable fields (excluding tree positions and timestamps).
SPECS = {
    "tabCompany": (4, 4, "company_name abbr default_currency country parent_company is_group cost_center default_receivable_account default_payable_account default_expense_account default_income_account default_inventory_account stock_adjustment_account stock_received_but_not_billed enable_perpetual_inventory"),
    "tabAccount": (716, 736, "account_name account_number company parent_account root_type report_type account_type account_currency is_group disabled freeze_account balance_must_be tax_rate"),
    "tabDepartment": (51, 55, "department_name company parent_department is_group disabled"),
    "tabWarehouse": (24, 24, "warehouse_name company parent_warehouse is_group disabled account warehouse_type"),
    "tabSupplier": (352, 356, "supplier_name supplier_group supplier_type is_internal_supplier represents_company disabled tax_id default_currency default_bank_account payment_terms"),
    "tabCost Center": (17, 17, "cost_center_name cost_center_number company parent_cost_center is_group disabled"),
    "tabUser": (7, 7, "email enabled user_type first_name last_name"),
}
TOKEN = re.compile(rb"'(?:[^'\\]|\\.)*'|[^,()' \t\r\n]+")
CREATE = re.compile(rb"^CREATE TABLE \x60([^\x60]+)\x60 \(")
COLUMN = re.compile(rb"^  \x60([^\x60]+)\x60 ")
INSERT = re.compile(rb"^INSERT INTO \x60([^\x60]+)\x60 VALUES\s*")

def rows(line, pos, width):
    while True:
        while pos < len(line) and line[pos] in b" \t\r\n":
            pos += 1
        assert line[pos:pos+1] == b"(", "expected row opening"
        pos += 1
        row = []
        for i in range(width):
            while pos < len(line) and line[pos] in b" \t\r\n":
                pos += 1
            m = TOKEN.match(line, pos)
            assert m is not None, "expected SQL literal"
            row.append(m.group())
            pos = m.end()
            while pos < len(line) and line[pos] in b" \t\r\n":
                pos += 1
            assert line[pos:pos+1] == (b"," if i+1 < width else b")"), "unexpected field delimiter"
            pos += 1
        yield row
        while pos < len(line) and line[pos] in b" \t\r\n":
            pos += 1
        if line[pos:].strip() == b";":
            return
        assert line[pos:pos+1] == b",", "expected row separator"
        pos += 1

def extract(stream):
    columns = {}
    out = {t: {} for t in SPECS}
    active = None
    stream = iter(stream)
    for raw in stream:
        line = raw.rstrip(b"\r\n")
        if m := CREATE.match(line):
            active = m.group(1).decode()
            if active in SPECS:
                assert active not in columns
                columns[active] = []
            continue
        if active in SPECS and (m := COLUMN.match(line)):
            columns[active].append(m.group(1).decode())
            continue
        if line.startswith(b")"):
            active = None
        if not (m := INSERT.match(line)):
            continue
        table = m.group(1).decode()
        if table not in SPECS:
            continue
        # MariaDB may put the first row or subsequent rows on new lines.
        parts = [line]
        size = len(line)
        while not parts[-1].rstrip().endswith(b";"):
            part = next(stream)
            size += len(part)
            assert size <= 64 * 1024 * 1024, "oversized INSERT"
            parts.append(part.rstrip(b"\r\n"))
        statement = b"\n".join(parts)
        cols = columns[table]
        selected = ["name"] + SPECS[table][2].split()
        indices = [cols.index(f) for f in selected]
        for row in rows(statement, m.end(), len(cols)):
            values = tuple(row[i] for i in indices)
            assert values[0] not in out[table], "duplicate record identity"
            out[table][values[0]] = values[1:]
    assert set(columns) == set(SPECS), "missing master table definition"
    return out

def run(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout

def main():
    stage = "guest isolation"
    try:
        assert os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpc-restore"
        assert Path("/sys/class/dmi/id/product_serial").read_text().strip() == "CCPC-PROD-REHEARSAL-20261202"
        assert {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
        assert run("docker", "info", "--format", "{{.DockerRootDir}}").strip() == b"/var/lib/ccpc-recovery-docker"
        assert set(run("docker", "ps", "--format", "{{.Names}}").splitlines()) == {
            b"ccpc-recovery-mariadb", b"ccpc-recovery-redis-cache", b"ccpc-recovery-redis-queue"}
        stage = "checkpoint integrity"
        receipt = {}
        for line in (ROOT/"SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ", 1)
            assert name not in receipt
            receipt[name] = digest
        assert set(receipt) == {"database.sql.gz", "sites.tar.gz", "baseline.csv"}
        for name, digest in receipt.items():
            assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest() == digest
        assert (ROOT/"migration.attempted").read_text().strip() == "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
        print("PASS: Isolated guest and protected checkpoint integrity")
        stage = "pre-migration dump parsing"
        with gzip.open(ROOT/"database.sql.gz", "rb") as stream:
            before = extract(stream)
        stage = "post-migration read-only master dump"
        current = run("docker", "exec", "ccpc-recovery-mariadb", "sh", "-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root)"; exec mariadb-dump -uroot --single-transaction --quick --skip-lock-tables --hex-blob --skip-triggers "$@"',
            "sh", DB, *SPECS)
        stage = "post-migration dump parsing"
        after = extract(io.BytesIO(current))
        stage = "master comparison"
        passed = True
        for table, (old_count, new_count, fields) in SPECS.items():
            old, new = before[table], after[table]
            missing = old.keys() - new.keys()
            added = new.keys() - old.keys()
            changed = {f: sum(old[k][i] != new[k][i] for k in old.keys() & new.keys())
                       for i, f in enumerate(fields.split())}
            changed = {f: n for f, n in changed.items() if n}
            ok = len(old) == old_count and len(new) == new_count and not missing and not changed
            passed &= ok
            print(f"{'PASS' if ok else 'REVIEW'}: {table}: before={len(old)} after={len(new)} missing={len(missing)} added={len(added)}")
            for field, count in changed.items():
                print(f"  Changed selected field: {field}: {count}")
            if table == "tabDepartment" and len(added) == 4:
                for key in sorted(added):
                    print("  Added department:", repr(new[key][0].decode("utf-8")), repr(new[key][1].decode("utf-8")))
        print("PASS: SELECTED MASTER PRESERVATION VERIFIED" if passed else "HOLD: Master differences require review")
        return 0 if passed else 1
    except Exception as exc:
        print(f"STOP: {stage} ({type(exc).__name__})")
        for frame in traceback.extract_tb(exc.__traceback__)[-4:]:
            print(f"TRACE: {frame.lineno} {frame.name}")
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
