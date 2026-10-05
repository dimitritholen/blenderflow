import bpy, importlib.util, os, shutil, copy
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-deform"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
out=[[-0.15,0],[0.15,0],[0.15,0.6],[-0.15,0.6]]
plan={"subject":"snail","subject_kind":"creature",
 "dimensions_m":{"width":0.3,"depth":0.3,"height":0.6},
 "parts":[{"name":"mouth","technique":"primitive","bbox_m":[[-0.1,-0.1,0],[0.1,0.1,0.2]],
           "deform_region":{"center":[0,-0.1,0.1],"axis":[0,-1,0],"radius":0.09,"inner_radius":0.02}},
          {"name":"mouth_inner","technique":"primitive","bbox_m":[[-0.03,-0.09,0.08],[0.03,-0.05,0.12]]},
          {"name":"stalk","technique":"primitive","bbox_m":[[0.08,-0.02,0.3],[0.12,0.02,0.5]]},
          {"name":"neck","technique":"primitive","bbox_m":[[-0.12,-0.02,0.3],[-0.08,0.02,0.5]]},
          {"name":"eyelid.L","technique":"primitive","bbox_m":[[0.08,-0.03,0.5],[0.12,0.01,0.54]]}],
 "identity_traits":{"eye stalks":["stalk"]},"outlines":{"front":out,"side":out},
 "motion":[{"name":"smile","deforms":["smile"],"parts":["mouth"]},
           {"name":"mouth open","deforms":["open"],"parts":["mouth"],"requires":["mouth_inner"]},
           {"name":"stalk bend","deforms":["bend"],"parts":["stalk"]},
           {"name":"neck retract","deforms":["stretch"],"parts":["neck"]},
           {"name":"blink","deforms":["blink"],"parts":["eyelid.L"]}]}

def errs(p): r=bfm.save_plan(RUN,p); assert not r["ok"], r; return " | ".join(r["errors"])
# (d) plan validation
bad=copy.deepcopy(plan); bad["parts"][0]["deforms"]=["wiggle"]; e=errs(bad); assert "deforms must be" in e, e
bad=copy.deepcopy(plan); bad["parts"][0]["deform_region"]["inner_radius"]=0.2; e=errs(bad); assert "inner_radius must be smaller" in e, e
bad=copy.deepcopy(plan); bad["motion"][4]["parts"]=["stalk"]; e=errs(bad); assert "names no eyelid part" in e, e
bad=copy.deepcopy(plan); bad["motion"][0]["parts"]=["lips"]; e=errs(bad); assert "unknown part 'lips'" in e, e
bad=copy.deepcopy(plan); bad["motion"][0]["deforms"]=["wink"]; e=errs(bad); assert "deforms must be a non-empty list" in e, e
bad=copy.deepcopy(plan); bad["subject_kind"]="robot"; e=errs(bad); assert "subject_kind must be" in e, e
bad=copy.deepcopy(plan); bad["parts"][2]["deforms"]=["twist"]; e=errs(bad); assert "disagree with the motion plan" in e, e
old=copy.deepcopy(plan); del old["subject_kind"]; del old["motion"]  # a plan from before the motion plan
r=bfm.save_plan(RUN,old); assert r["ok"] and r["animation_ready"] is False, r
assert any("no subject_kind" in w for w in r["warnings"]) and any("no motion plan" in w for w in r["warnings"]), r["warnings"]
prop=dict(plan, subject_kind="prop"); r=bfm.save_plan(RUN,prop); assert r["ok"] and r["animation_ready"] is False, r
r=bfm.save_plan(RUN,plan); assert r["ok"] and r["animation_ready"] is True, r
d={p["name"]: p.get("deforms") for p in bfm._load_plan(RUN)["parts"]}
assert d=={"mouth":["smile","open"],"mouth_inner":None,"stalk":["bend"],"neck":["stretch"],"eyelid.L":["blink"]}, d
u={x["unit"]: x["deforms"] for x in bfm.units(RUN)}; assert u["mouth"] and not u["mouth_inner"], u
print("plan validation OK")

# (a) a face with concentric loops: a UV sphere with its pole on the region axis
bfm.block("Head_mouth","sphere",(0.2,0.2,0.2),(0,0,0.1),rotation_deg=(90,0,0),segments=32,part="mouth")
r=bfm.deform_check(RUN,["Head_mouth"],unit="mouth",label="good")
row=r["parts"][0]; print("good:", {k: row[k] for k in ("concentric_loops","poles_in_zone","alignment","why")})
assert r["ok"] and row["kind"]=="face" and row["concentric_loops"]>=3 and row["poles_in_zone"]==0, row
assert os.path.exists(r["json"])
# (b) the same shape voxel-remeshed: no loops that close around the mouth, poles everywhere
ob=bpy.data.objects["Head_mouth"]; m=ob.modifiers.new("Remesh","REMESH"); m.mode='VOXEL'; m.voxel_size=0.01
bfm.apply_modifiers("Head_mouth")
r=bfm.deform_check(RUN,["Head_mouth"],unit="mouth",label="voxel")
row=r["parts"][0]; print("voxel:", {k: row[k] for k in ("concentric_loops","poles_in_zone","alignment","why")})
assert not r["ok"] and row["status"]=="fail" and row["poles_in_zone"]>0, row
# informational mode: the same mesh under a prop plan
assert bfm.save_plan(RUN,prop)["ok"]
r=bfm.deform_check(RUN,["Head_mouth"],unit="mouth",label="voxel_prop")
assert r["ok"] and not r["animation_ready"] and not r["parts"][0]["ok"] and r["notes"], r
assert bfm.save_plan(RUN,plan)["ok"]
r=bfm.deform_check(RUN,["Head_mouth"],unit="stalk",label="nostalk")
assert not r["ok"] and r["parts"][0]["status"]=="missing", r
print("face loops OK")

# (c) bend: a stalk with 3 loops near its base passes, a bare cylinder fails
bfm.block("Snail_stalk","cylinder",(0.04,0.04,0.2),(0.1,0,0.4),part="stalk")
r=bfm.deform_check(RUN,["Snail_stalk"],unit="stalk",label="stalk_bare"); row=r["parts"][0]
assert abs(row["joint"]["head"][2]-0.35)<1e-3 and row["joint"]["axis"]==[0,0,1], row["joint"]  # base end, pointing up
assert not r["ok"] and row["rings"]==0 and row["band_verts"]==0, row
for z in (0.33,0.35,0.37): bfm.loop_cut("Snail_stalk","Z",z)
r=bfm.deform_check(RUN,["Snail_stalk"],unit="stalk",label="stalk_cut"); row=r["parts"][0]
print("stalk:", {k: row[k] for k in ("rings","poles_in_core","why")})
assert r["ok"] and row["rings"]>=3 and row["poles_in_core"]==0, row
# stretch: rings along the neck's length; 3 are too few, 4 pass
bfm.block("Snail_neck","cylinder",(0.04,0.04,0.2),(-0.1,0,0.4),part="neck")
for z in (0.34,0.38,0.42): bfm.loop_cut("Snail_neck","Z",z)
r=bfm.deform_check(RUN,["Snail_neck"],unit="neck",label="neck3"); row=r["parts"][0]
assert row["kind"]=="stretch" and not r["ok"] and row["rings"]==3, row
bfm.loop_cut("Snail_neck","Z",0.46)
r=bfm.deform_check(RUN,["Snail_neck"],unit="neck",label="neck4"); row=r["parts"][0]
print("neck:", {k: row[k] for k in ("rings","poles_in_core","why")})
assert r["ok"] and row["rings"]==4, row
print("bend and stretch OK")

# seam: a real two-unit assembly whose seam runs through the mouth zone
RUN2="bf-test-deform-seam"; shutil.rmtree(bf.run_dir(RUN2), ignore_errors=True); bfm.begin(RUN2,"plan")
fo=[[-0.2,0],[0.2,0],[0.2,0.9],[-0.2,0.9]]
p2={"subject":"toy","subject_kind":"character","dimensions_m":{"width":0.4,"depth":0.3,"height":0.9},
 "parts":[{"name":"body","technique":"box","bbox_m":[[-0.2,-0.15,0],[0.2,0.15,0.6]]},
          {"name":"head","technique":"box","bbox_m":[[-0.2,-0.15,0.6],[0.2,0.15,0.9]],
           "deform_region":{"center":[0,-0.15,0.6],"axis":[0,-1,0],"radius":0.1}}],
 "identity_traits":{"head":["head"]},"outlines":{"front":fo,"side":fo},
 "motion":[{"name":"smile","deforms":["smile"],"parts":["head"]}]}
assert bfm.save_plan(RUN2,p2)["ok"]
bfm.block("Toy","box",(0.4,0.3,0.9),(0,0,0.45),part="body")
for z in (0.5,0.55,0.6,0.65,0.7): bfm.loop_cut("Toy","Z",z)
for x in (-0.1,0.1): bfm.loop_cut("Toy","X",x)
bfm.select("Toy",within=[[-1,-1,0.6],[1,1,1]]); bfm.assign_part("Toy","head")
bfm.part_split(RUN2,["Toy"]); a=bfm.assemble(RUN2); assert a["ok"] and a["seam_verts"]>0, a
r=bfm.deform_check(RUN2,[a["asset"]],label="seam"); row=r["parts"][0]
print("seam:", {k: row[k] for k in ("seam_verts_in_zone","poles_in_zone")}, "of", a["seam_verts"])
assert row["seam_verts_in_zone"]>0 and any("seam" in w for w in r["warnings"]), r
print("deform OK")
