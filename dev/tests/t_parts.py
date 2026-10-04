import bpy, importlib.util, json, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-parts"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
out=[[-0.2,0],[-0.16,0],[-0.16,0.4],[0.16,0.4],[0.16,0],[0.2,0],[0.2,0.45],[-0.2,0.45]]
base={"subject":"stool","dimensions_m":{"width":0.4,"depth":0.4,"height":0.45},
 "parts":[{"name":"seat","technique":"box"},{"name":"legs","technique":"box"}],
 "identity_traits":{"four legs":["legs"]},"outlines":{"front":out,"side":out}}
print("no bbox ->", bfm.save_plan(RUN, base)["errors"])
base["parts"]=[{"name":"seat","technique":"box","bbox_m":[[-0.2,-0.2,0.4],[0.2,0.2,0.45]]},
               {"name":"legs","technique":"box","bbox_m":[[-0.2,-0.2,0.0],[0.2,0.2,0.4]],"count":4},
               {"name":"knob","technique":"primitive","bbox_m":[[-0.02,-0.02,0.45],[0.02,0.02,0.49]]}]
base["identity_traits"]["knob"]=["knob"]
r=bfm.save_plan(RUN, base); print("plan ok", r["ok"], r["warnings"])
bfm.begin(RUN,"blockout")
bfm.block("Stool","box",(0.4,0.4,0.05),(0,0,0.425),part="seat")
for a in (-0.16,0.16): bfm.loop_cut("Stool","X",a); bfm.loop_cut("Stool","Y",a)
for sx in (1,-1):
  for sy in (1,-1):
    lo=[min(.16*sx,.2*sx),min(.16*sy,.2*sy),.39]; hi=[max(.16*sx,.2*sx),max(.16*sy,.2*sy),.41]
    bfm.select("Stool",normal="-Z",within=[lo,hi]); bfm.extrude("Stool",0.4)
    bfm.select("Stool",within=[[lo[0],lo[1],0.0],[hi[0],hi[1],0.399]]); bfm.assign_part("Stool","legs")
print("== good stool, knob missing")
print(json.dumps(bfm.geometry_checks(RUN,["Stool"],"g1")))
# knob floating 2 cm above seat, and an eye-like ball inside the seat (should count as connected)
bfm.block("Stool_knob","sphere",(0.04,0.04,0.04),(0,0,0.49),part="knob")
bfm.block("Inner","sphere",(0.02,0.02,0.02),(0.1,0.1,0.425),part="seat_insert")
print("== floating knob + inner ball")
print(json.dumps(bfm.geometry_checks(RUN,["Stool","Stool_knob","Inner"],"g2")))
# fix knob, make legs too short and shift
bpy.data.objects["Stool_knob"].location.z=0.465
print("== knob touching")
print(json.dumps(bf.connectivity_report(["Stool","Stool_knob","Inner"])))
bfm.scale("Stool",[1,1,0.6],pivot=[0,0,0.4],part="legs")
print("== legs shortened")
print(json.dumps(bfm.geometry_checks(RUN,["Stool","Stool_knob","Inner"],"g3")))
s=bfm.step_sheet(RUN,"parts",["Stool","Stool_knob"]); print(s["caption"])
print(json.dumps(bf.silhouette_sheet(RUN,"gate",["Stool"])["caption"]))
ps=bf.presentation_set(RUN,"p",["Stool"],engine="BLENDER_WORKBENCH"); print(ps["captions"]["views"])
pr=bfm.proportions(RUN,["Stool","Stool_knob"]); print(pr["text"])
legs=next(r for r in pr["parts"] if r["part"]=="legs")
assert legs["planned_frac_xyz"][2]==round(0.4/0.45,3), legs
assert abs(legs["model_frac_xyz"][2]-round(0.24/0.45,3))<0.01, legs  # shortened legs show as shorter
knob=next(r for r in pr["parts"] if r["part"]=="knob"); assert knob["model_frac_xyz"]==knob["planned_frac_xyz"], knob  # untouched part unchanged
assert [r["part"] for r in pr["parts"]]==["knob","legs"]
print("proportions OK")
