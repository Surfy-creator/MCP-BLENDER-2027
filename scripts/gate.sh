#!/usr/bin/env bash
# Batch gate: format, lint, tests (Rust + add-on), Blender integration, audit, no-egress check.
# Env: BLENDER_EXE (enables the Blender tests), PYTHON (add-on tests; default: Blender's own).
# Prints one line per step and a final `GATE <pass|fail> passed=N failed=N skipped=N`.
set -u
cd "$(dirname "$0")/.."
pass=0; fail=0; skip=0; failed_steps=""

step() {
  local name=$1; shift
  if "$@" >".gate-$name.log" 2>&1; then echo "PASS $name"; pass=$((pass+1)); rm -f ".gate-$name.log"
  else echo "FAIL $name (see .gate-$name.log)"; fail=$((fail+1)); failed_steps="$failed_steps $name"; fi
}
skip_step() { echo "SKIP $1 ($2)"; skip=$((skip+1)); }

if [ -z "${PYTHON:-}" ] && [ -n "${BLENDER_EXE:-}" ]; then
  PYTHON=$(ls "$(dirname "$BLENDER_EXE")"/*/python/bin/python* 2>/dev/null | head -n 1)
fi
PYTHON=${PYTHON:-python3}

no_egress() {
  # The add-on and the server must not contain network-client or URL code (spec S6).
  [ -f addon/bmcp/__init__.py ] && [ -f Cargo.lock ] \
  && ! grep -rnE --include='*.py' '(import|from) +(urllib|requests|http|ftplib|webbrowser|smtplib|xmlrpc)\b|create_connection|\.connect\(' addon/bmcp \
  && ! grep -nE '^name = "(reqwest|hyper|ureq|curl|attohttpc|isahc)"' Cargo.lock
}

step fmt cargo fmt --check
step clippy cargo clippy --all-targets -- -D warnings
step test cargo test --quiet
step addon-test "$PYTHON" -I -m unittest discover -s addon/tests
if [ -n "${BLENDER_EXE:-}" ]; then step blender-test cargo test --quiet -- --ignored
else skip_step blender-test "BLENDER_EXE not set"; fi
if command -v cargo-audit >/dev/null; then step audit cargo audit --deny warnings
else skip_step audit "cargo-audit not installed"; fi
step no-egress no_egress
if command -v gitleaks >/dev/null; then step secrets gitleaks detect --no-banner --redact
else skip_step secrets "gitleaks not installed"; fi
if command -v ruff >/dev/null; then step addon-lint ruff check addon
else skip_step addon-lint "ruff not installed"; fi

[ $fail -eq 0 ] && verdict=pass || verdict=fail
echo "GATE $verdict passed=$pass failed=$fail skipped=$skip${failed_steps:+ failed_steps:$failed_steps}"
[ $fail -eq 0 ]
