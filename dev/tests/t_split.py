import bpy, importlib.util, numpy as np, shutil
import os, tempfile
SHEET=os.path.join(tempfile.gettempdir(),"sheet.png").replace(os.sep,"/")
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
RUN="bf-test-split"; shutil.rmtree(bfm._bf().run_dir(RUN), ignore_errors=True)
# sheet: T-pose front (wide, with separate hat) | side (narrow) on white, plus a tiny noise blob
H,W=600,1000; rgba=np.ones((H,W,4),np.float32)
def rect(y0,y1,x0,x1,c): rgba[y0:y1,x0:x1,:3]=c
c=(0.3,0.5,0.7)
rect(50,300,180,220,c); rect(300,330,60,340,c); rect(330,400,170,230,c)  # legs, arms (tpose), head
rect(410,425,175,225,c)  # hat, separated by a gap
rect(50,400,650,700,c); rect(330,400,640,720,c)  # side figure
rect(500,503,900,903,c)  # noise speck
img=bpy.data.images.new("s",W,H,alpha=True); img.pixels.foreach_set(rgba.ravel()); img.filepath_raw=SHEET; img.file_format='PNG'; img.save()
r=bfm.reference_split(RUN,SHEET); print(r)
out=[[-0.7,0],[0.7,0],[0.7,1.8],[-0.7,1.8]]
plan={"subject":"character","dimensions_m":{"width":1.4,"depth":0.35,"height":1.8},"parts":[{"name":"body","technique":"skin","bbox_m":[[-0.7,-0.17,0],[0.7,0.17,1.8]]}],
 "identity_traits":{"t-pose":["body"]},"outlines":{"front":out,"side":[[-0.17,0],[0.17,0],[0.17,1.8],[-0.17,1.8]]}}
print(bfm.save_plan(RUN,plan)["ok"])
v=r["views"]
print(bfm.reference_import(RUN,"front",v[0]["path"]))
print(bfm.reference_import(RUN,"side",v[1]["path"]))
print(bfm.reference_consistency(RUN))
