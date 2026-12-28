#!/bin/bash
# Run every test in its own process, eight at a time.
cd "$(dirname "$0")" || exit 1
PY=.venv/Scripts/python.exe
OUT="$(mktemp -d)"; export PY OUT
$PY -m pytest --collect-only -q -p no:cacheprovider | tr -d '\r' | grep '::' > "$OUT/list"
total=$(wc -l < "$OUT/list")
[ "$total" -gt 0 ] || { echo "no tests found"; exit 1; }
xargs -P 8 -I{} bash -c 'n=$(echo "{}" | sed "s/.*:://"); timeout 120 $PY -m pytest -q --tb=short -p no:cacheprovider --basetemp="$(cygpath -m "$OUT")/$n" "{}" > "$OUT/$n.log" 2>&1 && echo "pass $n" || { echo "FAIL $n"; cat "$OUT/$n.log"; }' < "$OUT/list" | tee "$OUT/results"
passed=$(grep -c '^pass ' "$OUT/results")
echo "$passed of $total passed"
[ "$passed" = "$total" ] && rm -rf "$OUT"
[ "$passed" = "$total" ]
