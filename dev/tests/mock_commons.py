import http.server, json, urllib.parse, sys, os, tempfile
PNG=open(os.path.join(tempfile.gettempdir(),"mockc","a.png"),"rb").read(); port=int(sys.argv[1]); base=f"http://127.0.0.1:{port}"
def page(i,t,w,h,mime="image/png"):
    return {"pageid":i,"ns":6,"title":f"File:{t}","index":i,"imageinfo":[{"thumburl":f"{base}/img/{t}","url":f"{base}/img/{t}","descriptionurl":f"https://commons.wikimedia.org/wiki/File:{t}",
      "width":w,"height":h,"mime":mime,"extmetadata":{"LicenseShortName":{"value":"CC BY-SA 4.0"},"Artist":{"value":"<a href='x'>Jane Doe</a>"},"ImageDescription":{"value":"White-tailed <b>deer</b> buck, side view"}}}]}
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        u=urllib.parse.urlparse(self.path); q=urllib.parse.parse_qs(u.query)
        if u.path=="/w/api.php":
            assert "filetype:bitmap" in q["gsrsearch"][0] and "User-Agent" in self.headers
            body={"query":{"pages":{"1":page(1,"Deer1.png",2000,1500),"2":page(2,"Tiny.png",300,200),"3":page(3,"Drawing.svg",2000,2000,"image/svg+xml"),"4":page(4,"Deer2.png",1600,1200)}}}
            b=json.dumps(body).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b); return
        if u.path.startswith("/img/"):
            self.send_response(200); self.send_header("Content-Type","image/png"); self.end_headers(); self.wfile.write(PNG); return
        if u.path=="/page.html":
            self.send_response(200); self.send_header("Content-Type","text/html"); self.end_headers(); self.wfile.write(b"<html></html>"); return
        self.send_response(404); self.end_headers()
    def log_message(self,*a): pass
http.server.HTTPServer(("127.0.0.1",port),H).serve_forever()
