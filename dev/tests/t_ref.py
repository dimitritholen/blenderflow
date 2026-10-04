import bpy, importlib.util, json, os, numpy as np, shutil
import os
S=os.environ["BF_SCRIPTS"]
bpy.ops.wm.read_factory_settings(use_empty=True)
spec = importlib.util.spec_from_file_location("bf_model", S+"/bf_model.py"); bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bf=bfm._bf(); RUN="bf-test-ref"; shutil.rmtree(bf.run_dir(RUN), ignore_errors=True); bfm.begin(RUN,"plan")
side=[[-0.2,0],[-0.17,0],[-0.17,0.42],[0.14,0.42],[0.14,0],[0.2,0],[0.2,0.9],[0.16,0.9],[0.16,0.47],[-0.2,0.47]]
front=[[-0.2,0],[-0.17,0],[-0.17,0.42],[0.17,0.42],[0.17,0],[0.2,0],[0.2,0.9],[-0.2,0.9]]
plan={"subject":"chair","dimensions_m":{"width":0.4,"depth":0.4,"height":0.9},"parts":[{"name":"seat","technique":"box","bbox_m":[[-0.2, -0.2, 0.42], [0.2, 0.2, 0.47]]},{"name":"back","technique":"box","bbox_m":[[-0.2, 0.16, 0.47], [0.2, 0.2, 0.9]]},{"name":"legs","technique":"box","bbox_m":[[-0.2, -0.2, 0], [0.2, 0.2, 0.42]]}],
 "identity_traits":{"backrest":["back"],"four legs":["legs"]},"outlines":{"front":front,"side":side}}
print(bfm.save_plan(RUN,plan))
# model: seat, back, 4 legs as separate blocks
bfm.block("Chair_Seat","box",(0.4,0.4,0.05),(0,0,0.445),part="seat")
bfm.block("Chair_Back","box",(0.4,0.04,0.43),(0,0.18,0.685),part="back")
for i,(x,y) in enumerate([(0.185,0.185),(-0.185,0.185),(0.185,-0.185),(-0.185,-0.185)]):
    bfm.block(f"Chair_Leg{i}","box",(0.03,0.03,0.42),(x,y,0.21),part="legs")
names=[o.name for o in bpy.data.objects if o.name.startswith("Chair")]
# synthetic generated images: draw blueprint mask into a canvas
def synth(view, path, flip=False, stretch=1.0, scale_px=500, fmt='PNG'):
    mn,mx=bfm._plan_bbox(plan); h0,h1,v0,v1=bfm._project_extent(view,mn,mx)
    g=bfm._Grid(h0-(h1-h0)*(stretch-1)/2*0, h1, v0, v1, res=scale_px, margin=0.0)
    poly=[(p[0]*stretch,p[1]) for p in bfm._outline_to_hv(view, plan["outlines"][view])]
    g=bfm._Grid(min(p[0] for p in poly),max(p[0] for p in poly),v0,v1,res=scale_px,margin=0.0)
    m=bfm._raster_polygon(poly,g)
    if flip: m=m[:,::-1]
    H,W=900,800; canvas=np.zeros((H,W),bool); oy,ox=150,(W-m.shape[1])//2+40
    canvas[oy:oy+m.shape[0], ox:ox+m.shape[1]]=m
    rgba=np.ones((H,W,4),np.float32)*np.array([0.97,0.96,0.95,1],np.float32)
    rgba[:,:,:3]+=np.random.default_rng(0).normal(0,0.01,(H,W,3)).astype(np.float32)
    rgba[canvas,0],rgba[canvas,1],rgba[canvas,2]=0.45,0.3,0.15
    rgba[oy-6:oy-1, ox-30:ox+m.shape[1]+30, :3]=0.85  # faint ground shadow line under? (bottom-up: below subject)
    img=bpy.data.images.new("syn",W,H,alpha=True); img.pixels.foreach_set(np.clip(rgba,0,1).ravel()); img.filepath_raw=path; img.file_format=fmt; img.save(); bpy.data.images.remove(img)
    return path
d=bf.run_dir(RUN,"reference")
f=synth("front",d+"/gen_front.png",stretch=1.0)
s=synth("side",d+"/gen_side.jpg",flip=True,fmt='JPEG')
print("imp front",bfm.reference_import(RUN,"front",f))
print("imp side",bfm.reference_import(RUN,"side",s))
print("consistency",bfm.reference_consistency(RUN))
m=bfm.silhouette_match(RUN,names,label="mirrored"); print(json.dumps(m)[:900])
print("imp side flip",bfm.reference_import(RUN,"side",s,flip=True))
m=bfm.silhouette_match(RUN,names,label="fixed"); print(json.dumps({v:{k:r[k] for k in ('source','iou','shape_iou','mirrored_shape_iou')} for v,r in m['views'].items()}))
emp=bpy.data.objects["BF_Reference_side"]; print("empty", emp.matrix_world.translation[:], emp.empty_display_size, emp.empty_image_offset[:], emp.scale[:])
print(bfm.step_sheet(RUN,"refcheck",names))
# stretched front -> inconsistency
f2=synth("front",d+"/gen_front_wide.png",stretch=1.4)
print("imp wide",bfm.reference_import(RUN,"front",f2)); print("consistency",bfm.reference_consistency(RUN))
print(bfm.remove_guides()); print([c.name for c in bpy.data.collections])
# reviewer safety: silhouette_match must not change the scene fingerprint
bfm.reference_import(RUN,"front",f)
fp1=bf.fingerprint(); bfm.silhouette_match(RUN,names,label="fp"); fp2=bf.fingerprint()
print("fingerprint unchanged:", fp1==fp2)
emp=bpy.data.objects["BF_Reference_front"]; print("front empty", [round(x,3) for x in emp.location], [round(x,3) for x in emp.rotation_euler], emp.scale[:], emp.hide_render)
