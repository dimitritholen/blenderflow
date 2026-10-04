import bpy, importlib.util, json, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-scene"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
plan={"kind":"scene","subject":"evil castle on a crag","style":"dark fantasy","mood":"moonlit night, thick low mist, cold blue light","dimensions_m":{"width":200,"depth":200,"height":60},
 "camera":{"location":[0,-140,25],"look_at":[0,0,18],"lens_mm":35,"resolution":[1920,1080]},
 "elements":[{"name":"terrain","kind":"terrain","bbox_m":[[-100,-100,0],[100,100,20]],"technique":"geometry_nodes"},
   {"name":"castle","kind":"structure","hero":True,"bbox_m":[[-15,-15,10],[15,15,50]],"technique":"box",
    "parts":[{"name":"keep","bbox_m":[[-6,-6,10],[6,6,40]]},{"name":"tower","bbox_m":[[-15,-15,10],[15,15,50]],"count":4}]},
   {"name":"trees","kind":"scatter","bbox_m":[[-90,-90,0],[90,90,15]],"count":40}],
 "identity_traits":{"jagged towers":["tower"],"on a crag":["castle","terrain"]}}
print(bfm.save_plan(RUN,{"kind":"scene","subject":"x"})["errors"][:3])
r=bfm.save_plan(RUN,plan); print("plan", r)
# terrain: subdivided grid with a hill (crag) in the middle
bpy.ops.mesh.primitive_grid_add(x_subdivisions=60,y_subdivisions=60,size=200); t=bpy.context.object; t.name="terrain"
import math
for v in t.data.vertices:
    d=math.hypot(v.co.x,v.co.y); v.co.z= 10*math.exp(-(d/25)**2)
bpy.ops.object.shade_flat()
# castle: keep + 4 towers sitting on the hill top (z ~10), one tower floating 3 m
bfm.block("castle_keep","box",(12,12,30),(0,0,25),part="keep")
for i,(x,y) in enumerate([(12,12),(-12,12),(12,-12),(-12,-12)]):
    z0 = 10*math.exp(-((math.hypot(x,y))/25)**2) - 0.5
    lift = 3 if i==0 else 0
    bfm.block(f"castle_tower{i}","cylinder",(4,4,40-z0),(x,y,z0+(40-z0)/2+lift),part="tower")
# trees as instances via collection instance not needed; place 5 cones
for i in range(5):
    bfm.block(f"trees_{i}","cone",(3,3,8),(40+i*8,30,4+0.0),part="trees")
print(json.dumps(bfm.scene_checks(RUN,"layout1"), default=str)[:1500])
print(bfm.layout_sheet(RUN,"layout1"))
