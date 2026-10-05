#!/usr/bin/env bash
# Runs every blenderflow helper test headless. Needs:
#   PY          a Python 3.13 with the bpy module (pip/uv: bpy==5.2.2)
#   BF_SCRIPTS  path to the repo's scripts/ directory
# Order matters: t_ref creates images that later tests reuse, and t_likeness the user image t_redraw.sh sends.
set -u
: "${PY:?set PY}"; : "${BF_SCRIPTS:?set BF_SCRIPTS}"
case $PY in */*) PY=$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY");; esac; export PY
export BF_SCRIPTS=$(cd "$BF_SCRIPTS" && (pwd -W 2>/dev/null || pwd))
cd "$(dirname "$0")"
export T=$("$PY" -c "import tempfile;print(tempfile.gettempdir().replace(chr(92),chr(47)))")
for t in t_model t_ref t_organic t_parts t_perf t_split t_partview t_part_assembly t_silhouette t_likeness t_gallery t_symmetry t_deform t_budget t_bake_high t_reviewlight t_scene t_gait t_assets; do
  r=$("$PY" "$t.py" 2>&1 | grep -E "Traceback|Error:" | grep -v -E "EGL|ERROR Draco|ERROR MeshOpt" | head -3)
  echo "== $t ${r:-OK}"
done
mkdir -p $T/mockc && cp $T/blenderflow/bf-test-ref/reference/gen_front.png $T/mockc/a.png
echo "== OpenRouter (mock)"; bash t_or.sh 2>&1 | grep -E "challenge ok|Traceback"
echo "== concept_shot (mock)"; bash t_concept.sh 2>&1 | grep -c '"ok": true'
echo "== research (mock Commons)"
"$PY" mock_commons.py 8780 & M=$!; sleep 1
BLENDERFLOW_COMMONS_API=http://127.0.0.1:8780/w/api.php "$PY" "$BF_SCRIPTS/bf_research.py" commons --query "deer side" --out-dir $T/rs --limit 5 | grep -c '"file"'
kill $M
R=$(bash t_redraw.sh 2>&1)
echo "== redraw (mock)"; echo "$R" | grep -c '"ok": true'
echo "== redraw from the user's image (mock) $(echo "$R" | grep -q 'user-ref ok' && echo OK || echo FAIL)"
