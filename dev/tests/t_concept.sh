PY=${PY:?set PY to a Python 3.13 with bpy}; T=${T:-$($PY -c "import tempfile;print(tempfile.gettempdir().replace(chr(92),chr(47)))")}; S=$BF_SCRIPTS/bf_openrouter.py
export XDG_CONFIG_HOME=$T/bfcfg3 APPDATA=$T/bfcfg3 BLENDERFLOW_OPENROUTER_BASE=http://127.0.0.1:8770; rm -rf $T/bfcfg3 $T/bfr3
$PY $(dirname "$0")/mock_or.py 8770 $T/blenderflow/bf-test-ref/reference/gen_front.png $T/orlog4 & M=$!; sleep 1
$PY $S set use_openrouter true >/dev/null; mkdir -p $T/bfcfg3/blenderflow; echo '{"key":"sk-or-test-KEY"}' > $T/bfcfg3/blenderflow/credentials.json
$PY $S generate --run-dir $T/bfr3 --task concept_shot --plan $T/blenderflow/bf-test-scene/plan.json --out $T/bfr3/concept.png | head -6
$PY $S generate --run-dir $T/bfr3 --task reference_front --plan $T/blenderflow/bf-test-scene/plan.json --out $T/bfr3/x.png | head -3
tail -1 $T/orlog4 | cut -c1-500; kill $M
