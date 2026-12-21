#!/bin/sh
# Run only against an isolated synthetic Recorder database, using the cached ARM64 image.
set -eu
ROOT=$(git rev-parse --show-toplevel)
OUT=${1:?new SSD output directory required}
case "$OUT" in /Volumes/Samsung_SSD/*) ;; *) exit 2 ;; esac
mkdir "$OUT"
mkdir -p "$OUT/custom_components/ha_entity_renamer"
cp "$ROOT"/custom_components/ha_entity_renamer/*.py "$OUT/custom_components/ha_entity_renamer/"
cp "$ROOT/tests/native_statistics_worker.py" "$OUT/worker.py"
python3 - "$ROOT" "$OUT" <<'PYMANIFEST'
import hashlib, json, pathlib, subprocess, sys
root, out = map(pathlib.Path, sys.argv[1:])
hash_file = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
manifest = {'source_head': subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip(),
            'source_dirty': bool(subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'])),
            'mode': 'history_continuity', 'worker_sha256': hash_file(out / 'worker.py'),
            'component': {p.name: hash_file(p) for p in sorted((out / 'custom_components/ha_entity_renamer').glob('*.py'))}}
assert not manifest['source_dirty']
(out / 'source.json').write_text(json.dumps(manifest, sort_keys=True))
PYMANIFEST
docker run --rm --pull=never --platform linux/arm64 --cpus=2 --memory=1g --memory-swap=1g --network=none --entrypoint python -v "$OUT:/work" ghcr.io/home-assistant/home-assistant:2026.11.1 -B /work/worker.py --history-continuity
