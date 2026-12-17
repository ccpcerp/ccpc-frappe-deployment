#!/usr/bin/env bash
# Disposable endpoint test in the existing offline recovery guest ONLY.
set -Eeuo pipefail
test "$(id -u)" = 0
test "${SUDO_USER:-}" = ccpc-restore
test "$(cat /sys/class/dmi/id/product_serial)" = CCPC-PROD-REHEARSAL-20261202
test "$(ls /sys/class/net)" = lo
test "$(docker info --format '{{.DockerRootDir}}')" = /var/lib/ccpc-recovery-docker
IMAGE=sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3
test "$(docker image inspect --format '{{.Id}}' ccpcerp:phase1-8b05ebe-candidate)" = "$IMAGE"
snapshot() {
    for C in ccpc-recovery-mariadb ccpc-recovery-redis-cache ccpc-recovery-redis-queue; do
        docker inspect --format '{{.Id}} {{.Image}} {{.State.Running}} {{.State.StartedAt}}' "$C"
    done
}
BEFORE=$(snapshot)
test "$(printf '%s\n' "$BEFORE" | grep -c ' true ')" = 3
test "$(docker ps -q | wc -l)" = 3
NET=ccpc-phase1-endpoint-lab
LABEL=ccpc.endpoint.lab=20261203
if docker network inspect "$NET" >/dev/null 2>&1; then
    echo "STOP: Test network already exists"
    exit 1
fi
for NAME in ccpc-endpoint-lab-old ccpc-endpoint-lab-held ccpc-endpoint-lab-new; do
    if docker container inspect "$NAME" >/dev/null 2>&1; then
        echo "STOP: Test container already exists"
        exit 1
    fi
done
echo "PASS: Exact offline guest and fresh disposable targets"
docker network create --internal --label "$LABEL" --subnet 172.31.253.0/28 "$NET" >/dev/null
make_test() {
    local NAME="$1"
    shift
    docker run -d --pull=never --name "$NAME" --label "$LABEL" \
      --network "$NET" --network-alias frontend "$@" \
      --read-only --cap-drop ALL --security-opt no-new-privileges \
      --tmpfs /home/frappe/frappe-bench/sites:rw,nosuid,nodev \
      --tmpfs /home/frappe/frappe-bench/logs:rw,nosuid,nodev \
      --entrypoint /bin/sleep "$IMAGE" 600
}
OLD=$(make_test ccpc-endpoint-lab-old)
IP=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$OLD")
test -n "$IP"
docker stop --time 10 "$OLD" >/dev/null
docker rename "$OLD" ccpc-endpoint-lab-held
NEW=$(make_test ccpc-endpoint-lab-old --ip "$IP")
test "$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$NEW")" = "$IP"
echo "PASS: Static replacement reclaimed original dynamic IP"
docker stop --time 10 "$NEW" >/dev/null
docker rename "$NEW" ccpc-endpoint-lab-new
docker rename "$OLD" ccpc-endpoint-lab-old
docker start "$OLD" >/dev/null
test "$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$OLD")" = "$IP"
echo "PASS: Original container reclaimed original IP on restart"
docker stop --time 10 "$OLD" >/dev/null
for ID in "$OLD" "$NEW"; do
    test "$(docker inspect --format '{{index .Config.Labels "ccpc.endpoint.lab"}}' "$ID")" = 20261203
    docker rm -v "$ID" >/dev/null
done
test "$(docker network inspect --format '{{index .Labels "ccpc.endpoint.lab"}}' "$NET")" = 20261203
docker network rm "$NET" >/dev/null
test "$(snapshot)" = "$BEFORE"
test "$(ls /sys/class/net)" = lo
echo "PASS: Disposable test objects removed; recovery services unchanged"
echo "PASS: ENDPOINT REPLACEMENT AND REVERSAL REHEARSAL"
