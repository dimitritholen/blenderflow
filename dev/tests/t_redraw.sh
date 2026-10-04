PY=${PY:?set PY to a Python 3.13 with bpy}; T=${T:-$($PY -c "import tempfile;print(tempfile.gettempdir().replace(chr(92),chr(47)))")}; S=$BF_SCRIPTS/bf_openrouter.py
export XDG_CONFIG_HOME=$T/bfcfg5 APPDATA=$T/bfcfg5 BLENDERFLOW_OPENROUTER_BASE=http://127.0.0.1:8771; rm -rf $T/bfcfg5 $T/bfr5
$PY $(dirname "$0")/mock_or.py 8771 $T/mockc/a.png $T/orlog5 & M=$!; sleep 1
$PY $S set use_openrouter true >/dev/null; mkdir -p $T/bfcfg5/blenderflow; echo '{"key":"sk-or-test-KEY"}' > $T/bfcfg5/blenderflow/credentials.json
$PY $S generate --run-dir $T/bfr5 --task redraw_side --out $T/bfr5/side.png --ref $T/rs/photo_01.png --ref $T/rs/photo_02.png --subject "adult white-tailed deer buck" --aspect 1.3 | grep -E '"ok"|model|aspect'
$PY $S generate --run-dir $T/bfr5 --task redraw_side --out $T/bfr5/x.png --ref $T/rs/photo_01.png | grep error
$PY $S generate --run-dir $T/bfr5 --task redraw_front --out $T/bfr5/front.png --ref $T/bfr5/side.png --ref $T/rs/photo_02.png --subject "adult white-tailed deer buck" --aspect 0.45 | grep -E '"ok"|aspect'
$PY $S generate --run-dir $T/bfr5 --task reference_front --out $T/bfr5/y.png | grep error
grep images $T/orlog5 | $PY -c "import sys,json;[print(json.loads(l)['body']['aspect_ratio'], json.loads(l)['body']['input_references'], json.loads(l)['body']['prompt'][:110]) for l in sys.stdin]"
kill $M
