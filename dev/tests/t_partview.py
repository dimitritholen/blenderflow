import bpy, importlib.util, json, os, shutil, numpy as np
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-partview"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"secondary")
# body with a "head" part on top, and a red prop standing right in front of the head
bfm.block("Body","box",(0.4,0.3,1.0),(0,0,0.5),part="torso"); bfm.loop_cut("Body","Z",0.8)
bfm.select("Body",within=[[-1,-1,0.8],[1,1,1.01]]); bfm.assign_part("Body","head")
bfm.block("Prop","box",(0.3,0.05,0.3),(0,-0.4,0.9))
red=bpy.data.materials.new("red"); red.diffuse_color=(1,0,0,1); bpy.data.objects["Prop"].data.materials.append(red)
fp0=bf.fingerprint()["fingerprint"]
r=bf.part_view(RUN,"head"); print(json.dumps({k:r[k] for k in ("objects","bounds_from","bbox_m","cached","caption")}))
assert r["objects"]==["Body"] and r["bounds_from"]=="mesh", r
(x0,y0,z0),(x1,y1,z1)=r["bbox_m"]; assert abs(z0-0.8)<1e-3 and abs(z1-1.0)<1e-3, r["bbox_m"]
front=bf._read_rgba(r["renders"][0]); red_px=((front[:,:,0]>0.6)&(front[:,:,1]<0.3)&(front[:,:,2]<0.3)).mean()
assert red_px==0, f"prop rendered: {red_px:.3f} of the frame is red"
grey=(np.abs(front[:,:,:3]-1).max(2)>0.05).mean(); assert grey>0.1, f"head barely visible: {grey:.3f}"
assert bpy.data.objects["Prop"].hide_render is False and bf.fingerprint()["fingerprint"]==fp0, "scene not restored"
r2=bf.part_view(RUN,"head"); assert r2["cached"], "second call should hit the render cache"
# a part that exists only in the plan frames from bbox_m
json.dump({"parts":[{"name":"tail","bbox_m":[[-0.05,0.15,0.3],[0.05,0.35,0.4]]}]},open(os.path.join(bf.run_dir(RUN),"plan.json"),"w"))
r3=bf.part_view(RUN,"tail",views=("LEFT",)); assert r3["bounds_from"]=="plan", r3
# one mesh with boot.L (+x, green) and boot.R (-x, red): the LEFT view of boot.L looks from -x
# and must not show boot.R in front of it; an eye and a groom on the part stay visible
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
bfm.block("Legs","box",(0.4,0.1,0.1),(0,0,0.05),part="legs")
for x in (-0.05,0.05): bfm.loop_cut("Legs","X",x)
bfm.select("Legs",within=[[0.05,-1,-1],[1,1,1]]); bfm.assign_part("Legs","boot.L")
bfm.select("Legs",within=[[-1,-1,-1],[-0.05,1,1]]); bfm.assign_part("Legs","boot.R")
me=bpy.data.objects["Legs"].data
for c in ((0,1,0,1),(1,0,0,1)):
  m=bpy.data.materials.new("c"); m.diffuse_color=c; me.materials.append(m)
for f in me.polygons: f.material_index = 0 if f.center.x>0 else 1
bfm.block("Eye","sphere",(0.03,0.03,0.03),(0.15,-0.06,0.05))
hc=bpy.data.hair_curves.new("fur"); fur=bpy.data.objects.new("Fur",hc); bpy.context.scene.collection.objects.link(fur); hc.surface=bpy.data.objects["Legs"]; fur.location=(5,5,5)
r4=bf.part_view(RUN,"boot.L",views=("LEFT","FRONT")); print(r4["objects"])
assert r4["objects"]==["Eye","Fur","Legs"], r4["objects"]
side=bf._read_rgba(r4["renders"][0]); px=side[:,:,:3]
assert ((px[:,:,0]-px[:,:,1])>0.3).mean()==0, "boot.R shows in front of boot.L"
assert ((px[:,:,1]-px[:,:,0])>0.2).mean()>0.05, "boot.L not visible from the side"
# a live Mirror: hand.L stays on +x in the evaluated mesh, the mirrored copy is hand.R
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
bfm.block("Arm","box",(0.1,0.1,0.1),(0,0,0),part="hand.L"); bfm.move("Arm",(0.3,0,1),part="*"); bpy.data.objects["Arm"].vertex_groups.new(name="hand.R")
mm=bpy.data.objects["Arm"].modifiers.new("Mirror","MIRROR"); mm.use_mirror_vertex_groups=True
(a0,_,_),(a1,_,_)=bf.part_view(RUN,"hand.L",views=("FRONT",))["bbox_m"]; assert a0>0.2, (a0,a1)
(b0,_,_),(b1,_,_)=bf.part_view(RUN,"hand.R",views=("FRONT",))["bbox_m"]; assert b1<-0.2, (b0,b1)
print("part_view OK")
