import bpy, importlib.util, os, shutil, time
S=os.environ["BF_SCRIPTS"]
spec = importlib.util.spec_from_file_location("bf_blender", S+"/bf_blender.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
RUN="bf-test-gallery"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
g = bf.gallery(RUN, open_browser=False)
assert g["images"] == 0 and "No images yet" in open(g["path"], encoding="utf-8").read(), g
im = bpy.data.images.new("g", 8, 8)
for sub, name in (("reference", "gen_front.png"), ("review", "gate1_silhouettes.png"), ("steps", "blockout_1.png")):
    im.filepath_raw = os.path.join(bf.run_dir(RUN, sub), name); im.file_format = 'PNG'; im.save(); time.sleep(0.05)
open(os.path.join(bf.run_dir(RUN, "reference"), "gen_front.prompt.txt"), "w", encoding="utf-8").write("a <snail> & stalks")
open(os.path.join(bf.run_dir(RUN), "log.md"), "w", encoding="utf-8").write("# log\n- M1 plan done\n")
g = bf.gallery(RUN, open_browser=False)
h = open(g["path"], encoding="utf-8").read()
assert g["images"] == 3 and not g["opened"], g
for s in ('src="reference/gen_front.png"', 'src="review/gate1_silhouettes.png"', 'src="steps/blockout_1.png"',
          "a &lt;snail&gt; &amp; stalks", "M1 plan done", 'http-equiv=refresh content="5"'):
    assert s in h, s
assert not os.path.exists(os.path.join(bf.run_dir(RUN), ".gallery_opened"))
print("gallery OK", g["path"])
