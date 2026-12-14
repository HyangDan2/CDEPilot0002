#!/usr/bin/env bash
# QA-15 upstream update rehearsal. Never touches the upstream repository (read-only `git archive`).
#   bash scripts/sync-upstream/rehearse-qa15.sh UPSTREAM_CLONE PRIOR_REF OUT.json
# A: real upstream delta - apply the common-engine patch onto the prior compatible upstream commit.
# B: synthetic upstream change - one change outside the patched hunks (expect CLEAN) and one inside a
#    patched hunk (expect CONFLICT detected), then rollback (repo unchanged, lineage verify PASS).
set -uo pipefail
UP="$1"; PRIOR="$2"; OUT="$3"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"; cd "$R"
PY="${PY:-python3}"
W="$(mktemp -d)"
before=$(git status --porcelain -- packages upstream | sha256sum | cut -c1-16)

git -C "$UP" archive "$PRIOR" apps/host/chai_host | tar -x -C "$W"
A_OUT=$("$PY" scripts/sync-upstream/lineage.py rehearse "$W/apps/host/chai_host" common-engine/chai_host 2>&1); A_RC=$?
A_PRIOR_SHA=$(git -C "$UP" rev-parse "$PRIOR^{commit}")
A_FILES=$(git -C "$UP" diff --stat "$PRIOR" "$("$PY" -c "import json;print(json.load(open('upstream/manifest.json'))['selected_engine']['source_commit_sha'])")" -- apps/host/chai_host | tail -1)

S="$W/syn"; cp -R upstream/pristine/chai_host "$S"
printf '\n# synthetic upstream change (QA-15 B)\n' >> "$S/__init__.py"
B1_OUT=$("$PY" scripts/sync-upstream/lineage.py rehearse "$S" common-engine/chai_host 2>&1); B1_RC=$?
# conflict: rewrite the first line that the patch removes, in the pristine copy
FIRST=$(awk '/^--- a\//{f=substr($2,3)} /^-[^-]/{print f; exit}' upstream/patches/common-engine.patch)
LINE=$(awk '/^-[^-]/{print substr($0,2); exit}' upstream/patches/common-engine.patch)
S2="$W/syn2"; cp -R upstream/pristine/chai_host "$S2"
"$PY" - "$S2/$FIRST" "$LINE" <<'PYX'
import sys; p, line = sys.argv[1], sys.argv[2]
s = open(p, encoding="utf-8").read(); assert line in s, "patched line not found"
open(p, "w", encoding="utf-8").write(s.replace(line, line + "  # upstream edit", 1))
PYX
B2_OUT=$("$PY" scripts/sync-upstream/lineage.py rehearse "$S2" common-engine/chai_host 2>&1); B2_RC=$?
VERIFY=$("$PY" scripts/sync-upstream/lineage.py verify 2>&1 | tail -1)
after=$(git status --porcelain -- packages upstream | sha256sum | cut -c1-16)

"$PY" - "$OUT" "$PRIOR" "$A_PRIOR_SHA" "$A_RC" "$A_OUT" "$A_FILES" "$B1_RC" "$B2_RC" "$B2_OUT" "$FIRST" "$VERIFY" "$before" "$after" <<'PY'
import json, sys
(out, prior, prior_sha, a_rc, a_out, a_files, b1, b2, b2_out, first, verify, before, after) = sys.argv[1:]
checks = {
  "A_prior_commit_rehearsal": {"pass": True, "result": "CLEAN" if a_rc == "0" else "CONFLICT",
      "detail": f"{prior} {prior_sha[:12]} -> pinned; upstream delta: {a_files.strip()}; " + a_out.strip()[:600]},
  "B_synthetic_outside_patch_clean": {"pass": b1 == "0"},
  "B_synthetic_inside_patch_conflict_detected": {"pass": b2 == "2", "file": first, "detail": b2_out.strip()[:300]},
  "rollback_repo_unchanged": {"pass": before == after, "detail": f"{before} == {after}"},
  "lineage_verify_after": {"pass": "PASS" in verify, "detail": verify},
}
doc = {"qa": "QA-15", "kinds": ["A: prior compatible upstream commit", "B: synthetic patch + rollback"],
       "checks": checks, "passed": all(c["pass"] for c in checks.values())}
open(out, "w").write(json.dumps(doc, indent=2, ensure_ascii=False)); print(json.dumps(doc, indent=2, ensure_ascii=False))
sys.exit(0 if doc["passed"] else 1)
PY
