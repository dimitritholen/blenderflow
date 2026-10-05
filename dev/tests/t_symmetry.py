import bpy, importlib.util, os, shutil
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-symmetry"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
out=[[-0.1,0],[0.1,0],[0.1,0.3],[-0.1,0.3]]
plan={"subject":"toy","dimensions_m":{"width":0.2,"depth":0.1,"height":0.3},
 "parts":[{"name":"body","technique":"primitive","bbox_m":[[-0.1,-0.05,0],[0.1,0.05,0.2]]},
          {"name":"ear.L","technique":"primitive","unit":"ears","bbox_m":[[0.04,-0.02,0.2],[0.08,0.02,0.3]]},
          {"name":"ear.R","technique":"primitive","unit":"ears","bbox_m":[[-0.08,-0.02,0.2],[-0.04,0.02,0.3]]},
          {"name":"badge","technique":"primitive","bbox_m":[[0.05,-0.06,0.08],[0.09,-0.05,0.12]]},
          {"name":"swirl","technique":"other","symmetric":False,"bbox_m":[[-0.05,0.05,0.05],[0.05,0.07,0.15]]}],
 "identity_traits":{"ears":["ear.L","ear.R"]},"outlines":{"front":out,"side":out}}
bad=dict(plan, parts=plan["parts"]+[{"name":"x","technique":"box","symmetric":"yes","bbox_m":[[0,0,0],[0.01,0.01,0.01]]}])
assert any("symmetric must be" in e for e in bfm.save_plan(RUN,bad)["errors"])
assert bfm.save_plan(RUN,plan)["ok"]
u={r["unit"]: r["symmetric"] for r in bfm.units(RUN)}
assert u=={"body":True,"ears":True,"badge":False,"swirl":False}, u
bfm.block("Ears","sphere",(0.04,0.04,0.1),(0.06,0,0.25),part="ear.L")
bfm.block("EarsR","sphere",(0.04,0.04,0.1),(-0.06,0,0.25),part="ear.R")
bpy.ops.object.select_all(action='DESELECT')
for n in ("Ears","EarsR"): bpy.data.objects[n].select_set(True)
bpy.context.view_layer.objects.active=bpy.data.objects["Ears"]; bpy.ops.object.join()
r=bfm.symmetry(RUN,["Ears"]); print(r["objects"]); assert r["ok"] and r["objects"][0]["max_mm"]<0.01, r
ob=bpy.data.objects["Ears"]
for v in ob.data.vertices:
    if v.co.x > 0: v.co.x += 0.003  # left ear drifted 3 mm outwards
r=bfm.symmetry(RUN,["Ears"]); print(r["objects"]); assert not r["ok"] and r["objects"][0]["p95_mm"]>2.5, r
print("symmetry OK")
