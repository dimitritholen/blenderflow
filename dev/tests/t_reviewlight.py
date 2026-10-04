import bpy, importlib.util, json, os, shutil, numpy as np
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-reviewlight"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
scene=bpy.context.scene
eevee=[i.identifier for i in scene.render.bl_rna.properties["engine"].enum_items if "EEVEE" in i.identifier][0]
bfm.block("Ball","sphere",(1,1,1),(0,0,0))
mat=bpy.data.materials.new("grey"); mat.use_nodes=True
mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value=(0.5,0.5,0.5,1); bpy.data.objects["Ball"].data.materials.append(mat)
ld=bpy.data.lights.new("weak","POINT"); ld.energy=0.5; lamp=bpy.data.objects.new("weak",ld); lamp.location=(0,8,0); scene.collection.objects.link(lamp)
scene.view_settings.exposure=-2.0
fp0=bf.fingerprint()["fingerprint"]; d=bf.run_dir(RUN,"review")
def lum(path):
    px=bf._read_rgba(path)[:,:,:3]; h,w=px.shape[:2]
    return float(px[h//2-h//8:h//2+h//8, w//2-w//8:w//2+w//8].mean())   # centre of the ball
own=bf.render_view(d+"/own.png",["Ball"],"FRONT",engine=eevee,res=128,light=None)
rv={v:bf.render_view(d+f"/rig_{v}.png",["Ball"],v,engine=eevee,res=128,light="review") for v in ("FRONT","BACK","LEFT")}
L={v:lum(r["path"]) for v,r in rv.items()}; print("own", round(lum(own["path"]),3), "review", {k:round(x,3) for k,x in L.items()})
assert lum(own["path"])<0.1, "scene lighting should be dark in this test"
assert all(0.25<x<0.85 for x in L.values()), L
assert max(L.values())/min(L.values())<1.3, f"review rig differs per view: {L}"
assert lamp.hide_render is False and scene.view_settings.exposure==-2.0 and scene.world is None, "scene not restored"
assert not [o for o in bpy.data.objects if o.get(bf.TEMP_TAG)] and not [w for w in bpy.data.worlds if w.get(bf.TEMP_TAG)]
assert bf.fingerprint()["fingerprint"]==fp0
assert bf.render_view(d+"/rig_FRONT.png",["Ball"],"FRONT",engine=eevee,res=128,light="review")["cached"]
cy=bf.render_view(d+"/rig_cycles.png",["Ball"],"FRONT",engine="CYCLES",res=128,samples=16,light="review")
print("cycles", round(lum(cy["path"]),3), cy["engine"], cy["cached"])
assert lamp.hide_render is False and bf.fingerprint()["fingerprint"]==fp0
print("review light OK")
