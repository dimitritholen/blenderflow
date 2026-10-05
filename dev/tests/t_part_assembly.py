import bpy, importlib.util, json, os, shutil, copy
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf()
# a toy figure: body and head in ONE mesh (vertex groups), a hat extruded from the head top
# (rigid accessory), and two separate eye objects that share the unit "eyes"
front=[[-0.2,0],[0.2,0],[0.2,0.98],[-0.2,0.98]]; side=[[-0.18,0],[0.15,0],[0.15,0.98],[-0.18,0.98]]
PLAN={"subject":"toy figure","dimensions_m":{"width":0.4,"depth":0.33,"height":0.98},
 "bbox_m":[[-0.2,-0.18,0],[0.2,0.15,0.98]],
 "parts":[{"name":"body","technique":"box","bbox_m":[[-0.2,-0.15,0],[0.2,0.15,0.6]]},
          {"name":"head","technique":"box","bbox_m":[[-0.2,-0.15,0.6],[0.2,0.15,0.9]]},
          {"name":"eye.L","technique":"primitive","unit":"eyes","bbox_m":[[0.05,-0.18,0.75],[0.11,-0.15,0.81]]},
          {"name":"eye.R","technique":"primitive","unit":"eyes","bbox_m":[[-0.11,-0.18,0.75],[-0.05,-0.15,0.81]]},
          {"name":"hat","technique":"box","assembly":"rigid","bbox_m":[[-0.1,-0.075,0.9],[0.1,0.075,0.98]]}],
 "identity_traits":{"big eyes":["eye.L","eye.R"],"hat":["hat"]},"outlines":{"front":front,"side":side}}

def blockout():
  bfm.block("Figure","box",(0.4,0.3,0.9),(0,0,0.45),part="body")
  for z in (0.45,0.5,0.55,0.6,0.65,0.7,0.75): bfm.loop_cut("Figure","Z",z)
  for x in (-0.1,0.1): bfm.loop_cut("Figure","X",x)
  for y in (-0.075,0.075): bfm.loop_cut("Figure","Y",y)
  bfm.select("Figure",within=[[-1,-1,0.6],[1,1,1]]); bfm.assign_part("Figure","head")
  bfm.select("Figure",normal="+Z",within=[[-0.1,-0.075,0.89],[0.1,0.075,0.91]]); bfm.extrude("Figure",0.08)
  bfm.select("Figure",within=[[-1,-1,0.905],[1,1,1]]); bfm.assign_part("Figure","hat")
  for s,x in (("L",0.08),("R",-0.08)): bfm.block("Eye_"+s,"sphere",(0.06,0.06,0.06),(x,-0.15,0.78),part="eye."+s)

def groups(ob):  # vertex count per group with weight >= 0.5, read from the object itself
  return {g.name: sum(1 for v in ob.data.vertices for x in v.groups if x.group==g.index and x.weight>=0.5) for g in ob.vertex_groups}

RUN="bf-test-assembly"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
bad=copy.deepcopy(PLAN); bad["parts"][4]["unit"]="head"
r=bfm.save_plan(RUN,bad); assert not r["ok"] and any("mixes join and rigid" in e for e in r["errors"]), r
bad=copy.deepcopy(PLAN); bad["parts"][0]["assembly"]="glue"
r=bfm.save_plan(RUN,bad); assert not r["ok"] and any("assembly must be" in e for e in r["errors"]), r
r=bfm.save_plan(RUN,PLAN); assert r["ok"], r
us=bfm.units(RUN); print("units", [(u["unit"],u["parts"],u["assembly"]) for u in us])
assert [u["unit"] for u in us]==["body","head","eyes","hat"] and us[2]["parts"]==["eye.L","eye.R"]
assert us[3]["assembly"]=="rigid" and us[2]["bbox_m"]==[[-0.11,-0.18,0.75],[0.11,-0.15,0.81]]
print("plan units OK")

bfm.begin(RUN,"split"); blockout()
sp=bfm.part_split(RUN,["Figure","Eye_L","Eye_R"],why="blockout gate passed")
print(json.dumps({u["unit"]:{k:u[k] for k in ("object","faces","manifold","caps","neighbours")} for u in sp["units"]}))
assert sp["ok"] and not sp.get("skipped"), sp
U={u["unit"]:u for u in sp["units"]}
assert set(U)=={"body","head","eyes","hat"}
for u in U.values(): assert u["manifold"] and u["faces"]>0, u
assert all(r["closed"] and not r["inside_out"] for r in bf.mesh_report([U[u]["object"] for u in U])), bf.mesh_report([U[u]["object"] for u in U])
nb={n["unit"]:n["overlap_m"] for n in U["head"]["neighbours"]}; assert nb.get("body",0)>0, nb
assert U["hat"]["neighbours"] and all(n["overlap_m"]<=1e-4 for n in U["hat"]["neighbours"]), U["hat"]  # rigid: not grown
head=bpy.data.objects["ToyFigure_head"]; assert [g.name for g in head.vertex_groups]==["head"], head.vertex_groups.keys()
pm=bfm.part_match(RUN,["ToyFigure_head"],"unit_head"); hrow=next(r for r in pm["parts"] if r["part"]=="head")
assert hrow["status"]=="ok", hrow
pm=bfm.part_match(RUN,["ToyFigure_body"],"unit_body"); brow=next(r for r in pm["parts"] if r["part"]=="body")
assert brow["status"]=="ok", brow
refs=sp["reference"]["objects"]; scene_names={o.name for o in bpy.context.scene.objects}
assert refs and all(n in bpy.data.objects and n not in scene_names for n in refs), refs
assert not {"Figure","Eye_L","Eye_R"} & scene_names
pu=bfm.part_match(RUN,["ToyFigure_head"],"unit_only",unit="head")
assert [r["part"] for r in pu["parts"]]==["head"] and pu["issues"]==0, pu  # other units are not "missing"
gu=bfm.geometry_checks(RUN,["ToyFigure_eyes"],"unit_eyes",unit="eyes")
assert all(r["part"] in ("eye.L","eye.R") for r in gu["part_issues"]), gu
print("part_split OK")

bfm.begin(RUN,"unit head")
fp=bfm.part_fingerprint()
bfm.loop_cut("ToyFigure_head","Z",0.82,part="head"); bfm.scale("ToyFigure_head",[1.08,1.08,1.0],part="head")
sc=bfm.part_scope_check(RUN,fp,"head"); print("scope head", sc["ok"], sc["changed"])
assert sc["ok"] and sc["changed"]==["ToyFigure_head"], sc
body=bpy.data.objects["ToyFigure_body"]; body.location.x+=0.01
sc=bfm.part_scope_check(RUN,fp,"head"); print("scope after nudge", sc["ok"], sc["violations"])
assert not sc["ok"] and sc["violations"]==[{"object":"ToyFigure_body","change":"changed"}], sc
body.location.x-=0.01
print("scope check OK")

bfm.begin(RUN,"assembly")
a=bfm.assemble(RUN,why="units refined")
print(json.dumps({k:a[k] for k in ("ok","objects","part_presence","manifold","non_manifold_edges","floating","seam_verts","seam_band_verts","warnings")}))
assert a["ok"] and a["manifold"] and a["non_manifold_edges"]==0 and not a["floating"], a
assert a["objects"]==["ToyFigure","ToyFigure_hat"] and a["seam_verts"]>0, a
fig=bpy.data.objects["ToyFigure"]; hat=bpy.data.objects["ToyFigure_hat"]
g=groups(fig); print("groups on ToyFigure", g)
for p in ("body","head","eye.L","eye.R"): assert g.get(p,0)>0, (p,g)
assert groups(hat).get("hat",0)>0 and "hat" not in g
assert hat.parent==fig and hat.get("bf_rigid") is True and hat.get("bf_part")=="hat", dict(hat.items())
assert not [o.name for o in bpy.data.objects if o.get("bf_unit") is not None], "unit objects left"
assert not [o.name for o in bpy.data.objects if o.get("bf_review_temp")], "temp objects left"
assert bf.mesh_report(["ToyFigure"])[0]["closed"]
gc=bfm.geometry_checks(RUN,["ToyFigure","ToyFigure_hat"],"assembled"); print(json.dumps(gc["part_issues"]), gc["floating"])
for row in gc["part_issues"]:  # half of each eye sinks into the head (y); seam smoothing must not shrink x/z much
  assert row["part"] in ("eye.L","eye.R") and row["status"]=="size" and min(row["size_ratio_xyz"][0],row["size_ratio_xyz"][2])>0.7, row
assert not gc["floating"] and not gc["unplanned_parts"], gc
pv=bf.part_view(RUN,"head",views=("FRONT",),res=64); print("part_view head", pv["objects"], pv["bbox_m"])
assert "ToyFigure" in pv["objects"] and pv["bounds_from"]=="mesh" and 0.55<pv["bbox_m"][0][2]<0.65 and 0.85<pv["bbox_m"][1][2]<0.95, pv
gr=bfm.remove_guides(); assert all(n in gr["removed"] for n in refs) and "BF_Blockout_Ref" not in bpy.data.collections, gr
assert not [m.name for m in bpy.data.meshes if m.users==0], "orphan meshes left"
print("assemble OK")

# game mode on a fresh, unrefined split: one object, the hat an island of it
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
RUN2="bf-test-assembly-game"; shutil.rmtree(bf.run_dir(RUN2), ignore_errors=True); bfm.begin(RUN2,"split")
assert bfm.save_plan(RUN2,PLAN)["ok"]; blockout()
sp=bfm.part_split(RUN2,["Figure","Eye_L","Eye_R"]); assert sp["ok"] and len(sp["units"])==4, sp
a=bfm.assemble(RUN2,game=True)
print(json.dumps({k:a[k] for k in ("ok","objects","part_presence","manifold","non_manifold_edges","floating","pieces","warnings")}))
assert a["ok"] and a["objects"]==["ToyFigure"] and a["manifold"] and not a["floating"], a
fig=bpy.data.objects["ToyFigure"]; g=groups(fig)
assert list(fig.get("bf_rigid_parts"))==["hat"], fig.get("bf_rigid_parts")
for p in ("body","head","eye.L","eye.R","hat"): assert g.get(p,0)>0, (p,g)
assert [o.name for o in bpy.context.scene.objects if o.type=='MESH']==["ToyFigure"]
print("assemble game OK")

# a union that loses a part fails and leaves the scene as it was
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
RUN4="bf-test-assembly-fail"; shutil.rmtree(bf.run_dir(RUN4), ignore_errors=True); bfm.begin(RUN4,"split")
assert bfm.save_plan(RUN4,PLAN)["ok"]; blockout(); sp=bfm.part_split(RUN4,["Figure","Eye_L","Eye_R"]); assert sp["ok"], sp
bfm.move("ToyFigure_eyes",(0,0.1,0),part="*")  # both eyes now sit completely inside the head
fp=bfm.part_fingerprint(); meshes=len(bpy.data.meshes); orphans=sorted(m.name for m in bpy.data.meshes if m.users==0)  # left by the object removals above
a=bfm.assemble(RUN4); print("lost eyes ->", a.get("error"))
assert a["ok"] is False and "eye.L" in a["error"] and "eye.R" in a["error"], a
assert bfm.part_fingerprint()==fp and len(bpy.data.meshes)==meshes, "scene changed by a failed assemble"
assert sorted(o.name for o in bpy.data.objects if o.get("bf_unit"))==["ToyFigure_body","ToyFigure_eyes","ToyFigure_hat","ToyFigure_head"]
assert not [o.name for o in bpy.data.objects if o.get("bf_review_temp")] and sorted(m.name for m in bpy.data.meshes if m.users==0)==orphans
print("assemble failure leaves scene OK")

# a plan with one unit is not split
for o in list(bpy.data.objects): bpy.data.objects.remove(o)
RUN3="bf-test-assembly-single"; shutil.rmtree(bf.run_dir(RUN3), ignore_errors=True)
one=copy.deepcopy(PLAN); one["parts"]=[dict(PLAN["parts"][0],bbox_m=[[-0.2,-0.15,0],[0.2,0.15,0.98]])]; one["identity_traits"]={"body":["body"]}
assert bfm.save_plan(RUN3,one)["ok"]; bfm.block("Solo","box",(0.4,0.3,0.98),(0,0,0.49),part="body")
r=bfm.part_split(RUN3,"Solo"); assert r["ok"] and r["skipped"] and "Solo" in bpy.context.scene.objects, r
print("single unit skip OK")
