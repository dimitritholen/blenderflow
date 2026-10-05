import bpy, importlib.util, os, shutil, copy
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
spec = importlib.util.spec_from_file_location("bf_assets", S+"/bf_assets.py"); bfa = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfa)
bf=bfm._bf(); RUN="bf-test-budget"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
fo=[[-0.2,0],[0.2,0],[0.2,0.9],[-0.2,0.9]]
plan={"subject":"toy","subject_kind":"prop","dimensions_m":{"width":0.4,"depth":0.3,"height":0.9},
 "parts":[{"name":"body","technique":"box","bbox_m":[[-0.2,-0.15,0],[0.2,0.15,0.6]]},
          {"name":"head","technique":"box","bbox_m":[[-0.2,-0.15,0.6],[0.2,0.15,0.9]]},
          {"name":"slot","technique":"boolean"}],
 "identity_traits":{"head":["head"]},"outlines":{"front":fo,"side":fo},"motion":[]}

def errs(p): r=bfm.save_plan(RUN,p); assert not r["ok"], r; return " | ".join(r["errors"])
def warns(p): r=bfm.save_plan(RUN,p); assert r["ok"], r; return " | ".join(r["warnings"])
def budgeted(budget, body, head):
    p=copy.deepcopy(plan); p["budget_tris"]=budget; p["parts"][0]["tris"]=body; p["parts"][1]["tris"]=head; return p
# plan validation
e=errs(budgeted(100,80,40)); assert "add up to 120, over budget_tris 100" in e, e
for bad in (0,-5,True,1.5,"many"):
    e=errs(budgeted(bad,40,40)); assert "budget_tris must be a whole number" in e, (bad,e)
    e=errs(budgeted(100,bad,40)); assert "part body: tris must be a whole number" in e, (bad,e)
p=budgeted(100,60,40); del p["parts"][1]["tris"]; w=warns(p)
assert "no tris on head" in w and "slot" not in w.split("no tris on")[1], w   # a boolean cut-out needs none
w=warns(budgeted(1000,60,40)); assert "under 70% of budget_tris 1000" in w, w
w=warns(budgeted(100,60,40)); assert "tris" not in w, w
p=copy.deepcopy(plan); p["parts"][0]["tris"]=50; w=warns(p); assert "tris" not in w, w  # part tris without a budget: fine
print("plan validation OK")

# a two-part mesh: no budget yet, counts only
bfm.block("Toy","box",(0.4,0.3,0.9),(0,0,0.45),part="body")
for z in (0.3,0.6): bfm.loop_cut("Toy","Z",z)
for x in (-0.1,0.1): bfm.loop_cut("Toy","X",x)
bfm.select("Toy",within=[[-1,-1,0.6],[1,1,1]]); bfm.assign_part("Toy","head")
assert bfm.save_plan(RUN,plan)["ok"]
r=bfm.tri_budget(RUN,["Toy"],label="nobudget")
base={x["part"]: x["tris"] for x in r["parts"]}; print("no budget:", base, r["total"], r["notes"])
assert r["ok"] and r["budget"] is None and any("no budget_tris" in n for n in r["notes"]), r
assert base["body"]>0 and base["head"]>0 and r["unassigned"]==0, r
assert base["body"]+base["head"]==r["total"]==bfa.game_report(["Toy"])["total_tris"], (base, r["total"])
assert os.path.exists(r["json"])

# budgeted plan: the base mesh passes
B=budgeted(base["body"]+base["head"], base["body"], base["head"]); B["parts"][2]["unit"]="head"
r=bfm.save_plan(RUN,B); assert r["ok"], r
u={x["unit"]: x["tris"] for x in bfm.units(RUN)}; assert u=={"body":base["body"],"head":base["head"]}, u
r=bfm.tri_budget(RUN,["Toy"],label="base"); assert r["ok"] and r["budget"]==B["budget_tris"], r

# a live Subdivision counts: 16x per part at level 2, both parts and the total fail
m=bpy.data.objects["Toy"].modifiers.new("Subsurf","SUBSURF"); m.levels=2
r=bfm.tri_budget(RUN,["Toy"],label="subsurf")
sub={x["part"]: x for x in r["parts"]}; print("subsurf:", {k: (v["tris"], v["ratio"], v["ok"]) for k,v in sub.items()}, r["total"], r["unassigned"])
assert not r["ok"] and not r["total_ok"] and r["total"]==16*(base["body"]+base["head"]), r
assert r["total"]==bfa.game_report(["Toy"])["total_tris"]
assert sum(x["tris"] for x in r["parts"])+r["unassigned"]==r["total"], r
for k in ("body","head"):
    assert not sub[k]["ok"] and 12<=sub[k]["ratio"]<=20 and "over" in sub[k]["why"], sub[k]
# unit filter: only the head, against the unit's planned tris
r=bfm.tri_budget(RUN,["Toy"],unit="head",label="subsurf_head")
assert [x["part"] for x in r["parts"]]==["head","slot"] and r["outside_unit"]==sub["body"]["tris"] and not r["ok"], r
assert r["unit_planned"]==base["head"] and r["unit_tris"]==sub["head"]["tris"], r
# remove the modifier: passes again
bpy.data.objects["Toy"].modifiers.remove(m)
r=bfm.tri_budget(RUN,["Toy"],label="nosubsurf"); assert r["ok"] and r["total"]==base["body"]+base["head"], r
r=bfm.tri_budget(RUN,["Toy"],unit="head",label="nosubsurf_head"); assert r["ok"] and r["parts"][0]["tris"]==base["head"], r
# 10% tolerance: a part 8% over its share passes, the total over budget fails
B2=budgeted(base["body"]+base["head"]+2, base["body"], base["head"]-1); assert bfm.save_plan(RUN,B2)["ok"]
r=bfm.tri_budget(RUN,["Toy"],label="tol"); assert r["ok"], r
B3=budgeted(base["body"]+base["head"]-2, base["body"]-2, base["head"]); assert bfm.save_plan(RUN,B3)["ok"]
r=bfm.tri_budget(RUN,["Toy"],label="tight"); assert not r["ok"] and not r["total_ok"] and all(x["ok"] for x in r["parts"]), r
# an object named after a part counts whole for it; a mesh in no part is unassigned
bfm.block("Toy_head","sphere",(0.1,0.1,0.1),(0,0,0.95),segments=8)
bfm.block("Stray","box",(0.1,0.1,0.1),(1,0,0.05))
for o in ("Toy_head","Stray"):
    for g in list(bpy.data.objects[o].vertex_groups): bpy.data.objects[o].vertex_groups.remove(g)
r=bfm.tri_budget(RUN,["Toy","Toy_head","Stray"],label="named")
h=next(x for x in r["parts"] if x["part"]=="head")
assert h["tris"]==base["head"]+r["objects"][1]["tris"] and r["unassigned"]==12 and any("unassigned" in w for w in r["warnings"]), r
print("budget OK")
