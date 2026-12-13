# CCPC hosted integration runtime only; build context contains only pinned app source archives.
FROM python:3.14-slim
RUN apt-get -o Acquire::Retries=1 update && apt-get install -y --no-install-recommends git gcc pkg-config default-libmysqlclient-dev libcairo2 libpango-1.0-0 libpangoft2-1.0-0 && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 1000 frappe && useradd -m -u 1000 -g 1000 frappe
WORKDIR /home/frappe/frappe-bench
COPY frappe apps/frappe
COPY erpnext apps/erpnext
RUN python -m venv env && env/bin/python -m pip install --timeout 30 --retries 1 -e apps/frappe -e apps/erpnext && env/bin/python -m pip check
RUN mkdir -p sites config logs && chown 1000:1000 sites config logs
RUN env/bin/python -I -B -c 'import frappe,erpnext,frappe.utils.scheduler; assert frappe.__file__.startswith("/home/frappe/frappe-bench/apps/frappe/") and erpnext.__file__.startswith("/home/frappe/frappe-bench/apps/erpnext/")'
ENTRYPOINT ["/home/frappe/frappe-bench/env/bin/python","-I","-B","/ccpc-scheduler/launcher.py"]
