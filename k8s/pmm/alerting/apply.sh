#!/bin/bash
# Applies PMM's Grafana alerting objects in this directory through the
# provisioning API. Runs curl INSIDE the pmm pod, where the admin password is
# already in the environment; nothing secret passes through this machine.
# PMM keeps these in its own database (not GitOps): re-run after a PMM
# reinstall or data loss. Safe to re-run.
#
# Routing: PMM's default policy stays on the "empty" receiver. Only alerts
# labelled notify=homelab go to the cluster Alertmanager, which routes them by
# their severity label like every other alert.
# PMM's four built-in rules are file-provisioned (rewritten at every PMM
# start, not editable), so they are routed by the label they already carry,
# pmm_provisioned=1, instead of by adding notify=homelab to them.
set -euo pipefail
cd "$(dirname "$0")"
call() { # call METHOD PATH [FILE]
  kubectl exec -i -n pmm pmm-0 -c pmm -- bash -c '
    umask 077; f=$(mktemp -p /dev/shm); k=$(mktemp -p /dev/shm); trap "rm -f $f $k" EXIT
    cat > $f; printf "user = \"admin:%s\"\n" "$PMM_ADMIN_PASSWORD" > $k
    args=(-sk -K $k -o /dev/null -w "%{http_code}" -X "$1" -H "Content-Type: application/json" -H "X-Disable-Provenance: true")
    [ -s $f ] && args+=(-d @$f)
    curl "${args[@]}" "https://127.0.0.1:8443/graph/api/$2"' _ "$1" "$2" < "${3:-/dev/null}"
}
upsert() { # upsert COLLECTION UID FILE
  code=$(call PUT "$1/$2" "$3"); [ "$code" = 404 ] && code=$(call POST "$1" "$3"); echo "$1/$2: $code"
  [[ "$code" =~ ^20 ]]
}
code=$(call GET folders/homelab-alerts); [ "$code" = 200 ] || { code=$(call POST folders folder.json); }; echo "folder: $code"
upsert v1/provisioning/contact-points homelab-alertmanager contact-point.json
echo "policies: $(call PUT v1/provisioning/policies policies.json)"
for r in rule-*.json; do upsert v1/provisioning/alert-rules "$(jq -r .uid "$r")" "$r"; done
