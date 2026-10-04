import bpy, importlib.util, json, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-org"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
import math
def ell(cx,cz,rx,rz,n=16,a0=0,a1=360): return [[cx+rx*math.cos(math.radians(a)),cz+rz*math.sin(math.radians(a))] for a in [a0+(a1-a0)*i/n for i in range(n)]]
# side outline: body ellipse + head + ear (rough), front: body + head + ears
side=[[-0.1,0.0],[0.12,0.0],[0.14,0.08],[0.1,0.14],[0.0,0.17],[-0.07,0.2],[-0.08,0.36],[-0.06,0.37],[-0.05,0.22],[-0.13,0.18],[-0.16,0.13],[-0.13,0.09]]
front=[[-0.07,0],[0.07,0],[0.08,0.1],[0.05,0.17],[0.04,0.36],[0.02,0.36],[0.015,0.22],[-0.015,0.22],[-0.02,0.36],[-0.04,0.36],[-0.05,0.17],[-0.08,0.1]]
plan={"subject":"rabbit","style":"stylised","dimensions_m":{"width":0.16,"depth":0.30,"height":0.37},
 "parts":[{"name":"body","technique":"skin","bbox_m":[[-0.08, -0.15, 0], [0.08, 0.15, 0.22]],"traits":["big hind feet"]},{"name":"ear.L","technique":"box","bbox_m":[[0.02, -0.08, 0.2], [0.05, -0.05, 0.37]]},{"name":"ear.R","technique":"box","bbox_m":[[-0.05, -0.08, 0.2], [-0.02, -0.05, 0.37]]}],
 "identity_traits":{"long ears":["ear.L","ear.R"],"big hind feet":["body"]},"outlines":{"front":front,"side":side}}
print(bfm.save_plan(RUN,plan)["warnings"])
bfm.begin(RUN,"blockout")
bfm.skin_blockout("Rabbit",[{"name":"tail","co":[0,0.13,0.08],"radius":0.03},{"name":"hip","co":[0,0.06,0.08],"radius":0.075,"parent":"tail"},{"name":"chest","co":[0,-0.04,0.1],"radius":0.065,"parent":"hip"},{"name":"head","co":[0,-0.09,0.17],"radius":0.05,"parent":"chest"},{"name":"nose","co":[0,-0.13,0.15],"radius":0.03,"parent":"head"}],part="body")
print(bfm.apply_modifiers("Rabbit")["non_manifold_edges"])
bfm.block("Rabbit_Ear","box",(0.02,0.015,0.15),(0.03,-0.065,0.29),rotation_deg=(0,10,0),part="ear.L")
bfm.mirror("Rabbit_Ear","X")
m=bfm.silhouette_match(RUN,["Rabbit","Rabbit_Ear"],label="org"); print({v:{k:r[k] for k in ("iou","shape_iou","model_extent_m","target_extent_m")} for v,r in m["views"].items()})
print(bfm.step_sheet(RUN,"org",["Rabbit","Rabbit_Ear"])["path"])
print(json.dumps(bfm.select("Rabbit",normal="-Y",within=[[-0.05,-0.2,0.1],[0.05,-0.1,0.2]])["selection"]))
print(json.dumps({k:v for k,v in bfm.pull("Rabbit",[0,-0.14,0.15],[0,-0.02,0],0.05,why="muzzle forward").items() if k in ("verts_moved","non_manifold_edges","dimensions_m")}))
