# CCPC hosted integration runtime only; build context contains only pinned app source archives.
ARG NODE_BASE
ARG PYTHON_BASE
FROM ${NODE_BASE} AS realtime-deps
RUN apt-get -o Acquire::Retries=1 update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /build/frappe
COPY frappe/package.json frappe/yarn.lock ./
RUN test "$(yarn --version)" = 1.22.22 && yarn install --frozen-lockfile --ignore-scripts --ignore-optional --non-interactive --network-timeout 60000 && node -e 'require("socket.io"); require("socket.io-client"); require("@redis/client"); require("cookie")'
FROM ${PYTHON_BASE}
RUN apt-get -o Acquire::Retries=1 update && apt-get install -y --no-install-recommends git gcc pkg-config default-libmysqlclient-dev libcairo2 libpango-1.0-0 libpangoft2-1.0-0 && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 1000 frappe && useradd -m -u 1000 -g 1000 frappe
WORKDIR /home/frappe/frappe-bench
COPY frappe apps/frappe
COPY erpnext apps/erpnext
COPY --from=realtime-deps /usr/local/bin/node /usr/local/bin/node
COPY --from=realtime-deps /build/frappe/node_modules apps/frappe/node_modules
RUN node -e 'if(process.versions.node.split(".")[0]!=="24") process.exit(1); require("./apps/frappe/node_modules/socket.io"); require("./apps/frappe/node_modules/socket.io-client"); require("./apps/frappe/node_modules/@redis/client")'
COPY python-constraints.txt /opt/ccpc-python-constraints.txt
RUN python -m venv env && env/bin/python -m pip install --timeout 30 --retries 1 -c /opt/ccpc-python-constraints.txt -e apps/frappe -e apps/erpnext && env/bin/python -m pip check
RUN mkdir -p sites config logs && chown 1000:1000 sites config logs
RUN env/bin/python -I -B -c 'import frappe,erpnext,frappe.utils.scheduler; assert frappe.__file__.startswith("/home/frappe/frappe-bench/apps/frappe/") and erpnext.__file__.startswith("/home/frappe/frappe-bench/apps/erpnext/")'
ENTRYPOINT ["/home/frappe/frappe-bench/env/bin/python","-I","-B","/ccpc-scheduler/launcher.py"]
