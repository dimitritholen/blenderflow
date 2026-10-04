import bpy, importlib.util, json, os, shutil
import os
S=os.environ["BF_SCRIPTS"]
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),"t_ref.py")).read().split("print(\"imp front\"")[0])  # builds chair + synthetic refs (run bf-test-ref)
bfm.reference_import(RUN,"front",f); bfm.reference_import(RUN,"side",s,flip=True)
spec = importlib.util.spec_from_file_location("bf_assets", S+"/bf_assets.py"); bfa = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfa)
# join chair into one mesh and unwrap
for o in bpy.data.objects: o.select_set(o.name.startswith("Chair"))
bpy.context.view_layer.objects.active=bpy.data.objects["Chair_Seat"]
bpy.ops.object.join()
ch=bpy.context.view_layer.objects.active
bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.uv.smart_project(island_margin=0.02); bpy.ops.object.mode_set(mode='OBJECT')
r=bfa.project_reference(RUN, ch.name, size=256); print("proj", r)
# procedural material
mat=bpy.data.materials.new("Wood"); nt=mat.node_tree; b=nt.nodes["Principled BSDF"]
nz=nt.nodes.new("ShaderNodeTexNoise"); ramp=nt.nodes.new("ShaderNodeValToRGB"); nt.links.new(nz.outputs[0],ramp.inputs[0]); nt.links.new(ramp.outputs[0],b.inputs["Base Color"])
b.inputs["Roughness"].default_value=0.7
ch.data.materials.clear(); ch.data.materials.append(mat)
print("report before", json.dumps(bfa.game_report([ch.name], budget_tris=500))[:500])
r=bfa.bake_material(RUN, ch.name, maps=("base_color","roughness","normal","metallic"), size=256); print("bake", r)
# armature
bpy.ops.object.armature_add(location=(0,0,0)); arm=bpy.context.object; arm.name="Rig"
bpy.ops.object.mode_set(mode='EDIT'); eb=arm.data.edit_bones; root=eb[0]; root.name="root"; root.head=(0,0,0); root.tail=(0,0,0.2)
b2=eb.new("spine"); b2.head=(0,0,0.2); b2.tail=(0,0,0.9); b2.parent=root
ctrl=eb.new("ctrl"); ctrl.head=(0.3,0,0); ctrl.tail=(0.3,0,0.2); ctrl.use_deform=False
b3=eb.new("prop"); b3.head=(0.3,0,0.3); b3.tail=(0.3,0,0.5); b3.parent=ctrl
bpy.ops.object.mode_set(mode='OBJECT')
for o in bpy.data.objects: o.select_set(False)
ch.select_set(True); arm.select_set(True); bpy.context.view_layer.objects.active=arm
bpy.ops.object.parent_set(type='ARMATURE_AUTO')
# an action
arm.animation_data_create(); arm.pose.bones["spine"].rotation_mode='XYZ'
arm.pose.bones["spine"].keyframe_insert("rotation_euler",frame=1); arm.pose.bones["spine"].rotation_euler.x=0.3; arm.pose.bones["spine"].keyframe_insert("rotation_euler",frame=10)
print("report after", json.dumps(bfa.game_report([ch.name], armature="Rig", budget_tris=5000)))
for eng in ("unity","godot"):
    e=bfa.export_asset(RUN,[ch.name],armature="Rig",engine=eng); print(eng, json.dumps(e))
print("leftover check objects:", sorted(o.name for o in bpy.data.objects))
