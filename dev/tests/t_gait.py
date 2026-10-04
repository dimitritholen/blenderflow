import bpy, importlib.util, json, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_blender", S+"/bf_blender.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
RUN="bf-test-gait"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
spec_=bf.gait_spec("gallop_transverse", fps=24); print(json.dumps(spec_))
n=spec_["frames_per_stride"]; sc=bpy.context.scene; sc.frame_start=1; sc.frame_end=n; sc.render.fps=24
bpy.ops.object.armature_add(); arm=bpy.context.object; arm.name="Deer_Rig"
bpy.ops.object.mode_set(mode='EDIT'); eb=arm.data.edit_bones; eb.remove(eb[0])
pos={"LF":(-0.15,-0.5),"RF":(0.15,-0.5),"LH":(-0.15,0.5),"RH":(0.15,0.5)}
for k,(x,y) in pos.items():
    b=eb.new(k); b.head=(x,y,0.6); b.tail=(x,y,0.0)
bpy.ops.object.mode_set(mode='POSE')
def anim(shift={}):
    for k in pos:
        pb=arm.pose.bones[k]; f=spec_["feet"][k]; td=(f["touchdown"]-1+shift.get(k,0))%n; ln=round(f["duty"]*n)
        for i in range(n):
            down=((i-td)%n)<ln
            pb.location=(0, 0.0 if down else -0.12, 0)   # bone-local Y points down the leg: negative lifts the tail
            pb.keyframe_insert("location", frame=1+i)
anim()
bpy.ops.object.mode_set(mode='OBJECT')
feet={k:k for k in ["LF","RF","LH","RH"]}
r=bf.footfall_chart(RUN,"Deer_Rig",feet,"ff_good",gait="gallop_transverse"); print("good", json.dumps({k:r[k] for k in ("issues","suspension_frames","vs_gait")}))
bpy.ops.object.mode_set(mode='POSE'); anim({"RF":5}); bpy.ops.object.mode_set(mode='OBJECT')
r=bf.footfall_chart(RUN,"Deer_Rig",feet,"ff_bad",gait="gallop_transverse"); print("bad", r["issues"])
# cubes on feet for frame sheet
for k in pos:
    bpy.ops.mesh.primitive_cube_add(size=0.08); c=bpy.context.object; c.name="Hoof_"+k
    c.parent=arm; c.parent_type='BONE'; c.parent_bone=k
    c.location=(0,arm.data.bones[k].length*-1+0.0,0)
fs=bf.frame_sheet(RUN,"frames",["Hoof_LF","Hoof_RF","Hoof_LH","Hoof_RH"],res=160); print(fs)
