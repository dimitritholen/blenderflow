set -u
PY=${PY:?set PY to a Python 3.13 with bpy}; T=${T:-$($PY -c "import tempfile;print(tempfile.gettempdir().replace(chr(92),chr(47)))")}
S=$BF_SCRIPTS/bf_openrouter.py
export XDG_CONFIG_HOME=$T/bfcfg APPDATA=$T/bfcfg; rm -rf $T/bfcfg $T/bfrun $T/orlog; mkdir -p $T/bfrun
export BLENDERFLOW_OPENROUTER_BASE=http://127.0.0.1:8765
unset OPENROUTER_API_KEY
$PY $(dirname "$0")/mock_or.py 8765 $T/blenderflow/bf-test-ref/reference/gen_front.png $T/orlog & MOCK=$!; sleep 1
echo "== status (first run)"; $PY $S status
echo "== generate before enabling"; $PY $S generate --run-dir $T/bfrun --task reference_front --plan $T/blenderflow/bf-test-ref/plan.json --out $T/bfrun/f.png; echo "exit $?"
echo "== set"; $PY $S set use_openrouter true >/dev/null; $PY $S set max_images_per_run 2
echo "== generate without login"; $PY $S generate --run-dir $T/bfrun --task reference_front --plan $T/blenderflow/bf-test-ref/plan.json --out $T/bfrun/f.png | head -3; 
echo "== login prepare"; P=$($PY $S login --prepare); echo "$P"
PORT=$(echo "$P" | $PY -c "import sys,json;print(json.load(sys.stdin)['port'])")
URL=$(echo "$P" | $PY -c "import sys,json;print(json.load(sys.stdin)['url'])")
$PY $S login --wait --no-browser --timeout 20 > $T/login_out.json & W=$!; sleep 1
curl -s "http://127.0.0.1:$PORT/callback?code=abc123" | head -c 120; echo
wait $W; cat $T/login_out.json
echo "== pkce check"; $PY - <<PYEOF
import json,hashlib,base64,urllib.parse
url="$URL"; q=urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
log=[json.loads(l) for l in open('$T/orlog')]
ex=[l for l in log if l['path']=='/api/v1/auth/keys'][0]['body']
v=ex['code_verifier']; ch=base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b'=').decode()
print("challenge ok:", ch==q['code_challenge'][0], q['code_challenge_method'], q['callback_url'], ex['code_challenge_method'])
PYEOF
echo "== perms"; stat -c '%a %n' $T/bfcfg/blenderflow/credentials.json; grep -c sk-or $T/login_out.json
echo "== status --check"; $PY $S status --check
echo "== models"; $PY $S models --task reference_front --costs | head -30
echo "== side models"; $PY $S models --task reference_side | $PY -c "import sys,json;d=json.load(sys.stdin);print(d['chosen'],[r['id'] for r in d['ranking']],d['skipped'])"
echo "== generate front"; $PY $S generate --run-dir $T/bfrun --task reference_front --plan $T/blenderflow/bf-test-ref/plan.json --out $T/bfrun/front.png
echo "== generate side"; $PY $S generate --run-dir $T/bfrun --task reference_side --plan $T/blenderflow/bf-test-ref/plan.json --out $T/bfrun/side.png --ref $T/bfrun/front.png --seed 7 | head -4
echo "== budget"; $PY $S generate --run-dir $T/bfrun --task reference_front --plan $T/blenderflow/bf-test-ref/plan.json --out $T/bfrun/f3.png; echo "exit $?"
$PY $S usage --run-dir $T/bfrun | head -6
echo "== request bodies"; grep images $T/orlog
echo "== prompt"; cat $T/bfrun/side.prompt.txt; echo
echo "== logout"; $PY $S logout
kill $MOCK
echo "== fallback when no preferred model"; MOCK_NO_PREF=1 $PY $(dirname "$0")/mock_or.py 8766 $T/blenderflow/bf-test-ref/reference/gen_front.png $T/orlog2 & M2=$!; sleep 1
BLENDERFLOW_OPENROUTER_BASE=http://127.0.0.1:8766 $PY $S models --task reference_front | $PY -c "import sys,json;d=json.load(sys.stdin);print(d['chosen'],d['ranking'],d['skipped'])"
kill $M2
