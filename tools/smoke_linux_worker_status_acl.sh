#!/usr/bin/env bash
# Verify isolated status publication across real distinct container UIDs.
# This is not a systemd timer or production-deployment test.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
base=${1:-simpleoffice-gedit-worker}
docker image inspect "$base" >/dev/null
work=$(mktemp -d)
nonce="${BASHPID}-${RANDOM}"
image="simpleoffice-worker-status-test:$nonce"
volume="simpleoffice-worker-status-$nonce"
cleanup() {
  docker volume rm "$volume" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -rf -- "$work"
}
trap cleanup EXIT
cp "$root/simpleoffice_linux_worker_readiness.py" "$work/"
cat > "$work/Dockerfile" <<'DOCKER'
ARG BASE
FROM ${BASE}
USER 0:0
COPY --chmod=0444 simpleoffice_linux_worker_readiness.py /opt/simpleoffice-worker/
RUN mkdir /status && touch /status/.seed && chown 10001:20001 /status /status/.seed && chmod 2750 /status && chmod 0640 /status/.seed
USER 10001:20001
DOCKER
docker build --network=none --pull=false --build-arg "BASE=$base" --tag "$image" "$work"
docker volume create "$volume" >/dev/null
role() {
  local user=$1 mount_mode=$2 spec="type=volume,source=$volume,target=/status"
  shift 2
  if [[ $mount_mode == ro ]]; then spec="$spec,readonly"; fi
  docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 32 \
    --user "$user" --mount "$spec" --env SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE=/status/status.json \
    --entrypoint /usr/local/bin/python "$image" "$@"
}
role 10001:20001 rw -c 'import os,stat; s=os.stat("/status"); assert (os.geteuid(),os.getegid(),s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))==(10001,20001,10001,20001,0o2750); assert not os.statvfs("/status").f_flag & os.ST_RDONLY'
reader_code='import errno,json,os,stat
from pathlib import Path
from simpleoffice_linux_worker_readiness import configured_worker_diagnosis
assert (os.geteuid(),os.getegid())==(10002,20001)
assert os.statvfs("/status").f_flag & os.ST_RDONLY
p=Path("/status/status.json")
with p.open("rb") as stream:
    info=os.fstat(stream.fileno()); data=json.load(stream)
assert (info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))==(10001,20001,0o640)
assert configured_worker_diagnosis({"gedit"})[0]=="current"
for path,mode in ((p,"ab"),(p.parent/"unauthorized","xb")):
    try:
        with path.open(mode): raise AssertionError("reader could write")
    except OSError as exc:
        assert exc.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
print(data["checked_at"],info.st_ino)'
last=0; last_inode=0
for n in 1 2 3 4 5 6; do
  role 10001:20001 rw -m simpleoffice_linux_worker_readiness --output /status/status.json
  snapshot=$(role 10002:20001 ro -c "$reader_code")
  read -r checked inode <<< "$snapshot"
  (( checked > last )); [[ $inode != "$last_inode" ]]
  last=$checked; last_inode=$inode
  sleep 1.1
done
role 10003:20003 ro -c 'import os
from pathlib import Path
from simpleoffice_linux_worker_readiness import configured_worker_diagnosis
assert (os.geteuid(),os.getegid())==(10003,20003) and 20001 not in os.getgroups()
try: Path("/status/status.json").read_bytes()
except PermissionError: pass
else: raise AssertionError("outsider could read")
assert configured_worker_diagnosis({"gedit"})==("invalid", {"gedit":"unavailable"})'
sleep 20
role 10002:20001 ro -c 'from simpleoffice_linux_worker_readiness import configured_worker_diagnosis; assert configured_worker_diagnosis({"gedit"})==("expired",{"gedit":"unavailable"})'
role 10001:20001 rw -m simpleoffice_linux_worker_readiness --output /status/status.json
snapshot=$(role 10002:20001 ro -c "$reader_code")
read -r checked inode <<< "$snapshot"
(( checked > last )); [[ $inode != "$last_inode" ]]
echo 'linux_worker_status_acl=pass (six manual CLI writes, distinct UIDs, RO mount, expire/republish; no systemd timer)'
