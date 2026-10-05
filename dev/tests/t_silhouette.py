import bpy, importlib.util, os, shutil
import numpy as np
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=False)  # keeps the default 2 m Cube, Camera and Light
spec = importlib.util.spec_from_file_location("bf_blender", S+"/bf_blender.py"); bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
RUN="bf-test-silhouette"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True)
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.08, location=(0, 0, 0.1)); bpy.context.object.name = "Small"
assert "Cube" in bpy.context.scene.objects  # 2 m cube encloses the 0.16 m subject and the review camera
def black_share(p):
    im = bpy.data.images.load(p); px = np.array(im.pixels[:]).reshape(-1, 4)[:, :3]
    bpy.data.images.remove(im); return float((px.mean(1) < 0.5).mean())
for v in ("FRONT", "LEFT", "PERSP"):
    rv = bf.render_view(os.path.join(bf.run_dir(RUN, "review"), f"sil_{v}.png"), ["Small"], v, silhouette=True, res=128, cache=False)
    share = black_share(rv["path"])
    print(v, "black share", round(share, 3))
    assert 0.05 < share < 0.6, f"{v}: silhouette is not a shape on white ({share:.2f} black)"
assert not bpy.data.objects["Cube"].hide_render, "Cube visibility not restored"
sh = bf.silhouette_sheet(RUN, "gate", ["Small"], res=128)
assert 0.05 < black_share(sh["path"]) < 0.6, sh
print("silhouette OK")
