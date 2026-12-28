#!/usr/bin/env bash
# Fast checks that must pass before saying work is done. Keep under ~2 minutes.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
fail=0
run() {
  echo "== $1"
  if ! eval "$2"; then echo "FAIL: $1"; fail=1; fi
}

run "main worker syntax" "node --check cloudflare-main/worker.js"
run "main worker bundles (esbuild)" "npx --yes esbuild cloudflare-main/worker.js --bundle --outfile=/dev/null --platform=neutral --format=esm --log-level=error"
[ -f worker.js ] && run "root worker syntax" "node --check worker.js"
run "agent typescript bundles" "npx --yes esbuild cloudflare-agent/src/index.ts --bundle --outfile=/dev/null --platform=neutral --format=esm --log-level=error"
run "python syntax (studio + tests)" "python3 -m py_compile studio/*.py tests/*.py"
run "workflow yaml parses" "ruby -ryaml -e 'Dir[\".github/workflows/*.yml\"].each { |f| YAML.load_file(f) }' 2>/dev/null || python3 -c \"
import glob
try:
    import yaml
except ImportError:
    raise SystemExit(0)
for f in glob.glob('.github/workflows/*.yml'):
    yaml.safe_load(open(f))
\""

if [ "$fail" -ne 0 ]; then
  echo "CHECKS FAILED"
  exit 1
fi
echo "ALL CHECKS PASSED"
