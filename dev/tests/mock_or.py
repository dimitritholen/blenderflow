import http.server, json, base64, hashlib, sys, urllib.parse, os
MODELS={"data":[
 {"id":"google/gemini-3-pro-image","created":1781754054,"architecture":{"input_modalities":["image","text"],"output_modalities":["image","text"]},"supported_parameters":{"resolution":{"type":"enum","values":["1K","2K","4K"]},"aspect_ratio":{"type":"enum","values":["1:1","2:3","3:2","3:4","4:3","4:5","5:4","9:16","16:9","21:9"]},"n":{"type":"range","min":1,"max":1},"input_references":{"type":"range","min":0,"max":14}}},
 {"id":"recraft/recraft-v4-styles","created":1787742458,"architecture":{"input_modalities":["text","image"],"output_modalities":["image"]},"supported_parameters":{"input_references":{"type":"range","min":1,"max":10}}},
 {"id":"recraft/recraft-v4.1-flash","created":1790177946,"architecture":{"input_modalities":["text"],"output_modalities":["image"]},"supported_parameters":{"aspect_ratio":{"type":"enum","values":["1:1","4:3","3:4","16:9","9:16","auto"]}}},
 {"id":"recraft/recraft-v4-vector","created":1778707333,"architecture":{"input_modalities":["text","image"],"output_modalities":["image"]},"supported_parameters":{"output_format":{"type":"enum","values":["svg"]},"input_references":{"type":"range","min":0,"max":1}}},
 {"id":"bytedance-seed/seedream-5-0-flash","created":1790889880,"architecture":{"input_modalities":["text","image"],"output_modalities":["image"]},"supported_parameters":{"aspect_ratio":{"type":"enum","values":["1:1","1:2","2:3","3:4","auto"]},"input_references":{"type":"range","min":0,"max":14},"seed":{"type":"boolean"}}}
]}
if os.environ.get("MOCK_NO_PREF"): MODELS["data"]=[m for m in MODELS["data"] if not m["id"].startswith("google")]
PRICES={"recraft/recraft-v4.1-flash":0.01,"bytedance-seed/seedream-5-0-flash":0.02,"google/gemini-3-pro-image":0.13,"recraft/recraft-v4-styles":0.04}
PNG=open(sys.argv[2],"rb").read()
LOG=sys.argv[3]
class H(http.server.BaseHTTPRequestHandler):
    def _j(self,code,obj):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        p=urllib.parse.urlparse(self.path).path
        if p=="/api/v1/images/models": return self._j(200,MODELS)
        if p.startswith("/api/v1/images/models/") and p.endswith("/endpoints"):
            mid=p[len("/api/v1/images/models/"):-len("/endpoints")]
            return self._j(200,{"id":mid,"endpoints":[{"pricing":[{"billable":"output_image","unit":"image","cost_usd":PRICES.get(mid,0.5)}]}]})
        if p=="/api/v1/key":
            ok=self.headers.get("Authorization")=="Bearer sk-or-test-KEY"
            return self._j(200 if ok else 401, {"data":{"label":"t","limit":None,"usage":0.1}} if ok else {"error":{"message":"bad key"}})
        self._j(404,{})
    def do_POST(self):
        n=int(self.headers.get("Content-Length",0)); body=json.loads(self.rfile.read(n) or b"{}")
        p=urllib.parse.urlparse(self.path).path
        refs=[hashlib.sha256(base64.b64decode(r["image_url"]["url"].split(",",1)[1])).hexdigest() for r in body.get("input_references") or []]
        with open(LOG,"a") as fh: fh.write(json.dumps({"path":p,"auth":self.headers.get("Authorization"),"body":{k:(v if k!="input_references" else len(v)) for k,v in body.items()},"ref_sha256":refs})+"\n")
        if p=="/api/v1/auth/keys":
            return self._j(200,{"key":"sk-or-test-KEY","user_id":"u1"}) if body.get("code")=="abc123" else self._j(403,{"error":{"message":"Invalid code"}})
        if p=="/api/v1/images":
            if body.get("prompt","").startswith("FAIL"): return self._j(502,{"error":{"message":"upstream"}})
            return self._j(200,{"data":[{"b64_json":base64.b64encode(PNG).decode(),"media_type":"image/png"}],"usage":{"cost":PRICES.get(body["model"],0.5)}})
        self._j(404,{})
    def log_message(self,*a): pass
http.server.HTTPServer(("127.0.0.1",int(sys.argv[1])),H).serve_forever()
