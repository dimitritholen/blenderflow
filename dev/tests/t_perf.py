import bpy, importlib.util, json, time, os, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_blender", S+"/bf_blender.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
RUN="bf-test-perf"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
bpy.ops.mesh.primitive_monkey_add(); ob=bpy.context.object; ob.name="Suz"
m=ob.modifiers.new("Sub","SUBSURF"); m.levels=1
bpy.ops.object.light_add(type='SUN'); L=bpy.context.object
fp0=bf.fingerprint()["fingerprint"]
t=time.time(); r=bf.presentation_set(RUN,"a",["Suz"],engine="CYCLES",closeups={"eye":[0.35,-0.8,0.2,0.3]}); t1=time.time()-t
print("first set s", round(t1,1), json.dumps(r["sheets"]))
t=time.time(); r2=bf.presentation_set(RUN,"b",["Suz"],engine="CYCLES",closeups={"eye":[0.35,-0.8,0.2,0.3]}); print("cached set s", round(time.time()-t,1))
m.levels=2
print("after modifier change cached?", bf.render_view(bf.run_dir(RUN,"review")+"/x.png",["Suz"],"FRONT",engine="BLENDER_WORKBENCH")["cached"])
L.data.energy=5.0
print("after light change cached?", bf.render_view(bf.run_dir(RUN,"review")+"/y.png",["Suz"],"PERSP",engine="CYCLES",samples=4)["cached"],
      bf.render_view(bf.run_dir(RUN,"review")+"/y2.png",["Suz"],"PERSP",engine="CYCLES",samples=4)["cached"])
print("fingerprint stable", bf.fingerprint()["fingerprint"]!=fp0, "(changed due to modifier/light edits is ok)")
print(json.dumps(bf.render_views(RUN,"rv",["Suz"]))[-200:])
print("cycles restored", bpy.context.scene.cycles.time_limit, bpy.context.scene.cycles.use_denoising)
s=bf.slim(RUN,"mesh",bf.mesh_report(["Suz"])); print(len(json.dumps(bf.mesh_report(["Suz"]))), "->", len(json.dumps(s)), json.dumps(s)[:400])
print(bf.silhouette_sheet(RUN,"gate",["Suz"]))
