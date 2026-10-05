PY=${PY:?set PY to a Python 3.13 with bpy}; T=${T:-$($PY -c "import tempfile;print(tempfile.gettempdir().replace(chr(92),chr(47)))")}; S=$BF_SCRIPTS/bf_openrouter.py
export XDG_CONFIG_HOME=$T/bfcfg5 APPDATA=$T/bfcfg5 BLENDERFLOW_OPENROUTER_BASE=http://127.0.0.1:8771; rm -rf $T/bfcfg5 $T/bfr5
$PY $(dirname "$0")/mock_or.py 8771 $T/mockc/a.png $T/orlog5 & M=$!; sleep 1
$PY $S set use_openrouter true >/dev/null; mkdir -p $T/bfcfg5/blenderflow; echo '{"key":"sk-or-test-KEY"}' > $T/bfcfg5/blenderflow/credentials.json
$PY $S generate --run-dir $T/bfr5 --task redraw_side --out $T/bfr5/side.png --ref $T/rs/photo_01.png --ref $T/rs/photo_02.png --subject "adult white-tailed deer buck" --aspect 1.3 | grep -E '"ok"|model|aspect'
$PY $S generate --run-dir $T/bfr5 --task redraw_side --out $T/bfr5/x.png --ref $T/rs/photo_01.png | grep error
$PY $S generate --run-dir $T/bfr5 --task redraw_front --out $T/bfr5/front.png --ref $T/bfr5/side.png --ref $T/rs/photo_02.png --subject "adult white-tailed deer buck" --aspect 0.45 | grep -E '"ok"|aspect'
$PY $S generate --run-dir $T/bfr5 --task reference_front --out $T/bfr5/y.png | grep error
grep images $T/orlog5 | $PY -c "import sys,json;[print(json.loads(l)['body']['aspect_ratio'], json.loads(l)['body']['input_references'], json.loads(l)['body']['prompt'][:110]) for l in sys.stdin]"
# the user's own (3/4) image as the primary reference: side, front, top and a face close-up (t_likeness makes it)
U=$T/blenderflow/bf-test-likeness/reference/user_ref.png
$PY $S generate --run-dir $T/bfr5 --task redraw_side --ref-kind design --ref $U --subject "stylised cartoon snail" --aspect 1.2 --out $T/bfr5/u_side.png | grep -E '"ok"'
$PY $S generate --run-dir $T/bfr5 --task redraw_front --ref-kind design --ref $U --ref $T/bfr5/u_side.png --subject "stylised cartoon snail" --out $T/bfr5/u_front.png | grep -E '"ok"'
$PY $S generate --run-dir $T/bfr5 --task redraw_top --ref-kind design --ref $U --subject "stylised cartoon snail" --out $T/bfr5/u_top.png | grep -E '"ok"'
$PY $S generate --run-dir $T/bfr5 --task detail_closeup --ref-kind design --ref $U --subject "stylised cartoon snail" --detail "face and eyes" --out $T/bfr5/u_face.png | grep -E '"ok"'
$PY $S generate --run-dir $T/bfr5 --task redraw_side --ref-kind design --original-design --ref $U --subject "snail" --out $T/bfr5/u_orig.png | grep -E '"ok"'
$PY - "$U" "$T/orlog5" "$T/bfr5" <<'PYEOF'
import hashlib, json, os, sys
u, log, d = sys.argv[1:4]
want = hashlib.sha256(open(u, "rb").read()).hexdigest()
rows = [json.loads(l) for l in open(log) if '"/api/v1/images"' in l][-5:]
orig = rows.pop()["body"]["prompt"]
assert "ORIGINAL character" in orig and "very same subject" not in orig and "Do not reproduce" in orig, orig[:200]
exp = [("SIDE", 1), ("FRONT", 2), ("TOP", 1), ("close-up of its face and eyes", 1)]
for r, (word, n) in zip(rows, exp):
    b = r["body"]
    assert r["ref_sha256"][0] == want, "first reference is not the user's image"
    assert len(r["ref_sha256"]) == n == b["input_references"], (word, r["ref_sha256"])
    assert "user's own picture" in b["prompt"] and word in b["prompt"], b["prompt"][:200]
    assert "Neutral standing pose" not in b["prompt"], "design mode must keep the gesture"
for f in ("u_side", "u_front", "u_top", "u_face"):
    assert os.path.exists(os.path.join(d, f + ".png")) and os.path.exists(os.path.join(d, f + ".prompt.txt")), f
print("user-ref ok")
PYEOF
kill $M
