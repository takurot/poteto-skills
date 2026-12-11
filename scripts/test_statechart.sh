#!/usr/bin/env bash
# Run the statechart test suite against the committed, generated Skill.
#
# The suite lives inside the converted Skill, and CI's unit tests never run it.
# This copies the Skill to a temporary directory (the tests write there and
# install fast-check), then runs it with Node's test runner.
#
#   scripts/test_statechart.sh [--host claude-code|codex] [--tlc] [--lean]
#
# Default: the tests that need no external tool. Tests that need an external
# tool skip silently, so --tlc and --lean turn their skips into failures:
#   --tlc   also run the TLC tests. Uses TLA2TOOLS, or downloads the jar that
#           the Skill pins in run.ts and checks its sha256.
#   --lean  also run the live Lean tests. Uses LEAN_SYSROOT, or the toolchain
#           that elan installed. The version must match the one the Skill pins.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
hosts=(claude-code codex)
with_tlc=0
with_lean=0

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }
die() { echo "test_statechart: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case $1 in
    --host) [ $# -ge 2 ] || die "--host needs a value"; hosts=("$2"); shift ;;
    --tlc) with_tlc=1 ;;
    --lean) with_lean=1 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
  shift
done

skill_dir() {
  case $1 in
    claude-code) echo "$root/skills/claude-code/skills/statechart" ;;
    codex) echo "$root/skills/codex/statechart" ;;
    *) die "unknown host: $1" ;;
  esac
}

command -v node >/dev/null || die "node is required (22.18 to 22.x, or 23.6 or later)"
node -e '
  const [a, b] = process.versions.node.split(".").map(Number);
  process.exit(a >= 24 || (a === 23 && b >= 6) || (a === 22 && b >= 18) ? 0 : 1);
' || die "Node $(node --version) is too old: need 22.18 to 22.x, or 23.6 or later"
command -v npm >/dev/null || die "npm is required to install fast-check"

sha256() {
  if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# The jar's URL and checksum come from the Skill itself so there is one pin.
resolve_tlc() {
  local run_ts=$1 url sum jar
  if [ -n "${TLA2TOOLS:-}" ]; then
    [ -f "$TLA2TOOLS" ] || die "TLA2TOOLS is not a file: $TLA2TOOLS"
    return
  fi
  url=$(grep -o 'url=[^],]*' "$run_ts" | head -n1 | cut -d= -f2-)
  sum=$(grep -o 'sha256:[0-9a-f]\{64\}' "$run_ts" | head -n1 | cut -d: -f2)
  [ -n "$url" ] && [ -n "$sum" ] || die "cannot read the pinned TLC jar from $run_ts"
  jar=${XDG_CACHE_HOME:-$HOME/.cache}/poteto-skills/tla2tools-$sum.jar
  if [ ! -f "$jar" ] || [ "$(sha256 "$jar")" != "$sum" ]; then
    mkdir -p "$(dirname "$jar")"
    curl --fail --silent --show-error --location --output "$jar.part" "$url"
    [ "$(sha256 "$jar.part")" = "$sum" ] || { rm -f "$jar.part"; die "checksum mismatch for $url"; }
    mv "$jar.part" "$jar"
  fi
  export TLA2TOOLS=$jar
}

resolve_lean() {
  local toolchain_ts=$1 want have
  want=$(grep -o 'lean-[0-9]\+\.[0-9]\+\.[0-9]\+' "$toolchain_ts" | head -n1 | sed 's/^lean-//')
  [ -n "$want" ] || die "cannot read the pinned Lean version from $toolchain_ts"
  LEAN_SYSROOT=${LEAN_SYSROOT:-$HOME/.elan/toolchains/leanprover--lean4---v$want}
  [ -x "$LEAN_SYSROOT/bin/lean" ] || die "no lean at $LEAN_SYSROOT/bin/lean (elan toolchain install leanprover/lean4:v$want, or set LEAN_SYSROOT)"
  have=$("$LEAN_SYSROOT/bin/lean" --version)
  case $have in *"$want"*) ;; *) die "LEAN_SYSROOT has '$have', the Skill pins $want" ;; esac
  export LEAN_SYSROOT
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

run_host() {
  local host=$1 src copy log fail skipped
  src=$(skill_dir "$host")
  [ -d "$src/scripts/test" ] || die "$host: no statechart tests at $src/scripts/test"
  [ "$with_tlc" = 0 ] || resolve_tlc "$src/scripts/run.ts"
  if [ "$with_lean" = 1 ]; then
    [ -f "$src/scripts/lean/toolchain.ts" ] || die "$host: this Skill has no Lean mode, so --lean cannot be checked"
    resolve_lean "$src/scripts/lean/toolchain.ts"
  fi

  copy=$work/$host/statechart
  mkdir -p "$work/$host"
  cp -R "$src" "$copy"
  log=$work/$host.log
  echo "== statechart tests ($host)"
  (
    cd "$copy/scripts"
    npm install --no-audit --no-fund --silent
    # macOS reports /var/folders but the real path is /private/var/folders, and
    # the launcher test builds a relative symlink under the temp directory.
    TMPDIR=$(cd "${TMPDIR:-/tmp}" && pwd -P) \
      node --disable-warning=ExperimentalWarning --test --test-reporter=spec test/*.test.ts
  ) >"$log" 2>&1 || true

  grep -E '^(ℹ|✖)' "$log" || { cat "$log"; die "$host: no test summary was printed"; }
  fail=$(sed -n 's/^ℹ fail \([0-9]*\)$/\1/p' "$log")
  skipped=$(sed -n 's/^ℹ skipped \([0-9]*\)$/\1/p' "$log")
  [ -n "$fail" ] || { cat "$log"; die "$host: no test summary was printed"; }
  if [ "$fail" != 0 ]; then
    sed -n '/^✖ failing tests:/,$p' "$log" >&2
    die "$host: $fail test(s) failed"
  fi
  if [ "$with_tlc" = 1 ] && grep -q 'TLA2TOOLS to the path' "$log"; then
    die "$host: --tlc was given but TLC tests were skipped"
  fi
  if [ "$with_lean" = 1 ] && grep -Eq '^﹣ live .*# SKIP$' "$log"; then
    die "$host: --lean was given but live Lean tests were skipped"
  fi
  echo "ok: $host ($skipped skipped)"
}

for host in "${hosts[@]}"; do
  run_host "$host"
done
