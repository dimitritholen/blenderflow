import bpy, importlib.util, json, os, sys, numpy as np
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_blender", S+"/bf_blender.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf); bpy.app.driver_namespace["bf"]=bf
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm); bpy.app.driver_namespace["bfm"]=bfm
RUN="bf-test"
import shutil; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
def show(x, keys=None):
    if keys: x={k:x.get(k) for k in keys}
    print(json.dumps(x)[:400])
show(bfm.begin(RUN,"plan"))
# chair-ish: seat box, extrude legs down from seat bottom corners
plan={"subject":"stool","style":"stylised","dimensions_m":{"width":0.4,"depth":0.4,"height":0.45},
 "parts":[{"name":"seat","technique":"box","bbox_m":[[-0.2, -0.2, 0.4], [0.2, 0.2, 0.45]]},{"name":"legs","technique":"box","bbox_m":[[-0.2, -0.2, 0.0], [0.2, 0.2, 0.4]]}],
 "identity_traits":{"four legs":["legs"],"flat seat":["seat"]},
 "outlines":{"front":[[-0.2,0],[-0.16,0],[-0.16,0.4],[0.16,0.4],[0.16,0],[0.2,0],[0.2,0.45],[-0.2,0.45]],
             "side":[[-0.2,0],[-0.16,0],[-0.16,0.4],[0.16,0.4],[0.16,0],[0.2,0],[0.2,0.45],[-0.2,0.45]]}}
r=bfm.save_plan(RUN, {"subject":"x"}); show(r)
r=bfm.save_plan(RUN, plan); show(r)
bfm.begin(RUN,"blockout")
show(bfm.block("Stool","box",(0.4,0.4,0.05),(0,0,0.425),part="seat",why="seat slab"),["faces","dimensions_m","non_manifold_edges"])
# subdivide bottom via loop cuts to get corner faces
for a in (-0.16,0.16): show(bfm.loop_cut("Stool","X",a),["new_loop_edges","faces","non_manifold_edges"])
for a in (-0.16,0.16): show(bfm.loop_cut("Stool","Y",a),["new_loop_edges","faces"])
r=bfm.select("Stool",normal="-Z",within=[[0.16,0.16,0.39],[0.2,0.2,0.41]]); show(r)
for sx in (1,-1):
  for sy in (1,-1):
    lo=[min(0.16*sx,0.2*sx),min(0.16*sy,0.2*sy),0.39]; hi=[max(0.16*sx,0.2*sx),max(0.16*sy,0.2*sy),0.41]
    bfm.select("Stool",normal="-Z",within=[lo,hi])
    r=bfm.extrude("Stool",0.4,why="leg"); show(r,["faces","delta_faces","non_manifold_edges","selection","warnings"])
    bfm.select("Stool",within=[[lo[0],lo[1],0.0],[hi[0],hi[1],0.399]]); bfm.assign_part("Stool","legs")
show(bfm.parts("Stool"))
print("mesh_report", json.dumps(bf.mesh_report(["Stool"]))[:600])
m=bfm.silhouette_match(RUN,["Stool"],label="blockout"); show(m)
s=bfm.step_sheet(RUN,"blockout",["Stool"]); show(s)
# bevel the seat
bfm.begin(RUN,"secondary")
show(bfm.bevel("Stool",0.01,segments=2,angle=30,part="seat"),["edges_beveled","faces","non_manifold_edges","warnings"])
show(bfm.inset("Stool",0.03,depth=-0.005,part=None) if bfm.select("Stool",normal="+Z",part="seat")["selection"]["count"] else "none",["faces","non_manifold_edges"])
show(bfm.pull("Stool",[0,0,0.45],[0,0,-0.01],0.15),["verts_moved","non_manifold_edges"])
show(bfm.smooth("Stool",0.3,1,part="legs"),["non_manifold_edges"])
show(bfm.rotate("Stool","Z",10,part="seat"),["verts_rotated"]); bfm.rotate("Stool","Z",-10,part="seat")
print("mesh_report2", json.dumps(bf.mesh_report(["Stool"]))[:500])
# other builders
show(bfm.revolve("Vase",[[0,0],[0.08,0],[0.1,0.1],[0.05,0.25],[0.06,0.3],[0,0.3]],24,location=(1,0,0)),["faces","non_manifold_edges","dimensions_m"])
show(bfm.tube("Handle",[[0,0,0],[0.1,0,0.1],[0.2,0,0]],0.01,location=(2,0,0)),["faces","non_manifold_edges","dimensions_m"])
r=bfm.skin_blockout("Critter",[{"name":"hip","co":[0,0,0.2],"radius":0.08},{"name":"chest","co":[0,-0.15,0.25],"radius":0.07,"parent":"hip"},{"name":"head","co":[0,-0.25,0.35],"radius":0.06,"parent":"chest"}],location=(3,0,0)); show(r)
show(bfm.apply_modifiers("Critter"),["faces","non_manifold_edges","dimensions_m"])
show(bfm.parts("Critter"))
show(bfm.mirror("Stool"))
print(open(bf.run_dir(RUN)+"/modeling_journal.md").read()[:1500])
# an empty selection must refuse, not transform the whole mesh (#389)
bfm.select("Stool",normal="+Z",within=[[5,5,5],[6,6,6]])
co0=[tuple(v.co) for v in bpy.data.objects["Stool"].data.vertices]
for op,args in (("scale",(1.35,)),("move",((0.1,0,0),)),("rotate",("Z",30)),("smooth",(0.5,)),("inset",(0.01,)),("bevel",(0.01,)),("extrude",(0.1,))):
  r=getattr(bfm,op)("Stool",*args)
  assert r["ok"] is False and r["error"]=="selection is empty", (op,r)
assert [tuple(v.co) for v in bpy.data.objects["Stool"].data.vertices]==co0, "empty selection changed the mesh"
r=bfm.scale("Stool",1.0,part="*"); assert r["ok"] and r["verts_scaled"]==len(co0), r
print("empty selection refused OK")
