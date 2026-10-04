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
# 2x2 model sheet (#388): panel frames, grid lines, labels, ears crossing the top frame,
# boots over the bottom frame, and a framed hand inset. Drawn top-down, flipped on save.
GRID=os.path.join(tempfile.gettempdir(),"grid_sheet.png").replace(os.sep,"/")
N=1000; g=np.ones((N,N,4),np.float32)
def r(y0,y1,x0,x1,c): g[y0:y1,x0:x1,:3]=c
def frame(y0,y1,x0,x1,c=0.25,t=2): r(y0,y0+t,x0,x1,c); r(y1-t,y1,x0,x1,c); r(y0,y1,x0,x0+t,c); r(y0,y1,x1-t,x1,c)
fig=(0.3,0.5,0.7); boxes={}
for py,px_ in ((0,0),(0,500),(500,0),(500,500)):
  top,bot,lft,rgt=py+70,py+480,px_+20,px_+480
  for k in range(lft+60,rgt,80): r(top,bot,k,k+1,0.8)          # faint grid
  for k in range(top+60,bot,80): r(k,k+1,lft,rgt,0.8)
  frame(top,bot,lft,rgt)
  for k in range(5): r(py+40,py+55,px_+30+k*14,px_+40+k*14,0.1)   # label glyphs
  cx=px_+250; wide=(px_==0)
  r(top+40,top+90,cx-25,cx+25,fig)                              # head
  r(top-15,top+45,cx-18,cx-8,fig); r(top-15,top+45,cx+8,cx+18,fig)  # ears cross the top frame
  r(top+90,top+260,cx-30,cx+30,fig)                             # torso
  if wide: r(top+100,top+125,cx-200,cx+200,fig)                 # T-pose arms
  r(top+260,bot+6,cx-28,cx-6,fig); r(top+260,bot+6,cx+6,cx+28,fig)  # legs over the bottom frame
  boxes[(py,px_)]=(top-15,bot+6,cx-(200 if wide else 30),cx+(200 if wide else 30))
frame(830,975,30,150); r(860,940,70,110,fig)                    # framed hand inset, bottom-left
img=bpy.data.images.new("g",N,N,alpha=True); img.pixels.foreach_set(g[::-1].ravel()); img.filepath_raw=GRID; img.file_format='PNG'; img.save()
RUN2="bf-test-split-grid"; shutil.rmtree(bfm._bf().run_dir(RUN2), ignore_errors=True)
r2=bfm.reference_split(RUN2,GRID)
assert len(r2["views"])==4 and len(r2["insets"])==1, r2
print({k:r2[k] for k in ("issues","method")}, [(v["row"],v["column"],v["aspect_w_over_h"]) for v in r2["views"]], len(r2["insets"]))
assert [(v["row"],v["column"]) for v in r2["views"]]==[(1,1),(1,2),(2,1),(2,2)]
for v,key in zip(r2["views"],((0,0),(0,500),(500,0),(500,500))):
  y0,y1,x0,x1=boxes[key]; want=(x1-x0)/(y1-y0)
  assert abs(v["aspect_w_over_h"]-want)<0.05*want+0.02, (key,v["aspect_w_over_h"],want)
plan2={"subject":"character","dimensions_m":{"width":1.4,"depth":0.2,"height":1.4},"parts":[{"name":"body","technique":"skin","bbox_m":[[-0.7,-0.1,0],[0.7,0.1,1.4]]}],
 "identity_traits":{"t-pose":["body"]},"outlines":{"front":[[-0.7,0],[0.7,0],[0.7,1.4],[-0.7,1.4]],"side":[[-0.1,0],[0.1,0],[0.1,1.4],[-0.1,1.4]]}}
assert bfm.save_plan(RUN2,plan2)["ok"]
for view,i,key in (("front",0,(0,0)),("side",1,(0,500))):
  o=bfm.reference_import(RUN2,view,r2["views"][i]["path"])
  x0,x1,y0,y1=bfm._bbox_mask(np.load(bfm._ref_dir(RUN2)+f"/{view}_mask.npy"))
  by0,by1,bx0,bx1=boxes[key]; want=(bx1-bx0)/(by1-by0); got=(x1-x0+1)/(y1-y0+1)
  print(view,"mask aspect",round(got,3),"figure",round(want,3),o["width_error"])
  assert abs(got-want)<0.05*want+0.02, (view,got,want)
print("grid sheet split OK")
# a thin part held by solid parts is not a frame line: a lamp pole must keep base and shade together
LAMP=os.path.join(tempfile.gettempdir(),"lamp.png").replace(os.sep,"/")
g=np.ones((600,600,4),np.float32); g[100:140,240:360,:3]=0.2; g[140:400,298:302,:3]=0.2; g[400:500,220:380,:3]=0.2
img=bpy.data.images.new("l",600,600,alpha=True); img.pixels.foreach_set(g.ravel()); img.filepath_raw=LAMP; img.file_format='PNG'; img.save()
m,_=bfm._image_mask(bfm._load_rgba(LAMP)[0])
x0,x1,y0,y1=bfm._bbox_mask(bfm._largest_component(m)[0]); assert (y0,y1)==(100,499), (y0,y1)
print("thin pole kept OK")
