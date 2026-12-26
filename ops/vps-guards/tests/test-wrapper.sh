#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d "$root/tests/.guard-test.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/logger" <<'LOGGER'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$LOGFILE"
LOGGER
chmod +x "$tmp/logger"
export PATH="$tmp:$PATH" LOGFILE="$tmp/log" SECRET_TEST_VALUE='do-not-log-this-value' TMPDIR="$tmp"
set +e
"$root/bin/run-remote-guarded" -- bash -c 'exit 37'
status=$?
set -e
[[ $status == 37 ]]
"$root/bin/run-remote-guarded" --stdin-python <<'PY'
print('stdin works')
PY
! compgen -G "$tmp/run-remote-guarded.*" >/dev/null
set +e
"$root/bin/run-remote-guarded" --timeout 1 --kill-after 1 -- bash -c 'sleep 60 & echo $! > "$1"; wait' _ "$tmp/child"
status=$?
set -e
[[ $status == 124 ]]
pid=$(cat "$tmp/child")
if kill -0 "$pid" 2>/dev/null; then
 [[ $(awk '{print $3}' "/proc/$pid/stat") == Z ]]
fi
! grep -q "$SECRET_TEST_VALUE" "$LOGFILE"
echo 'wrapper tests passed'
