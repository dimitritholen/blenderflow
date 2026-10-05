import bpy, importlib.util, os, shutil, json, math, struct, tempfile
import numpy as np
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_assets", S+"/bf_assets.py"); bfa = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfa)
bf=bfa._bf(); RUN="bf-test-bake-high"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
sc=bpy.context.scene

# low: a UV sphere with smart-project UVs and a plain material
bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, radius=0.5)
lo=bpy.context.object; lo.name="Ball"
bpy.ops.object.shade_smooth()
bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.uv.smart_project(island_margin=0.02); bpy.ops.object.mode_set(mode='OBJECT')
lo.data.materials.append(bpy.data.materials.new("Ball_mat"))
# high: a dense sphere with bumps standing out of the low surface, in Ball_high, hidden from render
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=5, radius=0.5)
hi=bpy.context.object; hi.name="Ball_high"
for v in hi.data.vertices:
    n=v.co.normalized(); b=max(0.0, math.sin(9*n.x)*math.sin(9*n.y)*math.sin(9*n.z))
    v.co=n*(0.5+0.04*b)
hc=bpy.data.collections.new("Ball_high"); sc.collection.children.link(hc)
for c in list(hi.users_collection): c.objects.unlink(hi)
hc.objects.link(hi); hc.hide_render=True; hi.hide_render=True; hi.hide_set(True)
# the documented order: bake_material first (it builds Ball_baked), then bake_from_high
bm=bfa.bake_material(RUN,"Ball",maps=("base_color","roughness","normal"),size=256); assert bm["material"]=="Ball_baked", bm

# state that must come back
for o in bpy.context.view_layer.objects: o.select_set(False)
before={"engine":sc.render.engine,"samples":sc.cycles.samples,"cage":sc.render.bake.cage_extrusion,
        "ray":sc.render.bake.max_ray_distance,"selto":sc.render.bake.use_selected_to_active}
bpy.context.view_layer.objects.active=None

r=bfa.bake_from_high(RUN,"Ball_high","Ball",size=256,samples=4)
print("bake:", {k: r[k] for k in ("ok","maps","extrusion","max_ray_distance","extrusion_stats","seconds","warnings")})
assert r["ok"] and set(r["maps"])=={"normal","ao"} and r["extrusion"]>0 and r["max_ray_distance"]>=r["extrusion"], r
assert all(os.path.exists(p) for p in r["maps"].values()), r
after={"engine":sc.render.engine,"samples":sc.cycles.samples,"cage":sc.render.bake.cage_extrusion,
       "ray":sc.render.bake.max_ray_distance,"selto":sc.render.bake.use_selected_to_active}
assert after==before, (before, after)
assert hi.hide_render and hc.hide_render and hi.hide_get(), "high copy visibility not restored"
assert not any(o.select_get() for o in bpy.context.view_layer.objects) and bpy.context.view_layer.objects.active is None

def px(path):
    im=bpy.data.images.load(path); im.colorspace_settings.name='Non-Color'
    a=np.empty(len(im.pixels),dtype=np.float32); im.pixels.foreach_get(a); a=a.reshape(-1,4)
    bpy.data.images.remove(im); return a
n=px(r["maps"]["normal"])  # Cycles clears a normal bake to the flat normal (0.5, 0.5, 1)
std=n[:,:3].std(axis=0); mb=float(n[:,2].mean())
print("normal map: std rgb", std.round(3), "mean blue", round(mb,3))
assert std[0]>0.02 and std[1]>0.02 and 0.5<=mb<=1.0, (std, mb)
assert px(r["maps"]["ao"]).shape[0]==256*256

# wired into the low material: Normal Map node with the Non-Color image, AO into the glTF occlusion slot
nt=lo.material_slots[0].material.node_tree
bsdf=next(x for x in nt.nodes if x.type=='BSDF_PRINCIPLED')
nm=bsdf.inputs['Normal'].links[0].from_node; assert nm.type=='NORMAL_MAP' and nm.uv_map==lo.data.uv_layers.active.name
img=nm.inputs['Color'].links[0].from_node.image; assert img.colorspace_settings.name=='Non-Color', img.colorspace_settings.name
grp=next(x for x in nt.nodes if x.type=='GROUP'); assert grp.inputs['Occlusion'].is_linked
assert lo.material_slots[0].material.name=="Ball_baked" and nm.name.startswith(bfa.HIGH_TAG), (lo.material_slots[0].material.name, nm.name)
empty=[x.name for x in nt.nodes if x.type=='TEX_IMAGE' and x.image is None]; assert not empty, empty  # bake_material's images survive
assert any("replaced the link into Normal" in w for w in r["warnings"]), r["warnings"]
g=bfa.game_report(["Ball"]); assert "non_exportable_nodes" not in g["meshes"][0], g["meshes"][0]
# a rerun of one map replaces its own nodes, keeps the other map's
tagged=sorted(x.name for x in nt.nodes if x.name.startswith(bfa.HIGH_TAG))
r2=bfa.bake_from_high(RUN,"Ball_high","Ball",maps=("normal",),size=256,samples=1,extrusion=0.2); assert r2["ok"], r2
assert r2["extrusion"]==0.2 and r2["max_ray_distance"]>=0.2, r2  # a given extrusion keeps the inward reach
assert sorted(x.name for x in nt.nodes if x.name.startswith(bfa.HIGH_TAG))==tagged, tagged
# the glTF exporter picks up the occlusion map
glb=os.path.join(bf.run_dir(RUN,"export"),"ball.glb")
for o in bpy.context.view_layer.objects: o.select_set(o==lo)
bpy.ops.export_scene.gltf(filepath=glb, export_format='GLB', use_selection=True)
raw=open(glb,"rb").read(); jlen=struct.unpack("<I",raw[12:16])[0]; doc=json.loads(raw[20:20+jlen])
m=doc["materials"][0]; print("glTF material keys:", sorted(m))
assert "occlusionTexture" in m and "normalTexture" in m, m

# refusals: no UVs, overlapping UVs
bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=6, radius=0.5); bare=bpy.context.object; bare.name="Bare"
bare.data.uv_layers.remove(bare.data.uv_layers[0])
r=bfa.bake_from_high(RUN,"Ball_high","Bare",size=64); assert not r["ok"] and "no UV map" in r["error"], r
uvl=bare.data.uv_layers.new(name="UVMap")
for i,l in enumerate(uvl.data): l.uv=((i%4)*0.1+0.3, ((i//4)%2)*0.1+0.3)  # quads piled on one spot
r=bfa.bake_from_high(RUN,"Ball_high","Bare",size=64); print("overlap refusal:", r.get("error"))
assert not r["ok"] and "overlap" in r["error"], r
print("bake high OK")
