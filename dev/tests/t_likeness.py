import bpy, importlib.util, json, math, os, shutil, time
from mathutils import Vector
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bpy.app.driver_namespace["bfm"] = bfm
bf=bfm._bf(); RUN="bf-test-likeness"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
# an asymmetric subject: a body, a shell set back and up, a tilted stalk forward, a fin on one side
mat = bpy.data.materials.new("snail"); mat.diffuse_color = (0.75, 0.35, 0.1, 1.0)
def add(op, name, **kw):
    op(**kw); ob = bpy.context.object; ob.name = name; ob.data.materials.append(mat); return ob
add(bpy.ops.mesh.primitive_cube_add, "Body", size=1, location=(0, 0, 0.1), scale=(0.6, 0.25, 0.2))
add(bpy.ops.mesh.primitive_uv_sphere_add, "Shell", radius=0.22, location=(0.15, 0, 0.38))
add(bpy.ops.mesh.primitive_cylinder_add, "Stalk", radius=0.05, depth=0.45, location=(-0.32, 0.05, 0.32), rotation=(0, math.radians(-25), 0))
add(bpy.ops.mesh.primitive_cube_add, "Fin", size=1, location=(0.05, -0.2, 0.15), scale=(0.25, 0.18, 0.04))
names = ["Body", "Shell", "Stalk", "Fin"]
w = bpy.data.worlds.new("plain"); w.color = (0.92, 0.92, 0.9); bpy.context.scene.world = w
# the "user's reference": a known camera, off the search grid, aimed off-centre, 4:3
center = bf._world_bbox(bf._objects(names))[0]
def make_ref(path, AZ, EL, lens, dist, off):
    ref_cam = bpy.data.objects.new("RefCam", bpy.data.cameras.new("RefCam")); bpy.context.scene.collection.objects.link(ref_cam)
    ref_cam.data.lens = lens
    a, e = math.radians(AZ), math.radians(EL)
    loc = center + Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e))) * dist
    aim = center + Vector(off)
    ref_cam.location = loc; ref_cam.rotation_euler = (aim - loc).to_track_quat('-Z', 'Y').to_euler()
    d = (loc - center).normalized()
    bf.render_view(path, names, engine="BLENDER_WORKBENCH", res=(640, 480), camera="RefCam", cache=False)
    assert bpy.data.objects.get("RefCam") is not None, "render_view removed a camera it did not create"
    bpy.data.objects.remove(ref_cam)
    return math.degrees(math.atan2(d.x, -d.y)) % 360, math.degrees(math.asin(d.z))
rx = bpy.context.scene.render.resolution_x
for i, (AZ, EL, lens, dist, off) in enumerate([(117.0, 23.0, 40, 2.6, (0.12, 0.05, -0.08)), (212.0, 9.0, 60, 3.4, (-0.1, 0, 0.06))]):
    ref = os.path.join(bf.run_dir(RUN, "reference"), "user_ref.png" if i == 0 else f"user_ref{i}.png")
    exp_az, exp_el = make_ref(ref, AZ, EL, lens, dist, off)
    rm = bf._ref_mask(ref)[0]
    share = float(rm.mean()); print("reference mask share", round(share, 3))
    assert 0.03 < share < 0.6, "reference mask is not a subject on a plain background"
    m = bf.camera_match(RUN, names, ref)
    print(json.dumps({k: m[k] for k in ("azimuth_deg", "elevation_deg", "lens_mm", "shape_iou", "iou", "renders", "seconds", "ambiguous")}),
          "expected az", round(exp_az, 1), "el", round(exp_el, 1), "lens", lens)
    assert m["ok"], m
    daz = abs((m["azimuth_deg"] - exp_az + 180) % 360 - 180); delv = abs(m["elevation_deg"] - exp_el)
    print("azimuth error", round(daz, 1), "elevation error", round(delv, 1))
    assert daz <= 10 and delv <= 10, (daz, delv)
    assert m["iou"] >= 0.8 and m["shape_iou"] >= 0.85, m
assert bpy.context.scene.render.resolution_x == rx, "render resolution not restored"
ref = os.path.join(bf.run_dir(RUN, "reference"), "user_ref.png")
cam = bpy.data.objects.get("BF_LikenessCam")
assert cam is not None and cam.get("bf_guide") and cam.type == 'CAMERA', "BF_LikenessCam missing or untagged"
# likeness sheet: three panels at the reference's aspect, with a caption
sh = bf.likeness_sheet(RUN, "gate", names, ref, engine="BLENDER_WORKBENCH", res=240)
W, H = bf._bfm()._load_rgba(sh["panels"]["overlay"])[2]
SW, SH = bf._bfm()._load_rgba(sh["path"])[2]
print("sheet", SW, SH, "panel", W, H, "|", sh["caption"])
assert abs(W / H - 640 / 480) < 0.02 and (SW, SH) == (3 * W + 2 * 8, H), (SW, SH, W, H)
assert "IoU" in sh["caption"] and "reference" in sh["layout"] and sh["iou"] >= 0.8, sh
assert os.path.exists(sh["json"])
# a model that no longer matches scores lower
bpy.data.objects["Shell"].scale = (1.8, 1.8, 1.8)
sh2 = bf.likeness_sheet(RUN, "gate_bad", names, ref, engine="BLENDER_WORKBENCH", res=240)
print("iou after scaling the shell", sh2["iou"]); assert sh2["iou"] < sh["iou"] - 0.05
bpy.data.objects["Shell"].scale = (1, 1, 1)
# reference_vs_user: a clean side view passes; a two-view sheet and a cropped view are issues
rd = bf.run_dir(RUN, "reference")
side = bf.render_view(rd + "/gen_side.png", names, "LEFT", engine="BLENDER_WORKBENCH", res=320, cache=False)["path"]
front = bf.render_view(rd + "/gen_front.png", names, "FRONT", engine="BLENDER_WORKBENCH", res=320, cache=False)["path"]
two = bf.contact_sheet([side, front], rd + "/gen_two.png", cols=2)["path"]
crop = bf.render_view(rd + "/gen_crop.png", names, "LEFT", engine="BLENDER_WORKBENCH", res=320, center=center, radius=0.12, cache=False)["path"]
good = bfm.reference_vs_user(RUN, side, ref, "side")
print("vs user (side)", good["ok"], good["issues"], good["warnings"], good.get("palette_distance"), good.get("height_profile_distance"))
assert good["ok"] and good["palette_distance"] < 0.5 and os.path.exists(good["sheet"]) and os.path.exists(good["json"]), good
bad = bfm.reference_vs_user(RUN, two, ref, "front")
assert not bad["ok"] and any("figures" in i for i in bad["issues"]), bad
cr = bfm.reference_vs_user(RUN, crop, ref, "side")
assert not cr["ok"] and any("cropped" in i for i in cr["issues"]), cr
# remove_guides removes the camera and its data
cd = cam.data.name
r = bfm.remove_guides()
assert "BF_LikenessCam" in r["removed"] and bpy.data.objects.get("BF_LikenessCam") is None and cd not in bpy.data.cameras, r
print("likeness OK")
