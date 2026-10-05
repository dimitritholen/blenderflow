"""blenderflow helper, loaded into the running Blender by agents.

Load it once per Blender session (and again after any file reload) with
``execute_blender_code``:

    import bpy, importlib.util
    spec = importlib.util.spec_from_file_location("bf_blender", r"<path to this file>")
    bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
    bpy.app.driver_namespace["bf"] = bf
    result = bf.info("<run id>")

Later calls fetch it with ``bf = bpy.app.driver_namespace["bf"]``.

Every function returns plain JSON-serialisable data. Paths are returned with
forward slashes, which Blender and Python accept on every OS. Nothing here
saves over the user's file: snapshots use ``save_as_mainfile(copy=True)``.

Review helpers never edit user data. Temporary objects they create carry the
custom property ``bf_review_temp`` and are removed by ``cleanup()``.
"""

import bpy
import bmesh
import hashlib
import json
import math
import os
import tempfile
import time
from collections import deque

from mathutils import Euler, Matrix, Vector

TEMP_TAG = "bf_review_temp"
_STATE = {}  # survives between execute_blender_code calls while this module is loaded


# --------------------------------------------------------------------------
# paths and run bookkeeping
# --------------------------------------------------------------------------

def _p(path):
    return path.replace("\\", "/")


def run_dir(run_id, *sub):
    base = os.path.join(tempfile.gettempdir(), "blenderflow", run_id, *sub)
    os.makedirs(base, exist_ok=True)
    return _p(base)


def info(run_id="default"):
    """Report versions, the open file and the run directories."""
    return {
        "blender": bpy.app.version_string,
        "file": _p(bpy.data.filepath),
        "file_saved": bool(bpy.data.filepath),
        "file_dirty": bpy.data.is_dirty,
        "run_dir": run_dir(run_id),
        "review_dir": run_dir(run_id, "review"),
        "snapshot_dir": run_dir(run_id, "snapshots"),
        "scene": bpy.context.scene.name,
        "engine": bpy.context.scene.render.engine,
        "fps": bpy.context.scene.render.fps / bpy.context.scene.render.fps_base,
        "frame_range": [bpy.context.scene.frame_start, bpy.context.scene.frame_end],
        "unit_system": bpy.context.scene.unit_settings.system,
        "unit_scale": bpy.context.scene.unit_settings.scale_length,
    }


# --------------------------------------------------------------------------
# snapshot / rollback
# --------------------------------------------------------------------------

def snapshot(run_id, label):
    """Save a copy of the current scene to the run's snapshot dir.

    The open file keeps its own path and dirty state (copy=True).
    """
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    path = os.path.join(run_dir(run_id, "snapshots"), f"{label}.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True, check_existing=False, compress=True)
    return {"snapshot": _p(path), "bytes": os.path.getsize(path), "user_file": _p(bpy.data.filepath)}


def rollback(snapshot_path):
    """Reopen a snapshot. Afterwards the open file IS the snapshot copy.

    Loading a file clears bpy.app.driver_namespace, so callers must re-run
    the loader before the next helper call.
    """
    bpy.ops.wm.open_mainfile(filepath=snapshot_path)
    return {"restored": _p(snapshot_path), "open_file": _p(bpy.data.filepath)}


# --------------------------------------------------------------------------
# scene fingerprint (reviewer proves it changed nothing)
# --------------------------------------------------------------------------

def fingerprint():
    # A pending depsgraph update (e.g. right after a location change) leaves matrix_world stale,
    # which would make two fingerprints of an unchanged scene differ.
    bpy.context.view_layer.update()
    h = hashlib.sha1()
    scene = bpy.context.scene
    rows = []
    for ob in sorted(bpy.data.objects, key=lambda o: o.name):
        if ob.get(TEMP_TAG):
            continue
        row = [ob.name, ob.type, ob.data.name if ob.data else "",
               [round(v, 5) for col in ob.matrix_world for v in col],
               [m.name for m in getattr(ob, "modifiers", [])],
               [s.material.name if s.material else "" for s in ob.material_slots],
               ob.hide_viewport, ob.hide_render]
        if ob.type == 'MESH':
            me = ob.data
            row += [len(me.vertices), len(me.polygons),
                    round(sum(v.co.length for v in me.vertices), 4),
                    [u.name for u in me.uv_layers],
                    [round(sum(d.uv.x + 2 * d.uv.y for d in u.data), 4) for u in me.uv_layers],
                    sorted((a.name, a.domain, a.data_type) for a in me.attributes),
                    [p.material_index for p in me.polygons][:4096]]
        if ob.type == 'ARMATURE' and ob.pose:
            row.append([[round(v, 5) for col in pb.matrix_basis for v in col] for pb in ob.pose.bones])
            row.append([[pb.name, pb.rotation_mode,
                         [(c.name, c.type, round(c.influence, 5), c.mute) for c in pb.constraints],
                         sorted((k, str(pb[k])) for k in pb.keys())]
                        for pb in ob.pose.bones])
        ad = ob.animation_data
        row.append([ad.action.name if ad and ad.action else None,
                    sorted((d.data_path, d.driver.expression) for d in ad.drivers) if ad else []])
        rows.append(row)
    n_objects = len(rows)
    for mat in sorted(bpy.data.materials, key=lambda m: m.name):
        if mat.node_tree:
            nodes = []
            for n in sorted(mat.node_tree.nodes, key=lambda n: n.name):
                vals = []
                for s in n.inputs:
                    v = getattr(s, "default_value", None)
                    try:
                        vals.append([round(x, 5) for x in v])
                    except TypeError:
                        vals.append(round(v, 5) if isinstance(v, float) else v)
                nodes.append([n.name, n.bl_idname, vals])
            links = sorted((l.from_node.name, l.from_socket.identifier, l.to_node.name, l.to_socket.identifier)
                           for l in mat.node_tree.links)
            rows.append(["material", mat.name, nodes, links])
    rows.append([scene.frame_current, scene.frame_start, scene.frame_end,
                 scene.camera.name if scene.camera else "", scene.render.engine,
                 scene.render.resolution_x, scene.render.resolution_y,
                 sorted(m.name for m in bpy.data.materials),
                 sorted(i.name for i in bpy.data.images if i.type not in ('RENDER_RESULT', 'COMPOSITING')),
                 len(bpy.data.cameras), len(bpy.data.lights)])
    h.update(json.dumps(rows, default=str).encode())
    return {"fingerprint": h.hexdigest(), "objects": n_objects}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _objects(names):
    if not names:
        return [o for o in bpy.context.scene.objects if o.type == 'MESH' and not o.get(TEMP_TAG)]
    out = []
    for n in names:
        ob = bpy.data.objects.get(n)
        if ob is None:
            raise ValueError(f"object not found: {n}")
        out.append(ob)
    return out


def _world_bbox(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    pts = []
    for ob in objs:
        ev = ob.evaluated_get(dg)
        pts += [ev.matrix_world @ Vector(c) for c in ev.bound_box]
    if not pts:
        return Vector((0, 0, 0)), 1.0, Vector((0, 0, 0)), Vector((0, 0, 0))
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    center = (mn + mx) / 2
    radius = max((mx - mn).length / 2, 1e-3)
    return center, radius, mn, mx


# Rotation of a viewer looking along -Z, turned to look at the target.
VIEWS = {
    "FRONT": Euler((math.radians(90), 0, 0)),
    "BACK": Euler((math.radians(90), 0, math.radians(180))),
    "RIGHT": Euler((math.radians(90), 0, math.radians(90))),
    "LEFT": Euler((math.radians(90), 0, math.radians(-90))),
    "TOP": Euler((0, 0, 0)),
    "BOTTOM": Euler((math.radians(180), 0, 0)),
    "PERSP": Euler((math.radians(62), 0, math.radians(35))),
    "PERSP_BACK": Euler((math.radians(62), 0, math.radians(215))),
}


def _camera_info(view, center, radius, is_ortho, res, dist, lens=50.0):
    """What the image shows, in words a model can use: direction, projection and scale."""
    rot = VIEWS[view.upper()]
    look = rot.to_matrix() @ Vector((0, 0, -1))
    d = -look  # from the target towards the camera
    info = {"view": view.lower(), "projection": "ortho" if is_ortho else "perspective",
            "azimuth_deg": round(math.degrees(math.atan2(d.x, -d.y)), 1) + 0.0,
            "elevation_deg": round(math.degrees(math.asin(max(-1.0, min(1.0, d.z)))), 1) + 0.0,
            "looking": "towards " + ", ".join(f"{'+' if v > 0 else '-'}{a}" for a, v in zip("XYZ", look) if abs(v) > 0.3),
            "image_right": _axis_name(rot.to_matrix() @ Vector((1, 0, 0))),
            "image_up": _axis_name(rot.to_matrix() @ Vector((0, 1, 0))),
            "center_m": [round(c, 4) for c in center]}
    if is_ortho:
        info["m_per_px"] = round(radius * 2.3 / res, 6)
        info["frame_width_m"] = round(radius * 2.3, 4)
    else:
        info["lens_mm"] = lens
        info["distance_m"] = round(dist, 4)
    return info


def _user_camera_info(cam, center):
    """_camera_info for an existing camera (same azimuth / elevation convention)."""
    mw = cam.matrix_world
    loc = mw.translation
    d = (loc - Vector(center)).normalized()
    look = (mw.to_3x3() @ Vector((0, 0, -1))).normalized()
    info = {"view": cam.name, "projection": "ortho" if cam.data.type == 'ORTHO' else "perspective",
            "azimuth_deg": round(math.degrees(math.atan2(d.x, -d.y)), 1) + 0.0,
            "elevation_deg": round(math.degrees(math.asin(max(-1.0, min(1.0, d.z)))), 1) + 0.0,
            "looking": "towards " + ", ".join(f"{'+' if v > 0 else '-'}{a}" for a, v in zip("XYZ", look) if abs(v) > 0.3),
            "image_right": _axis_name(mw.to_3x3() @ Vector((1, 0, 0))),
            "image_up": _axis_name(mw.to_3x3() @ Vector((0, 1, 0))),
            "center_m": [round(c, 4) for c in center]}
    if cam.data.type != 'ORTHO':
        info["lens_mm"] = round(cam.data.lens, 1)
        info["distance_m"] = round((loc - Vector(center)).length, 4)
    return info


def _axis_name(v):
    i = max(range(3), key=lambda k: abs(v[k]))
    return ("+" if v[i] > 0 else "-") + "XYZ"[i]


def caption(panels):
    """One line per sheet panel: label, direction, projection and scale (pass it with the sheet)."""
    out = []
    for p in panels:
        c = p.get("camera") or {}
        bit = f"{p['label']}: {c.get('projection', '?')} {c.get('view', '')}, az {c.get('azimuth_deg')}°, el {c.get('elevation_deg')}°, right={c.get('image_right')}, up={c.get('image_up')}"
        if "m_per_px" in c:
            bit += f", {c['m_per_px'] * 1000:.2f} mm/px"
        out.append(bit)
    return "; ".join(out)


def _mark_temp(ob):
    ob[TEMP_TAG] = True
    if ob.data is not None:
        ob.data[TEMP_TAG] = True
    return ob


# --------------------------------------------------------------------------
# renders (deterministic evidence, no UI dependency)
# --------------------------------------------------------------------------

# The fixed review rig: (name, energy, elevation deg, azimuth deg relative to the camera).
# Azimuth 0 is the camera's own direction, positive to the camera's left.
REVIEW_RIG = (("key", 3.0, 45.0, 40.0), ("fill", 1.0, 15.0, -60.0), ("rim", 2.0, 30.0, 180.0))
REVIEW_WORLD = (0.5, 0.5, 0.5, 0.35)  # grey world colour and strength


def _review_rig(scene, cam_rot, saved):
    """Hide the scene's lights, add the review suns and a grey world; render_view restores."""
    for ob in scene.objects:
        if ob.type == 'LIGHT' and not ob.hide_render:
            ob.hide_render = True
            saved["lights"].append(ob)
    temps = []
    cam_m = cam_rot.to_matrix()
    for name, energy, elev, azim in REVIEW_RIG:
        ld = bpy.data.lights.new(f"bf_review_{name}", 'SUN')
        ld.energy = energy
        sun = _mark_temp(bpy.data.objects.new(f"bf_review_{name}", ld))
        # a sun shines along its local -Z: start on the camera's axis, swing left, then up
        sun.matrix_world = (cam_m @ Matrix.Rotation(math.radians(-azim), 3, 'Y')
                            @ Matrix.Rotation(math.radians(-elev), 3, 'X')).to_4x4()
        scene.collection.objects.link(sun)
        temps.append(sun)
    wd = bpy.data.worlds.new("bf_review_world")
    wd[TEMP_TAG] = True
    wd.use_nodes = True
    bg = next(n for n in wd.node_tree.nodes if n.type == 'BACKGROUND')
    bg.inputs['Color'].default_value = REVIEW_WORLD[:3] + (1.0,)
    bg.inputs['Strength'].default_value = REVIEW_WORLD[3]
    scene.world = wd
    vs = scene.view_settings
    try:
        vs.view_transform = 'AgX'
    except TypeError:
        vs.view_transform = 'Filmic'
    vs.look, vs.exposure = 'None', 0.0
    return temps


def render_view(path, names=None, view="PERSP", engine=None, res=512, samples=16,
                frame=None, ortho=None, add_light_if_dark=True, center=None, radius=None,
                silhouette=False, hide_collections=(), time_limit=20, cache=True, clip_to=None, light=None,
                camera=None):
    """Render the targets from a temporary camera and save a PNG.

    engine: None keeps the scene engine; "BLENDER_WORKBENCH" gives fast solid
    shading for geometry checks. Ortho views default to orthographic cameras.
    center / radius: frame a point instead of the objects' bounds (close-ups).
    silhouette: flat black shape on white (Workbench), for reading the outline. With names,
    only those objects and their children render: anything else in flat black would merge
    into the shape, and an enclosing object (the default 2 m cube around a 0.2 m model)
    would fill the frame.
    hide_collections: collections hidden from this render (e.g. a "Set").
    clip_to: metres in front of the centre that stay visible; anything nearer the camera is
    clipped away (a close-up of ear.L from the side without ear.R in front of it).
    light: None renders with the scene's own lights and world. "review" swaps in the fixed
    neutral review rig for this render only (key, fill and rim suns placed relative to the
    camera, a grey world, AgX view transform at exposure 0; the scene's lights are hidden and
    restored), so material and texture reviews look the same in every round and for every
    agent. It has no effect in Workbench, which uses its own studio light.
    time_limit: seconds per Cycles render (denoising on), so one review render stays short.
    cache: reuse an earlier render when the scene state and every parameter are identical
    (the result says "cached": true). Pass cache=False to force a fresh render.
    res: square size in pixels, or (width, height).
    camera: the name of an existing camera to render through instead of a temporary one
    (BF_LikenessCam from camera_match); its transform and lens are used as they are, so view,
    ortho, clip_to and the framing are ignored. It is never removed.
    Every touched setting is restored and the temporary camera/light removed.
    """
    res_x, res_y = (res, res) if isinstance(res, (int, float)) else (int(res[0]), int(res[1]))
    user_cam = bpy.data.objects.get(camera) if camera else None
    if camera and (user_cam is None or user_cam.type != 'CAMERA'):
        raise ValueError(f"camera not found: {camera}")
    key = None
    if cache:
        params = [view.upper(), engine, res, samples, frame, ortho, add_light_if_dark,
                  list(center) if center is not None else None, radius, silhouette, sorted(hide_collections),
                  time_limit, sorted(names) if names else None, clip_to, light]
        if user_cam is not None:  # _state_hash covers camera data, not where the camera stands
            params += [camera, [round(x, 5) for row in user_cam.matrix_world for x in row]]
        key = hashlib.sha1((_state_hash() + json.dumps(params, default=str)).encode()).hexdigest()
        hit = _cache_get(path, key)
        if hit:
            return {"path": _p(path), "view": view, "engine": engine or bpy.context.scene.render.engine,
                    "seconds": 0.0, "cached": True, "temp_light_added": None, "camera": _cache_meta(path, key)}
    scene = bpy.context.scene
    r = scene.render
    saved = {
        "camera": scene.camera, "engine": r.engine, "rx": r.resolution_x, "ry": r.resolution_y,
        "pct": r.resolution_percentage, "fp": r.filepath, "fmt": r.image_settings.file_format,
        "frame": scene.frame_current, "film": r.film_transparent,
        "eevee": scene.eevee.taa_render_samples,
        "cycles": scene.cycles.samples if hasattr(scene, "cycles") else None,
        "cycles_tl": scene.cycles.time_limit if hasattr(scene, "cycles") else None,
        "cycles_dn": scene.cycles.use_denoising if hasattr(scene, "cycles") else None,
        "wb_light": scene.display.shading.light, "wb_color": scene.display.shading.color_type,
        "wb_single": tuple(scene.display.shading.single_color),
        "wb_outline": scene.display.shading.show_object_outline, "world": scene.world,
        "wb_bg": (scene.display.shading.background_type, tuple(scene.display.shading.background_color)),
        "view": (scene.view_settings.view_transform, scene.view_settings.look, scene.view_settings.exposure),
        "colls": {n: bpy.data.collections[n].hide_render for n in hide_collections if n in bpy.data.collections},
        "lights": [],
        "hidden": [],
    }
    temps = []
    try:
        if frame is not None:
            scene.frame_set(frame)
        objs = _objects(names)
        bc, br, _, _ = _world_bbox(objs)
        center = Vector(center) if center is not None else bc
        radius = radius if radius is not None else br
        for n in saved["colls"]:
            bpy.data.collections[n].hide_render = True
        if user_cam is not None:
            rot = user_cam.matrix_world.to_euler()
            scene.camera = user_cam
            cam_info = _user_camera_info(user_cam, center)
        else:
            rot = VIEWS[view.upper()]
            look = rot.to_matrix() @ Vector((0, 0, -1))
            cam_data = bpy.data.cameras.new("bf_review_cam")
            cam = _mark_temp(bpy.data.objects.new("bf_review_cam", cam_data))
            scene.collection.objects.link(cam)
            temps.append(cam)
            is_ortho = ortho if ortho is not None else not view.upper().startswith("PERSP")
            if is_ortho:
                cam_data.type = 'ORTHO'
                cam_data.ortho_scale = radius * 2.3
                dist = radius * 4
            else:
                cam_data.lens = 50
                fov = cam_data.angle
                dist = radius / math.sin(fov / 2) * 1.05
            cam_data.clip_end = max(1000.0, dist * 4)
            cam_data.clip_start = min(0.01, radius / 100)
            if clip_to is not None:
                cam_data.clip_start = max(cam_data.clip_start, dist - clip_to)
            cam.matrix_world = Matrix.Translation(center - look * dist) @ rot.to_matrix().to_4x4()
            scene.camera = cam
            cam_info = _camera_info(view, center, radius, is_ortho, max(res_x, res_y), dist, cam_data.lens)

        if silhouette:
            engine = 'BLENDER_WORKBENCH'
        if engine:
            r.engine = engine
        if r.engine == 'BLENDER_WORKBENCH':
            scene.display.shading.light = 'STUDIO'
            scene.display.shading.color_type = 'MATERIAL'
        if silhouette and names:
            keep = {o.name for o in objs}
            for o in scene.objects:  # children ride along with their parent (eyes, a hat)
                p = o.parent
                while p is not None and o.name not in keep:
                    if p.name in keep:
                        keep.add(o.name)
                    p = p.parent
            for o in scene.objects:
                if o.name not in keep and not o.hide_render and o.type not in ('CAMERA', 'LIGHT'):
                    o.hide_render = True
                    saved["hidden"].append(o)
        if silhouette:
            sh = scene.display.shading
            sh.light, sh.color_type, sh.single_color = 'FLAT', 'SINGLE', (0.0, 0.0, 0.0)
            sh.show_object_outline = False
            sh.background_type, sh.background_color = 'VIEWPORT', (1.0, 1.0, 1.0)
            vs = scene.view_settings
            vs.view_transform, vs.look, vs.exposure = 'Standard', 'None', 0.0
            wd = bpy.data.worlds.new("bf_review_world")
            wd[TEMP_TAG] = True
            wd.color = (1.0, 1.0, 1.0)
            scene.world = wd
        if light == "review" and r.engine != 'BLENDER_WORKBENCH':
            temps += _review_rig(scene, rot, saved)
        lit = any(o.type == 'LIGHT' and not o.hide_render for o in scene.objects)
        world_bright = False
        w = scene.world
        if w and w.node_tree:
            bg = next((n for n in w.node_tree.nodes if n.type == 'BACKGROUND'), None)
            if bg and not bg.inputs['Color'].is_linked:
                c = bg.inputs['Color'].default_value
                world_bright = (c[0] + c[1] + c[2]) * bg.inputs['Strength'].default_value > 0.6
            elif bg:
                world_bright = True
        if add_light_if_dark and r.engine != 'BLENDER_WORKBENCH' and not lit and not world_bright:
            ld = bpy.data.lights.new("bf_review_sun", 'SUN')
            ld.energy = 3.0
            sun = _mark_temp(bpy.data.objects.new("bf_review_sun", ld))
            sun.rotation_euler = Euler((math.radians(50), 0, math.radians(30)))
            scene.collection.objects.link(sun)
            temps.append(sun)

        r.resolution_x = res_x
        r.resolution_y = res_y
        r.resolution_percentage = 100
        r.image_settings.file_format = 'PNG'
        r.film_transparent = False
        scene.eevee.taa_render_samples = samples
        if hasattr(scene, "cycles"):
            scene.cycles.samples = samples
            scene.cycles.use_denoising = True
            if time_limit:
                scene.cycles.time_limit = time_limit
        r.filepath = path
        t = time.time()
        bpy.ops.render.render(write_still=True)
        if key:
            _cache_put(path, key, cam_info)
        return {"path": _p(path), "view": view, "engine": r.engine, "seconds": round(time.time() - t, 2),
                "cached": False, "temp_light_added": len(temps) > 1, "camera": cam_info}
    finally:
        scene.camera = saved["camera"]
        r.engine = saved["engine"]
        r.resolution_x, r.resolution_y, r.resolution_percentage = saved["rx"], saved["ry"], saved["pct"]
        r.filepath, r.image_settings.file_format, r.film_transparent = saved["fp"], saved["fmt"], saved["film"]
        scene.eevee.taa_render_samples = saved["eevee"]
        if saved["cycles"] is not None:
            scene.cycles.samples = saved["cycles"]
            scene.cycles.time_limit = saved["cycles_tl"]
            scene.cycles.use_denoising = saved["cycles_dn"]
        scene.display.shading.light, scene.display.shading.color_type = saved["wb_light"], saved["wb_color"]
        scene.display.shading.single_color = saved["wb_single"]
        scene.display.shading.show_object_outline = saved["wb_outline"]
        scene.display.shading.background_type, scene.display.shading.background_color = saved["wb_bg"]
        scene.view_settings.view_transform, scene.view_settings.look, scene.view_settings.exposure = saved["view"]
        tmp_world = scene.world if scene.world is not saved["world"] else None
        scene.world = saved["world"]
        if tmp_world is not None and tmp_world.get(TEMP_TAG):
            bpy.data.worlds.remove(tmp_world)
        for n, h in saved["colls"].items():
            bpy.data.collections[n].hide_render = h
        for ob in saved["lights"] + saved["hidden"]:
            ob.hide_render = False
        if scene.frame_current != saved["frame"]:
            scene.frame_set(saved["frame"])
        for ob in temps:
            data = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            elif isinstance(data, bpy.types.Light):
                bpy.data.lights.remove(data)


def presentation_set(run_id, prefix, names, engine=None, closeups=None, hide_collections=(), res=512, samples=16,
                     time_limit=20, light="review"):
    """The standard images every review hands to the critic, plus contact sheets.

    beauty (3/4 front, target engine), front, side, back 3/4, plus black-on-white
    silhouettes from the front, side and 3/4. closeups: {"label": [x, y, z, radius]}
    for regions that carry the subject's identity (face, hands, paws...).
    Read the sheets, not the single images: one sheet costs a fraction of the tokens.
    sheets: views (beauty, front / side, back34), silhouettes, closeups.
    light: "review" (default) renders under the fixed review rig, so rounds stay comparable;
    None uses the scene's own lights (lighting stage and FINAL).
    """
    out = {}
    d = run_dir(run_id, "review")
    shots = [("beauty", "PERSP", engine, False), ("front", "FRONT", engine, False),
             ("side", "LEFT", engine, False), ("back34", "PERSP_BACK", engine, False),
             ("sil_front", "FRONT", None, True), ("sil_side", "LEFT", None, True), ("sil_34", "PERSP", None, True)]
    cams = {}
    for label, view, eng, sil in shots:
        path = os.path.join(d, f"{prefix}_present_{label}.png")
        rv = render_view(path, names, view, engine=eng, res=res, samples=samples, ortho=False,
                         silhouette=sil, hide_collections=hide_collections, time_limit=time_limit, light=light)
        out[label], cams[label] = rv["path"], rv.get("camera")
    for label, (x, y, z, rad) in (closeups or {}).items():
        path = os.path.join(d, f"{prefix}_present_close_{label}.png")
        rv = render_view(path, names, "PERSP", engine=engine, res=res, samples=samples,
                         center=(x, y, z), radius=rad, ortho=False,
                         hide_collections=hide_collections, time_limit=time_limit, light=light)
        out[f"close_{label}"], cams[f"close_{label}"] = rv["path"], rv.get("camera")
    sheets = {
        "views": contact_sheet([out["beauty"], out["front"], out["side"], out["back34"]],
                               os.path.join(d, f"{prefix}_sheet_views.png"), cols=2)["path"],
        "silhouettes": contact_sheet([out["sil_front"], out["sil_side"], out["sil_34"]],
                                     os.path.join(d, f"{prefix}_sheet_silhouettes.png"), cols=3)["path"],
    }
    close = [v for k, v in out.items() if k.startswith("close_")]
    if close:
        sheets["closeups"] = contact_sheet(close, os.path.join(d, f"{prefix}_sheet_closeups.png"),
                                           cols=min(3, len(close)))["path"]
    out["sheets"] = sheets
    out["sheet_layout"] = {"views": "beauty | front / side | back 3/4", "silhouettes": "front | side | 3/4",
                           "closeups": " | ".join(k[6:] for k in out if k.startswith("close_"))}
    groups = {"views": ["beauty", "front", "side", "back34"], "silhouettes": ["sil_front", "sil_side", "sil_34"],
              "closeups": [k for k in cams if k.startswith("close_")]}
    out["captions"] = {g: caption([{"label": k, "camera": cams.get(k)} for k in ks])
                       for g, ks in groups.items() if g in sheets}
    return out


def render_views(run_id, prefix, names=None, views=("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM", "PERSP"),
                 engine="BLENDER_WORKBENCH", res=384, samples=16, frame=None, light="review"):
    """Render each view and stitch them into one contact sheet (read the sheet, not the singles).

    light: "review" uses the fixed review rig in EEVEE and Cycles; None the scene's own lights."""
    out = []
    for v in views:
        path = os.path.join(run_dir(run_id, "review"), f"{prefix}_{v.lower()}.png")
        out.append(render_view(path, names, v, engine=engine, res=res, samples=samples, frame=frame, light=light))
    sheet = contact_sheet([o["path"] for o in out], os.path.join(run_dir(run_id, "review"), f"{prefix}_sheet.png"),
                          cols=4)
    return {"renders": [o["path"] for o in out], "sheet": sheet["path"],
            "sheet_layout": " | ".join(v.lower() for v in views) + " (4 per row)",
            "caption": caption([{"label": v.lower(), "camera": o.get("camera")} for v, o in zip(views, out)])}


def _part_bounds(part, names=None):
    """Objects that carry ``part`` (a vertex group with weight >= 0.5, or an object of that name)
    and the world bounds of those vertices on the evaluated mesh (modifiers applied)."""
    dg = bpy.context.evaluated_depsgraph_get()
    obs, pts = [], []
    for ob in _objects(names):
        if ob.type != 'MESH':
            continue
        vg = ob.vertex_groups.get(part)
        if vg is None:
            if ob.name == part:
                ev = ob.evaluated_get(dg)
                obs.append(ob)
                pts += [ev.matrix_world @ Vector(c) for c in ev.bound_box]
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            gi = vg.index
            found = [ev.matrix_world @ v.co for v in me.vertices
                     if any(g.group == gi and g.weight >= 0.5 for g in v.groups)]
        finally:
            ev.to_mesh_clear()
        if found:
            obs.append(ob)
            pts += found
    if not pts:
        return [], None, None
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return obs, mn, mx


def part_view(run_id, part, views=("FRONT", "LEFT", "PERSP"), margin=0.15, engine="BLENDER_WORKBENCH", res=384,
              label=None, names=None, samples=16, time_limit=20, light="review"):
    """Close-up renders of one part with everything else hidden, as one captioned sheet.

    The camera frames the part's vertices on the evaluated mesh (its vertex group; an object
    named like the part also counts), or the part's bbox_m in plan.json when no mesh carries it
    yet, plus ``margin``. Only the objects carrying the part render; every other object is
    hidden for these renders and restored afterwards, except objects that overlap the part
    (eyes, teeth, a hat), their children and grooms on a kept surface. Geometry between the
    camera and the part is clipped away, so a side view of ear.L is not hidden behind ear.R
    or the head; clipped neighbours can show open cut faces, which are not defects. Use it
    while fixing a part and in DELTA reviews: a face fills the frame instead of 40 px of a
    full-body sheet. Renders are cached like render_view. names: limit the search to these objects.
    light: "review" (default) uses the fixed review rig in EEVEE and Cycles; None the scene's lights.
    """
    obs, mn, mx = _part_bounds(part, names)
    source = "mesh"
    if not obs:
        path = os.path.join(run_dir(run_id), "plan.json")
        plan = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                plan = json.load(fh)
        bb = next((p.get("bbox_m") for p in plan.get("parts", []) if p.get("name") == part), None)
        if not bb:
            raise ValueError(f"no object carries part '{part}' and plan.json has no bbox_m for it")
        mn, mx, source = Vector(bb[0]), Vector(bb[1]), "plan"
        obs = _objects(names)
    center = (mn + mx) / 2
    radius = max((mx - mn).length / 2, 1e-3) * (1 + margin)
    keep = {o.name for o in obs}
    scene_obs = [o for o in bpy.context.scene.objects
                 if o.type not in ('LIGHT', 'CAMERA') and not o.get(TEMP_TAG) and not o.hide_render]
    for o in scene_obs:  # whatever sits on the part belongs in the close-up
        if o.name not in keep and o.type != 'EMPTY':
            _, _, omn, omx = _world_bbox([o])
            if all(omn[i] <= mx[i] and omx[i] >= mn[i] for i in range(3)):
                keep.add(o.name)
    grew = True
    while grew:  # children of kept objects, and grooms on a kept surface
        grew = False
        for o in scene_obs:
            surf = getattr(o.data, "surface", None) if o.type == 'CURVES' else None
            if o.name not in keep and ((o.parent and o.parent.name in keep) or (surf and surf.name in keep)):
                keep.add(o.name)
                grew = True
    hidden = [o for o in scene_obs if o.name not in keep]
    half = (mx - mn) / 2
    label = label or part.replace(".", "_")
    d = run_dir(run_id, "review")
    out = []
    try:
        for o in hidden:
            o.hide_render = True
        for v in views:
            path = os.path.join(d, f"{label}_part_{v.lower()}.png")
            look = VIEWS[v.upper()].to_matrix() @ Vector((0, 0, -1))
            depth = sum(abs(look[i]) * half[i] for i in range(3)) + 0.3 * radius  # slack for eyes, noses
            out.append(render_view(path, sorted(keep), v, engine=engine, res=res, samples=samples,
                                   center=tuple(center), radius=radius, time_limit=time_limit, clip_to=depth,
                                   light=light))
    finally:
        for o in hidden:
            o.hide_render = False
    sheet = contact_sheet([o["path"] for o in out], os.path.join(d, f"{label}_part_sheet.png"), cols=len(out))
    return {"part": part, "objects": sorted(keep), "bounds_from": source,
            "bbox_m": [[round(c, 4) for c in mn], [round(c, 4) for c in mx]],
            "sheet": sheet["path"], "sheet_layout": " | ".join(v.lower() for v in views),
            "caption": caption([{"label": v.lower(), "camera": o.get("camera")} for v, o in zip(views, out)]),
            "renders": [o["path"] for o in out], "cached": all(o.get("cached") for o in out)}


def silhouette_sheet(run_id, label, names, res=384):
    """Front and side (orthographic) and 3/4 silhouettes, black on white, in one image."""
    d = run_dir(run_id, "review")
    paths, panels = [], []
    for v, lab in (("FRONT", "front"), ("LEFT", "side"), ("PERSP", "3/4")):
        path = os.path.join(d, f"{label}_sil_{v.lower()}.png")
        rv = render_view(path, names, v, silhouette=True, res=res)
        paths.append(rv["path"])
        panels.append({"label": lab, "camera": rv.get("camera")})
    return {"path": contact_sheet(paths, os.path.join(d, f"{label}_silhouettes.png"), cols=3)["path"],
            "layout": "front | side | 3/4", "caption": caption(panels)}


# --------------------------------------------------------------------------
# likeness: the model seen the way the user's reference image sees the subject
# --------------------------------------------------------------------------

LIKENESS_CAM = "BF_LikenessCam"
GUIDE_TAG = "bf_guide"  # bf_model's guide tag: bfm.remove_guides() removes the camera


def _bfm():
    """bf_model, from the namespace or loaded from next to this file (for its image masking)."""
    bfm = bpy.app.driver_namespace.get("bfm")
    if bfm is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "bf_model", os.path.join(os.path.dirname(os.path.abspath(__file__)), "bf_model.py"))
        bfm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bfm)
        bpy.app.driver_namespace["bfm"] = bfm
    return bfm


def _ref_mask(ref_png, max_side=256, threshold=0.15):
    """Foreground mask of a reference image (bottom-up rows, like Blender pixels), with the
    masking reference_import uses. Pieces at least 5% of the largest one are kept (eyes on stalks)."""
    import numpy as np
    bfm = _bfm()
    px, step, size = bfm._load_rgba(ref_png, max_side=max_side)
    raw, method = bfm._image_mask(px, threshold, step)
    comps = bfm._components(raw)
    mask = np.zeros(raw.shape, dtype=bool)
    if comps:
        big = max(len(c) for c in comps)
        for c in comps:
            if len(c) >= 0.05 * big:
                mask.ravel()[c] = True
    return bfm._fill_small_holes(mask), size, method


def _resample(a, w, h):
    """Nearest-neighbour resample of an (h0, w0[, c]) array to (h, w[, c])."""
    import numpy as np
    h0, w0 = a.shape[:2]
    ys = np.minimum(((np.arange(h) + 0.5) * h0 / h).astype(int), h0 - 1)
    xs = np.minimum(((np.arange(w) + 0.5) * w0 / w).astype(int), w0 - 1)
    return a[ys][:, xs]


def _sil_mask(path):
    px = _bfm()._load_rgba(path)[0]
    return px[:, :, :3].mean(axis=2) < 0.5


def _likeness_camera():
    cam = bpy.data.objects.get(LIKENESS_CAM)
    if cam is None or cam.type != 'CAMERA':
        cam = bpy.data.objects.new(LIKENESS_CAM, bpy.data.cameras.new(LIKENESS_CAM))
        bpy.context.scene.collection.objects.link(cam)  # not BF_Guides: that collection never renders
    cam[GUIDE_TAG] = True
    cam.data.type = 'PERSP'
    cam.data.sensor_fit = 'AUTO'
    return cam


def _aim(cam, center, az, el, dist):
    """Put the camera at azimuth / elevation (degrees; azimuth 0 = on -Y looking at the front,
    90 = on +X, as in every caption) and distance from center, looking at center."""
    a, e = math.radians(az), math.radians(el)
    d = Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)))
    loc = Vector(center) + d * dist
    cam.matrix_world = Matrix.Translation(loc) @ (Vector(center) - loc).to_track_quat('-Z', 'Y').to_matrix().to_4x4()


def _world_points(objs):
    import numpy as np
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for ob in objs:
        if ob.type != 'MESH':
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            co = np.empty(len(me.vertices) * 3)
            me.vertices.foreach_get("co", co)
            mw = np.array(ev.matrix_world)
            out.append(co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3])
        finally:
            ev.to_mesh_clear()
    return np.concatenate(out) if out else np.zeros((0, 3))


def _projected_box(cam, pts, w, h):
    """(u0, u1, v0, v1) of the points in the camera image, as fractions (v up), shift included."""
    import numpy as np
    bpy.context.view_layer.update()
    P = np.array(cam.calc_matrix_camera(bpy.context.evaluated_depsgraph_get(), x=w, y=h))
    V = np.array(cam.matrix_world.inverted())
    hc = np.c_[pts, np.ones(len(pts))] @ (P @ V).T
    ndc = hc[:, :2] / hc[:, 3:4]
    u, v = (ndc[:, 0] + 1) / 2, (ndc[:, 1] + 1) / 2
    return float(u.min()), float(u.max()), float(v.min()), float(v.max())


def camera_match(run_id, names, ref_png, label="likeness", res=256, search_res=96,
                 lenses=(24.0, 35.0, 50.0, 85.0), threshold=0.15):
    """Find the camera that sees the model the way the reference image sees the subject.

    ref_png: the user's own image (a 3/4 render, a drawing, a photo on a plain background).
    Its foreground is masked with the reference_import masking. The search renders
    black-on-white Workbench silhouettes at search_res px and compares them with the mask
    by shape IoU (both scaled to the same height, so framing does not matter yet):
    azimuth every 30 degrees at elevations 0, 20 and 40, then the two best directions at
    least 45 degrees apart refined in 10 / 7.5 degree steps and the better one in 5 / 4
    degree steps. The framing is then solved exactly per lens: distance and lens shift are
    set so the model's projected box matches the subject's box in the reference (same
    aspect); the lens with the best pixel IoU wins (50 mm unless another beats it by 0.01).
    About 60 renders in all; one final render at res px (long side) gives the pixel IoU.

    Creates or updates the camera BF_LikenessCam (in the scene collection, tagged bf_guide,
    so bfm.remove_guides() removes it; it never ships). The lens is weakly determined by a
    silhouette: read it as a hint. ambiguous: a different direction (more than 40 degrees
    away) scored within 0.02, typical for a symmetric subject seen from the side.
    Returns {"ok", "camera", "azimuth_deg", "elevation_deg", "lens_mm", "distance_m",
    "shift", "resolution", "shape_iou", "iou", "alternatives", "ambiguous", "renders",
    "seconds", "ref_mask_png", "model_png", "json"}; evidence in <review>/<label>_camera.json.
    """
    import numpy as np
    t0 = time.time()
    bfm = _bfm()
    d = run_dir(run_id, "review")
    ref, (W0, H0), method = _ref_mask(ref_png, threshold=threshold)
    bb = bfm._bbox_mask(ref)
    if bb is None or ref.sum() < 0.002 * ref.size:
        return {"ok": False, "issues": ["no subject found against the background of the reference"],
                "ref_png": _p(ref_png)}
    objs = _objects(names)
    center, radius, _, _ = _world_bbox(objs)
    pts = _world_points(objs)
    cam = _likeness_camera()
    cam.data.shift_x = cam.data.shift_y = 0.0
    cam.data.clip_start = min(0.01, radius / 100)
    cam.data.clip_end = max(1000.0, radius * 40)
    tmp = os.path.join(d, f"{label}_camsearch.png")
    scores = {}

    def score(az, el, lens=50.0):
        az = az % 360.0
        k = (round(az, 2), round(el, 2), lens)
        if k not in scores:
            cam.data.lens = lens
            _aim(cam, center, az, el, radius / math.sin(cam.data.angle / 2) * 1.1)
            render_view(tmp, names, silhouette=True, res=search_res, camera=cam.name, cache=False)
            scores[k] = bfm._shape_iou(_sil_mask(tmp), ref)
        return scores[k]

    for el in (0.0, 20.0, 40.0):
        for az in range(0, 360, 30):
            score(float(az), el)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    seeds = [ranked[0][0]]
    for k, _s in ranked[1:]:
        if abs((k[0] - seeds[0][0] + 180) % 360 - 180) >= 45:
            seeds.append(k)
            break

    def refine(az, el, daz, del_):
        best = (score(az, el), az, el)
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                if i or j:
                    e = max(-30.0, min(80.0, el + j * del_))
                    s = score(az + i * daz, e)
                    if s > best[0]:
                        best = (s, (az + i * daz) % 360, e)
        return best

    cands = [refine(k[0], k[1], 10.0, 7.5) for k in seeds]
    _s, az, el = max(cands)
    _s, az, el = refine(az, el, 5.0, 4.0)
    best_s = score(az, el)

    # framing: the reference's aspect, distance and lens shift to match its subject box
    rh, rw = ref.shape
    W, H = (res, max(16, int(round(res * H0 / W0)))) if W0 >= H0 else (max(16, int(round(res * W0 / H0))), res)
    x0, x1, y0, y1 = bb
    ru0, ru1, rv0, rv1 = x0 / rw, (x1 + 1) / rw, y0 / rh, (y1 + 1) / rh

    def frame(lens):
        cam.data.lens = lens
        cam.data.shift_x = cam.data.shift_y = 0.0
        dist = radius / math.sin(cam.data.angle / 2) * 1.1
        for _ in range(5):
            _aim(cam, center, az, el, dist)
            u0, u1, v0, v1 = _projected_box(cam, pts, W, H)
            dist *= math.sqrt(max(1e-6, (u1 - u0) / (ru1 - ru0)) * max(1e-6, (v1 - v0) / (rv1 - rv0)))
            _aim(cam, center, az, el, dist)
            u0, u1, v0, v1 = _projected_box(cam, pts, W, H)
            cam.data.shift_x += ((u0 + u1) / 2 - (ru0 + ru1) / 2) * W / max(W, H)
            cam.data.shift_y += ((v0 + v1) / 2 - (rv0 + rv1) / 2) * H / max(W, H)
        return dist

    # the lens: each one framed, then compared by pixel IoU at the search size (50 mm unless beaten by 0.01)
    sw, sh = max(16, W * search_res // max(W, H)), max(16, H * search_res // max(W, H))
    small = _resample(ref, sw, sh)
    lens_iou = {}
    for ln in sorted(set(lenses) | {50.0}):
        frame(ln)
        render_view(tmp, names, silhouette=True, res=(sw, sh), camera=cam.name, cache=False)
        lens_iou[ln] = bfm._iou(_sil_mask(tmp), small)
    lens = max(lens_iou, key=lambda ln: lens_iou[ln] - (0.0 if ln == 50.0 else 0.01))
    dist = frame(lens)
    box = _projected_box(cam, pts, W, H)

    model_png = os.path.join(d, f"{label}_camera_model.png")
    render_view(model_png, names, silhouette=True, res=(W, H), camera=cam.name, cache=False)
    model = _sil_mask(model_png)
    target = _resample(ref, W, H)
    iou = bfm._iou(model, target)
    ref_mask_png = os.path.join(d, f"{label}_camera_refmask.png")
    bfm._save_mask_png(ref_mask_png, [(target, (0.0, 0.0, 0.0))])
    if os.path.exists(tmp):
        os.remove(tmp)

    alts, ambiguous = [], False
    for (a, e, ln), s in sorted(scores.items(), key=lambda kv: -kv[1]):
        far = abs((a - az + 180) % 360 - 180) > 40
        if far and not any(abs((a - x["azimuth_deg"] + 180) % 360 - 180) <= 40 for x in alts):
            alts.append({"azimuth_deg": a, "elevation_deg": e, "shape_iou": round(s, 3)})
            ambiguous = ambiguous or s >= best_s - 0.02
        if len(alts) == 3:
            break
    cam["bf_ref_png"] = _p(ref_png)
    cam["bf_resolution"] = [W, H]
    out = {"ok": True, "camera": cam.name, "azimuth_deg": round(az % 360, 1), "elevation_deg": round(el, 1),
           "lens_mm": lens, "distance_m": round(dist, 4),
           "shift": [round(cam.data.shift_x, 4), round(cam.data.shift_y, 4)], "resolution": [W, H],
           "shape_iou": round(best_s, 3), "iou": round(iou, 3),
           "box_model": [round(x, 3) for x in box], "box_reference": [round(x, 3) for x in (ru0, ru1, rv0, rv1)],
           "lens_iou": {str(k): round(v, 3) for k, v in lens_iou.items()},
           "alternatives": alts, "ambiguous": ambiguous, "renders": len(scores) + len(lens_iou) + 1,
           "seconds": round(time.time() - t0, 1), "mask_method": method,
           "ref_png": _p(ref_png), "ref_mask_png": _p(ref_mask_png), "model_png": _p(model_png),
           "note": "the lens is weakly determined by a silhouette; the IoU is evidence for the critic, not a gate"}
    path = os.path.join(d, f"{label}_camera.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    out["json"] = _p(path)
    return out


def likeness_sheet(run_id, label, names, ref_png, engine=None, res=384, light="review"):
    """The user's reference next to the model seen from the same camera, and their outlines.

    Panels, left to right, all at the reference's aspect: the reference | the model rendered
    through BF_LikenessCam (engine None keeps the scene engine; light as in render_view) |
    the overlay: grey = both, red = only the model, blue = only the reference (the colours of
    silhouette_match's diffs), with the reference's outline in dark blue. Run camera_match
    before it at every gate (the model changes between gates); it runs camera_match itself
    only when BF_LikenessCam is missing or was matched to another image.
    Hand the sheet to the critic after the blind read: its left panel is the user's image.
    Returns {"path", "layout", "caption", "iou", "shape_iou", "panels", "camera", "json"}.
    """
    import numpy as np
    bfm = _bfm()
    d = run_dir(run_id, "review")
    cam = bpy.data.objects.get(LIKENESS_CAM)
    match = None
    if cam is None or cam.get("bf_ref_png") != _p(ref_png):
        match = camera_match(run_id, names, ref_png, label=label)
        if not match.get("ok"):
            return match
        cam = bpy.data.objects[LIKENESS_CAM]
    aspect = cam["bf_resolution"][0] / cam["bf_resolution"][1]
    W, H = (res, max(16, int(round(res / aspect)))) if aspect >= 1 else (max(16, int(round(res * aspect))), res)

    px = bfm._load_rgba(ref_png)[0]
    a = px[:, :, 3:4]
    px[:, :, :3] = px[:, :, :3] * a + (1.0 - a)
    px[:, :, 3] = 1.0
    ref_panel = os.path.join(d, f"{label}_likeness_ref.png")
    bfm._save_rgba(ref_panel, _resample(px, W, H))
    model_panel = os.path.join(d, f"{label}_likeness_model.png")
    rv = render_view(model_panel, names, engine=engine, res=(W, H), camera=cam.name, light=light)
    sil = os.path.join(d, f"{label}_likeness_sil.png")
    render_view(sil, names, silhouette=True, res=(W, H), camera=cam.name)
    model = _sil_mask(sil)
    ref = _resample(_ref_mask(ref_png)[0], W, H)
    outline = ref & ~bfm._erode(ref)
    overlay = os.path.join(d, f"{label}_likeness_overlay.png")
    bfm._save_mask_png(overlay, [(model & ref, (0.55, 0.55, 0.55)), (model & ~ref, (0.85, 0.1, 0.1)),
                                 (ref & ~model, (0.15, 0.35, 0.95)), (outline, (0.05, 0.1, 0.45))])
    iou, s_iou = bfm._iou(model, ref), bfm._shape_iou(model, ref)
    sheet = contact_sheet([ref_panel, model_panel, overlay], os.path.join(d, f"{label}_likeness.png"), cols=3)
    c = rv.get("camera") or {}
    cap = (f"left: the user's reference; middle: the model through {LIKENESS_CAM} ({c.get('projection')}, "
           f"az {c.get('azimuth_deg')}°, el {c.get('elevation_deg')}°, lens {c.get('lens_mm')} mm, "
           f"right={c.get('image_right')}, up={c.get('image_up')}); right: overlay, grey = both, red = only the "
           f"model, blue = only the reference, dark blue line = the reference's outline; "
           f"silhouette IoU {iou:.2f} (shape IoU {s_iou:.2f})")
    out = {"path": sheet["path"], "layout": "reference | model from the reference's camera | overlay",
           "caption": cap, "iou": round(iou, 3), "shape_iou": round(s_iou, 3),
           "panels": {"reference": _p(ref_panel), "model": rv["path"], "overlay": _p(overlay)},
           "camera": c, "camera_match": match}
    path = os.path.join(d, f"{label}_likeness.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    out["json"] = _p(path)
    return out


GALLERY_SECTIONS = (("reference", "References and blueprint"), ("review", "Reviews and gates"),
                    ("steps", "Modeler step sheets"), ("research", "Research photos"))


def gallery(run_id, open_browser=True, refresh_s=5, per_section=80):
    """Write <run_dir>/gallery.html: every image of the run, newest first, grouped by folder.

    Sections: references (with the prompt each generated image was made from, from its
    *.prompt.txt), review and gate renders, the modeler's step sheets, research photos, plus
    the tail of log.md. The page reloads itself every refresh_s seconds, so call this after
    each gate or phase and a browser left open keeps up. With open_browser, the first call
    that finds an image opens the page in the default browser, once per run (a marker file
    remembers it). Returns {"path", "images", "opened"}.
    """
    import html
    root = run_dir(run_id)
    out = os.path.join(root, "gallery.html")
    esc = html.escape
    parts, total = [], 0
    for sub, title in GALLERY_SECTIONS:
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        imgs = [f for f in os.listdir(d) if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
        imgs.sort(key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
        if not imgs:
            continue
        total += len(imgs)
        cards = []
        for f in imgs[:per_section]:
            fp = os.path.join(d, f)
            stamp = time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(fp)))
            prompt = os.path.splitext(fp)[0] + ".prompt.txt"
            extra = ""
            if os.path.exists(prompt):
                with open(prompt, encoding="utf-8", errors="replace") as fh:
                    extra = f"<details><summary>prompt</summary><pre>{esc(fh.read())}</pre></details>"
            rel = f"{sub}/{f}"
            cards.append(f'<figure><a href="{esc(rel)}" target="_blank"><img loading="lazy" src="{esc(rel)}"></a>'
                         f"<figcaption><b>{esc(f)}</b> <span>{stamp}</span>{extra}</figcaption></figure>")
        more = f"<p class=more>{len(imgs) - per_section} older not shown</p>" if len(imgs) > per_section else ""
        parts.append(f"<section><h2>{esc(title)} <small>{len(imgs)}</small></h2><div class=grid>"
                     + "".join(cards) + f"</div>{more}</section>")
    log = os.path.join(root, "log.md")
    if os.path.exists(log):
        with open(log, encoding="utf-8", errors="replace") as fh:
            tail = fh.read().splitlines()[-40:]
        parts.append("<section><h2>Log <small>last 40 lines</small></h2><pre class=log>"
                     + esc(chr(10).join(tail)) + "</pre></section>")
    page = f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv=refresh content="{int(refresh_s)}"><title>{esc(run_id)} gallery</title><style>
:root{{--bg:#f6f5f2;--fg:#1d1d1b;--mut:#6b6a66;--card:#fff;--line:#e2e0da}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161615;--fg:#ecebe7;--mut:#9d9b95;--card:#22221f;--line:#34332f}}}}
body{{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}}
h1{{font-size:18px;margin:0 0 4px}} h2{{font-size:15px;margin:24px 0 8px}} small,span,.more{{color:var(--mut);font-weight:normal}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}}
figure{{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}}
img{{display:block;width:100%;aspect-ratio:1;object-fit:contain;background:#fff}}
figcaption{{padding:6px 8px;font-size:12px;word-break:break-all}} pre{{white-space:pre-wrap;font-size:11px;margin:4px 0 0}}
.log{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px}}
</style></head><body><h1>blenderflow — {esc(run_id)}</h1>
<small>{total} images · updated {time.strftime("%H:%M:%S")} · reloads every {int(refresh_s)} s</small>
{"".join(parts) or "<p>No images yet.</p>"}</body></html>"""
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(page)
    os.replace(tmp, out)  # a reload never sees a half-written page
    opened = False
    marker = os.path.join(root, ".gallery_opened")
    if open_browser and total and not os.path.exists(marker):
        open(marker, "w").close()
        try:
            import webbrowser
            opened = webbrowser.open("file:///" + _p(out).lstrip("/"))
        except Exception:
            opened = False
    return {"path": _p(out), "images": total, "opened": opened}


# --------------------------------------------------------------------------
# locomotion: gait tables, footfall charts, frame sequences
# --------------------------------------------------------------------------

# Footfall timing per gait, as fractions of one stride, measured from the touchdown of
# the first foot listed. duty = share of the stride a foot is on the ground. Values are
# typical starting points from locomotion studies of horses, dogs, deer and humans, not
# exact for any one animal: smaller animals use higher stride rates, faster gaits lower
# duty factors. Lead "right" means the right fore lands last (leading leg) in canter/gallop.
GAITS = {
    "walk_quadruped": {"feet": {"LH": 0.0, "LF": 0.25, "RH": 0.5, "RF": 0.75}, "duty": (0.6, 0.75),
                       "stride_hz": (0.7, 1.2), "suspension": False,
                       "notes": "lateral sequence walk: always 2-3 feet down; head nods with each fore step"},
    "trot": {"feet": {"LH": 0.0, "RF": 0.0, "RH": 0.5, "LF": 0.5}, "duty": (0.35, 0.5),
             "stride_hz": (1.2, 1.8), "suspension": "short, between diagonal pairs",
             "notes": "diagonal pairs land together; little head motion; level back"},
    "canter": {"feet": {"LH": 0.0, "RH": 0.3, "LF": 0.3, "RF": 0.55}, "duty": (0.35, 0.45),
               "stride_hz": (1.4, 2.0), "suspension": "after the leading fore (RF) lifts",
               "notes": "three beats; rocking-horse body pitch; head drops as the leading fore lands"},
    "gallop_transverse": {"feet": {"LH": 0.0, "RH": 0.12, "LF": 0.42, "RF": 0.55}, "duty": (0.22, 0.35),
                          "stride_hz": (1.8, 2.8), "suspension": "gathered: after the leading fore lifts, legs under the body",
                          "notes": "horses and deer: four beats; hind pair then fore pair, same side leads in both; "
                                   "spine flexes as the hinds reach under the body, extends while the fores carry; "
                                   "neck and head lower as the fores land and rise into the suspension"},
    "gallop_rotary": {"feet": {"LH": 0.0, "RH": 0.1, "RF": 0.45, "LF": 0.55}, "duty": (0.18, 0.3),
                      "stride_hz": (2.0, 3.5), "suspension": "two: gathered and extended",
                      "notes": "dogs and cats at speed: the fore sequence runs round the body; strong spine flex/extension"},
    "walk_biped": {"feet": {"L": 0.0, "R": 0.5}, "duty": (0.58, 0.65), "stride_hz": (0.8, 1.0),
                   "suspension": False, "notes": "double support at each heel strike; arms swing opposite to legs"},
    "run_biped": {"feet": {"L": 0.0, "R": 0.5}, "duty": (0.25, 0.4), "stride_hz": (1.3, 1.6),
                  "suspension": "flight phase after each toe-off",
                  "notes": "forward lean; knee bends on landing; arms swing opposite to legs"},
}


def gait_spec(gait, fps=24, stride_hz=None, lead="right", start_frame=1):
    """Contact windows per foot for one loop of a gait, in frames.

    stride_hz: default the middle of the gait's typical range. lead "left" mirrors
    the footfall (L and R swap). Returns frames_per_stride and, per foot, the
    touchdown frame, lift-off frame and duty factor to key against.
    """
    g = GAITS[gait]
    hz = stride_hz or sum(g["stride_hz"]) / 2
    n = max(4, round(fps / hz))
    duty = sum(g["duty"]) / 2
    feet = dict(g["feet"])
    if lead == "left":
        feet = {(k.replace("L", "#").replace("R", "L").replace("#", "R")): v for k, v in feet.items()}
    out = {}
    for f, ph in feet.items():
        down = start_frame + round(ph * n) % n
        up = start_frame + (round(ph * n) + round(duty * n)) % n
        out[f] = {"touchdown": down, "liftoff": up, "phase": ph, "duty": round(duty, 3)}
    return {"gait": gait, "fps": fps, "stride_hz": round(fps / n, 3), "frames_per_stride": n,
            "frame_range": [start_frame, start_frame + n - 1], "loop": f"frame {start_frame + n} = frame {start_frame}",
            "feet": out, "duty_range": g["duty"], "suspension": g["suspension"], "notes": g["notes"]}


def _foot_track(arm, bones, frames):
    scene = bpy.context.scene
    track = {k: [] for k in bones}
    for f in frames:
        scene.frame_set(f)
        mw = arm.matrix_world
        for k, b in bones.items():
            pb = arm.pose.bones[b]
            track[k].append(mw @ pb.tail)
    return track


def footfall_chart(run_id, armature, feet, label="footfall", frames=None, gait=None, fps=None, lead="right",
                   contact_height=None):
    """Measure when each foot is on the ground over the cycle and draw it as a chart.

    feet: {"LF": "<bone>", "RF": ..., "LH": ..., "RH": ...} (or "L"/"R" for bipeds); the bone tail
    is the contact point (hoof tip, toe). A foot is down when its contact point is within
    contact_height of its lowest point in the cycle (default 3% of its vertical range, at least 1 cm).
    With gait, compares touchdown phases and duty factors with gait_spec. The chart has one row
    per foot in the order given: dark = measured contact, orange bars above and below = planned window.
    """
    import numpy as np
    scene = bpy.context.scene
    arm = bpy.data.objects[armature]
    frames = list(frames or range(scene.frame_start, scene.frame_end + 1))
    saved = scene.frame_current
    try:
        track = _foot_track(arm, feet, frames)
    finally:
        scene.frame_set(saved)
    n = len(frames)
    contact = {}
    for k, pts in track.items():
        zs = [p.z for p in pts]
        lo, hi = min(zs), max(zs)
        h = contact_height if contact_height is not None else max(0.01, 0.03 * (hi - lo))
        contact[k] = [z <= lo + h for z in zs]
    ref = list(feet)[0]

    def touchdowns(c):
        return [i for i in range(n) if c[i] and not c[i - 1]]

    measured = {}
    t0 = touchdowns(contact[ref])
    for k, c in contact.items():
        td = touchdowns(c)
        duty = sum(c) / n
        phase = None
        if td and t0:
            phase = round(((td[0] - t0[0]) % n) / n, 3)
        measured[k] = {"duty": round(duty, 3), "phase": phase, "touchdown_frames": [frames[i] for i in td]}
    suspension = [frames[i] for i in range(n) if not any(contact[k][i] for k in contact)]
    result = {"frames": [frames[0], frames[-1]], "measured": measured, "suspension_frames": suspension,
              "rows": list(feet)}
    plan = None
    if gait:
        plan = gait_spec(gait, fps=fps or scene.render.fps, lead=lead, start_frame=frames[0])
        g = GAITS[gait]
        cmp_ = {}
        base = plan["feet"][ref]["phase"] if ref in plan["feet"] else 0.0
        for k, m in measured.items():
            if k not in plan["feet"]:
                continue
            want = (plan["feet"][k]["phase"] - base) % 1.0
            err = None if m["phase"] is None else round(min(abs(m["phase"] - want), 1 - abs(m["phase"] - want)), 3)
            cmp_[k] = {"phase_planned": round(want, 3), "phase_measured": m["phase"], "phase_error": err,
                       "duty_measured": m["duty"], "duty_range": g["duty"],
                       "duty_ok": g["duty"][0] - 0.05 <= m["duty"] <= g["duty"][1] + 0.05}
        result["vs_gait"] = cmp_
        result["gait"] = gait
        result["suspension_expected"] = bool(g["suspension"])
        issues = []
        for k, c in cmp_.items():
            if c["phase_error"] is None:
                issues.append(f"{k}: never lifts or never lands")
            elif c["phase_error"] > 0.1:
                issues.append(f"{k}: lands {c['phase_error']:.2f} of a stride off the {gait} footfall")
            if not c["duty_ok"]:
                issues.append(f"{k}: on the ground {c['duty_measured']:.0%} of the stride (expected "
                              f"{g['duty'][0]:.0%} to {g['duty'][1]:.0%})")
        if g["suspension"] and not suspension:
            issues.append("no suspension phase (no frame with all feet off the ground)")
        result["issues"] = issues
    # chart
    cw = max(6, min(24, 720 // n))
    rh, gap = 22, 6
    H = len(feet) * (rh + gap) + gap
    W = n * cw + 2 * gap
    img = np.ones((H, W, 4), dtype=np.float32)
    for r, k in enumerate(feet):
        y1 = H - gap - r * (rh + gap)
        y0 = y1 - rh
        img[y0:y1, gap:W - gap, :3] = 0.93
        for i in range(n):
            if contact[k][i]:
                img[y0 + 3:y1 - 3, gap + i * cw:gap + (i + 1) * cw - 1, :3] = 0.15
        if plan and k in plan["feet"]:
            nn = plan["frames_per_stride"]
            td = plan["feet"][k]["touchdown"] - frames[0]
            ln = round(plan["feet"][k]["duty"] * nn)
            for j in range(ln):
                i = (td + j) % nn
                for rep in range(0, n, nn):
                    ii = i + rep
                    if ii < n:
                        img[y1 - 2:y1, gap + ii * cw:gap + (ii + 1) * cw, :3] = (0.95, 0.55, 0.1)
                        img[y0:y0 + 2, gap + ii * cw:gap + (ii + 1) * cw, :3] = (0.95, 0.55, 0.1)
    for i in range(0, n, max(1, n // 12)):
        img[:, gap + i * cw, :3] = np.minimum(img[:, gap + i * cw, :3], 0.75)
    path = os.path.join(run_dir(run_id, "review"), f"{label}.png")
    pimg = bpy.data.images.new("bf_chart_tmp", W, H, alpha=True)
    try:
        pimg.pixels.foreach_set(img.ravel())
        pimg.filepath_raw = path
        pimg.file_format = 'PNG'
        pimg.save()
    finally:
        bpy.data.images.remove(pimg)
    result["chart"] = _p(path)
    result["chart_layout"] = (f"rows top to bottom: {', '.join(feet)}; columns: frames {frames[0]}-{frames[-1]} left to "
                              "right (grey tick every ~1/12); dark = foot down, orange bars = planned contact window")
    return result


def frame_sheet(run_id, label, names, frames=None, every=1, view="LEFT", res=256, cols=8, max_frames=32):
    """Every frame (or every Nth) of a cycle in one sheet, from one fixed camera (Workbench).

    Reads like a flip book, left to right and top to bottom, so the critic can judge the motion
    and not just a pose. The camera frames the union of the subject over all the frames.
    """
    scene = bpy.context.scene
    frames = list(frames or range(scene.frame_start, scene.frame_end + 1, every))[:max_frames]
    saved = scene.frame_current
    lo = hi = None
    try:
        for f in frames:
            scene.frame_set(f)
            _, _, mn, mx = _world_bbox(_objects(names))
            lo = mn.copy() if lo is None else Vector((min(lo.x, mn.x), min(lo.y, mn.y), min(lo.z, mn.z)))
            hi = mx.copy() if hi is None else Vector((max(hi.x, mx.x), max(hi.y, mx.y), max(hi.z, mx.z)))
    finally:
        scene.frame_set(saved)
    center, radius = (lo + hi) / 2, max((hi - lo).length / 2, 1e-3)
    d = run_dir(run_id, "review")
    paths, cam = [], None
    for f in frames:
        path = os.path.join(d, f"{label}_f{f:04d}.png")
        rv = render_view(path, names, view, engine="BLENDER_WORKBENCH", res=res, samples=4, frame=f,
                         center=tuple(center), radius=radius)
        paths.append(rv["path"])
        cam = cam or rv.get("camera")
    sheet = contact_sheet(paths, os.path.join(d, f"{label}.png"), cols=cols)
    return {"path": sheet["path"], "frames": frames,
            "layout": f"frames {frames[0]} to {frames[-1]}, {cols} per row, left to right then top to bottom",
            "caption": caption([{"label": "every panel", "camera": cam}])}


# --------------------------------------------------------------------------
# connectivity: floating and disconnected parts
# --------------------------------------------------------------------------

def _islands(objs):
    """Connected pieces of the evaluated meshes, in world space, labelled by their main vertex group."""
    out = []
    dg = bpy.context.evaluated_depsgraph_get()
    for ob in objs:
        if ob.type != 'MESH':
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            bm = bmesh.new()
            bm.from_mesh(me)
        finally:
            ev.to_mesh_clear()
        bm.transform(ev.matrix_world)
        bm.faces.ensure_lookup_table()
        dl = bm.verts.layers.deform.active
        names = {g.index: g.name for g in ob.vertex_groups}
        seen = set()
        for f0 in bm.faces:
            if f0.index in seen:
                continue
            stack, faces = [f0], []
            seen.add(f0.index)
            while stack:
                f = stack.pop()
                faces.append(f)
                for e in f.edges:
                    for g in e.link_faces:
                        if g.index not in seen:
                            seen.add(g.index)
                            stack.append(g)
            vmap, co, polys = {}, [], []
            votes = {}
            for f in faces:
                poly = []
                for v in f.verts:
                    if v.index not in vmap:
                        vmap[v.index] = len(co)
                        co.append(v.co.copy())
                        if dl is not None:
                            for gi, w in v[dl].items():
                                if w >= 0.5 and gi in names:
                                    votes[names[gi]] = votes.get(names[gi], 0) + 1
                    poly.append(vmap[v.index])
                polys.append(poly)
            mn = Vector((min(c.x for c in co), min(c.y for c in co), min(c.z for c in co)))
            mx = Vector((max(c.x for c in co), max(c.y for c in co), max(c.z for c in co)))
            label = max(votes, key=votes.get) if votes else ob.name
            out.append({"object": ob.name, "part": label, "co": co, "polys": polys, "min": mn, "max": mx})
        bm.free()
    return out


def connectivity_report(names=None, gap_tol=0.002, ground_z=0.0, allow_floating=()):
    """Find pieces that float: not touching, not intersecting and not inside the main body.

    Pieces count as connected when they share or intersect geometry, come within gap_tol metres,
    or one sits inside the other (eyes in sockets). The main body is the group that holds the
    lowest piece. Every other group is reported with its gap to the main body and its part names.
    allow_floating: part or object names that may float on purpose (a halo, a hovering prop).
    """
    from mathutils.bvhtree import BVHTree
    from mathutils.kdtree import KDTree
    objs = _objects(names)
    isl = _islands(objs)
    if not isl:
        return {"pieces": 0}
    if len(isl) > 300:
        return {"pieces": len(isl), "skipped": "more than 300 pieces (scattered or instanced geometry): judge visually"}
    for i in isl:
        i["bvh"] = BVHTree.FromPolygons(i["co"], i["polys"], epsilon=0.0)
        kd = KDTree(len(i["co"]))
        for k, c in enumerate(i["co"]):
            kd.insert(c, k)
        kd.balance()
        i["kd"] = kd
    parent = list(range(len(isl)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def inside(p, b):
        hit = b["bvh"].find_nearest(p)
        return hit[0] is not None and (hit[0] - p).dot(hit[1]) > 0

    def near(a, b):
        # surface distance (a vertex can sit on the middle of a big face), sampled both ways
        best = float("inf")
        for x, y in ((a, b), (b, a)):
            step = max(1, len(x["co"]) // 400)
            for c in x["co"][::step]:
                hit = y["bvh"].find_nearest(c)
                if hit[0] is not None:
                    best = min(best, hit[3])
        return best

    for x in range(len(isl)):
        for y in range(x + 1, len(isl)):
            a, b = isl[x], isl[y]
            if any(a["min"][k] > b["max"][k] + gap_tol or b["min"][k] > a["max"][k] + gap_tol for k in range(3)):
                continue
            ok = bool(a["bvh"].overlap(b["bvh"]))
            if not ok:
                ca = (a["min"] + a["max"]) / 2
                cb = (b["min"] + b["max"]) / 2
                ok = inside(ca, b) or inside(cb, a) or near(a, b) <= gap_tol
            if ok:
                parent[find(x)] = find(y)
    groups = {}
    for k in range(len(isl)):
        groups.setdefault(find(k), []).append(k)
    low = min(range(len(isl)), key=lambda k: isl[k]["min"].z)
    main = find(low)
    floating = []
    for g, ks in groups.items():
        if g == main:
            continue
        parts = sorted({isl[k]["part"] for k in ks})
        objs_ = sorted({isl[k]["object"] for k in ks})
        gap = min(near(isl[k], isl[m]) for k in ks for m in groups[main])
        mn = Vector((min(isl[k]["min"].x for k in ks), min(isl[k]["min"].y for k in ks), min(isl[k]["min"].z for k in ks)))
        mx = Vector((max(isl[k]["max"].x for k in ks), max(isl[k]["max"].y for k in ks), max(isl[k]["max"].z for k in ks)))
        allowed = any(p in allow_floating for p in parts) or any(o in allow_floating for o in objs_)
        floating.append({"parts": parts, "objects": objs_, "pieces": len(ks), "gap_m": round(gap, 4),
                         "center_m": [round(v, 4) for v in (mn + mx) / 2], "allowed": allowed})
    floating.sort(key=lambda f: -f["gap_m"])
    base = isl[low]["min"].z
    return {"pieces": len(isl), "groups": len(groups), "floating": floating,
            "unexpected_floating": sum(1 for f in floating if not f["allowed"]),
            "lowest_z_m": round(base, 4), "grounded": abs(base - ground_z) <= max(gap_tol, 0.001),
            "main_parts": sorted({isl[k]["part"] for k in groups[main]})}


# --------------------------------------------------------------------------
# contact sheets, render cache, compact results
# --------------------------------------------------------------------------

def _read_rgba(path):
    import numpy as np
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    px = px.reshape(h, w, 4)
    a = px[:, :, 3:4]
    px[:, :, :3] = px[:, :, :3] * a + (1.0 - a)  # flatten onto white
    px[:, :, 3] = 1.0
    return px


def contact_sheet(paths, out, cols=2, gap=8):
    """Stitch images into one grid image (left to right, top to bottom), on white."""
    import numpy as np
    imgs = [_read_rgba(p) for p in paths]
    ch = max(i.shape[0] for i in imgs)
    cw = max(i.shape[1] for i in imgs)
    cols = max(1, min(cols, len(imgs)))
    rows = (len(imgs) + cols - 1) // cols
    H, W = rows * ch + (rows - 1) * gap, cols * cw + (cols - 1) * gap
    sheet = np.ones((H, W, 4), dtype=np.float32)
    for i, im in enumerate(imgs):
        r, c = divmod(i, cols)
        top = H - (r * (ch + gap)) - ch  # pixel rows are stored bottom-up
        y0 = top + (ch - im.shape[0])
        x0 = c * (cw + gap)
        sheet[y0:y0 + im.shape[0], x0:x0 + im.shape[1]] = im
    img = bpy.data.images.new("bf_sheet_tmp", W, H, alpha=True)
    try:
        img.pixels.foreach_set(sheet.ravel())
        img.filepath_raw = out
        img.file_format = 'PNG'
        img.save()
    finally:
        bpy.data.images.remove(img)
    return {"path": _p(out), "images": len(imgs), "size": [W, H]}


def _state_hash():
    """Everything a render depends on: the fingerprint plus lights, world, cameras, colour
    management, modifier settings and hair curves (the fingerprint alone misses those)."""
    rows = [fingerprint()["fingerprint"]]
    scene = bpy.context.scene

    def props(idb):
        vals = []
        for p in idb.bl_rna.properties:
            if p.identifier in ("rna_type", "name") or p.type in ("POINTER", "COLLECTION"):
                continue
            try:
                v = getattr(idb, p.identifier)
            except Exception:
                continue
            try:
                v = [round(x, 5) for x in v]
            except TypeError:
                v = round(v, 5) if isinstance(v, float) else v
            vals.append((p.identifier, v))
        return vals

    for ob in sorted(scene.objects, key=lambda o: o.name):
        if ob.get(TEMP_TAG):
            continue
        for m in getattr(ob, "modifiers", []):
            try:  # geometry-nodes inputs live in ID properties; other modifiers have none
                idp = sorted((k, str(m[k])) for k in m.keys())
            except TypeError:
                idp = []
            rows.append([ob.name, m.name, props(m), idp])
        if ob.type == 'LIGHT':
            rows.append([ob.name, props(ob.data)])
        if ob.type == 'CAMERA':
            rows.append([ob.name, props(ob.data), props(ob.data.dof)])
        if ob.type == 'CURVES':
            pos = ob.data.attributes.get("position")
            if pos is not None:
                rows.append([ob.name, len(pos.data), round(sum(v.vector.length for v in pos.data), 4)])
    w = scene.world
    if w is not None:
        rows.append(["world", props(w)])
        if w.node_tree:
            for n in w.node_tree.nodes:
                rows.append([n.name, [str(getattr(i, "default_value", "")) for i in n.inputs]])
    vs = scene.view_settings
    rows.append([vs.view_transform, vs.look, round(vs.exposure, 4), round(vs.gamma, 4)])
    rows.append([o.name for o in scene.objects if o.hide_render])
    return hashlib.sha1(json.dumps(rows, default=str).encode()).hexdigest()


def _cache_get(path, key):
    import shutil
    src = os.path.join(os.path.dirname(path), "_cache", key + ".png")
    if os.path.exists(src):
        shutil.copyfile(src, path)
        return True
    return False


def _cache_put(path, key, meta=None):
    import shutil
    d = os.path.join(os.path.dirname(path), "_cache")
    os.makedirs(d, exist_ok=True)
    if os.path.exists(path):
        shutil.copyfile(path, os.path.join(d, key + ".png"))
        with open(os.path.join(d, key + ".json"), "w", encoding="utf-8") as fh:
            json.dump(meta or {}, fh)


def _cache_meta(path, key):
    p = os.path.join(os.path.dirname(path), "_cache", key + ".json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return json.load(fh) or None
    return None


def slim(run_id, label, data):
    """Save the full result as JSON in the review dir and return only what needs attention.

    Drops zero numbers, empty lists and dicts and None, rounds floats to 4 places, and keeps
    booleans (False can matter, e.g. "closed"). Assign `result = bf.slim(RUN_ID, "label", bf.mesh_report(...))`.
    """
    path = os.path.join(run_dir(run_id, "review"), f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, default=str)

    def prune(v):
        if isinstance(v, dict):
            out = {k: prune(x) for k, x in v.items()}
            return {k: x for k, x in out.items() if x not in (None, 0, 0.0, [], {}, "")}
        if isinstance(v, list):
            items = [prune(x) for x in v]
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in items) and len(items) > 12:
                return {"n": len(items), "min": round(min(items), 4), "max": round(max(items), 4)}
            return [x for x in items if x not in (None, [], {})]
        if isinstance(v, float):
            return round(v, 4)
        return v

    return {"full_json": _p(path), "result": prune(data)}


# --------------------------------------------------------------------------
# viewport captures (wireframe, face orientation, UV editor)
# Two-call protocol: viewport_setup() in one execute call, viewport_capture()
# in the NEXT call. Blender only redraws between calls.
# --------------------------------------------------------------------------

def _view3d():
    best = None
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D' and (best is None or area.width * area.height > best[1].width * best[1].height):
                best = (win, area)
    if best is None:
        raise RuntimeError("no 3D viewport open")
    return best


def viewport_setup(names=None, view="FRONT", shading="SOLID", face_orientation=False,
                   wireframe_overlay=False, xray=False):
    win, area = _view3d()
    space = area.spaces.active
    r3d = space.region_3d
    if "viewport" not in _STATE:
        _STATE["viewport"] = {
            "shading": space.shading.type, "fo": space.overlay.show_face_orientation,
            "wire": space.overlay.show_wireframes, "xray": space.shading.show_xray,
            "persp": r3d.view_perspective, "rot": tuple(r3d.view_rotation),
            "loc": tuple(r3d.view_location), "dist": r3d.view_distance,
            "ui": space.show_region_ui,
        }
    center, radius, _, _ = _world_bbox(_objects(names))
    r3d.view_rotation = VIEWS[view.upper()].to_quaternion()
    r3d.view_perspective = 'PERSP' if view.upper().startswith("PERSP") else 'ORTHO'
    r3d.view_location = center
    r3d.view_distance = radius * 2.6
    space.shading.type = shading
    space.shading.show_xray = xray
    space.overlay.show_face_orientation = face_orientation
    space.overlay.show_wireframes = wireframe_overlay
    space.show_region_ui = False
    area.tag_redraw()
    return {"ready": True, "next": "call viewport_capture(path) in a separate execute_blender_code call"}


def viewport_capture(path):
    win, area = _view3d()
    with bpy.context.temp_override(window=win, area=area):
        bpy.ops.screen.screenshot_area(filepath=path)
    size = os.path.getsize(path)
    return {"path": _p(path), "bytes": size, "suspect_blank": size < 2000}


def viewport_restore():
    st = _STATE.pop("viewport", None)
    if not st:
        return {"restored": False}
    win, area = _view3d()
    space = area.spaces.active
    r3d = space.region_3d
    space.shading.type = st["shading"]
    space.overlay.show_face_orientation = st["fo"]
    space.overlay.show_wireframes = st["wire"]
    space.shading.show_xray = st["xray"]
    r3d.view_perspective = st["persp"]
    r3d.view_rotation = st["rot"]
    r3d.view_location = st["loc"]
    r3d.view_distance = st["dist"]
    space.show_region_ui = st["ui"]
    area.tag_redraw()
    return {"restored": True}


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------

def mesh_report(names=None, evaluated=False):
    """Topology and transform checks per mesh object."""
    dg = bpy.context.evaluated_depsgraph_get()
    unit = bpy.context.scene.unit_settings.scale_length
    out = []
    for ob in _objects(names):
        if ob.type != 'MESH':
            continue
        bm = bmesh.new()
        if evaluated:
            bm.from_object(ob, dg)
        else:
            bm.from_mesh(ob.data)
        bm.verts.ensure_lookup_table()
        boundary = sum(1 for e in bm.edges if e.is_boundary)
        nonmanifold = sum(1 for e in bm.edges if len(e.link_faces) > 2)
        wire = sum(1 for e in bm.edges if e.is_wire)
        loose = sum(1 for v in bm.verts if not v.link_edges)
        flipped_edges = 0
        for e in bm.edges:
            if len(e.link_faces) == 2:
                f1, f2 = e.link_faces
                l1 = next(l for l in f1.loops if l.edge == e)
                l2 = next(l for l in f2.loops if l.edge == e)
                if l1.vert == l2.vert:
                    flipped_edges += 1
        ngons = sum(1 for f in bm.faces if len(f.verts) > 4)
        tris = sum(1 for f in bm.faces if len(f.verts) == 3)
        quads = sum(1 for f in bm.faces if len(f.verts) == 4)
        degenerate = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
        poles = sum(1 for v in bm.verts if not v.is_boundary and len(v.link_edges) in (3, 5, 6, 7, 8) and v.link_faces)
        high_poles = sum(1 for v in bm.verts if len(v.link_edges) >= 6)
        doubles = bmesh.ops.find_doubles(bm, verts=bm.verts, dist=1e-5)["targetmap"]
        closed = boundary == 0 and nonmanifold == 0 and wire == 0
        volume = bm.calc_volume(signed=True) if closed and bm.faces else None
        tri_count = sum(len(f.verts) - 2 for f in bm.faces)
        bm.free()

        loc, rot, scl = ob.matrix_basis.decompose()
        eul = ob.rotation_euler if ob.rotation_mode not in ('QUATERNION', 'AXIS_ANGLE') else rot.to_euler()
        center, _, mn, mx = _world_bbox([ob])
        origin = ob.matrix_world.translation
        dims = [round(d * unit, 4) for d in ob.dimensions]
        out.append({
            "object": ob.name,
            "verts": len(ob.data.vertices), "faces": len(ob.data.polygons), "tris": tri_count,
            "evaluated": evaluated,
            "modifiers": [f"{m.type}:{m.name}" for m in ob.modifiers],
            "boundary_edges": boundary, "nonmanifold_edges": nonmanifold, "wire_edges": wire,
            "loose_verts": loose, "inconsistent_normal_edges": flipped_edges,
            "inside_out": (volume is not None and volume < 0),
            "closed": closed, "signed_volume": round(volume, 6) if volume is not None else None,
            "ngons": ngons, "tris_faces": tris, "quads": quads, "degenerate_faces": degenerate,
            "poles": poles, "poles_6plus": high_poles, "duplicate_verts": len(doubles),
            "scale": [round(s, 4) for s in ob.scale], "unapplied_scale": any(abs(s - 1) > 1e-4 for s in ob.scale),
            "negative_scale": any(s < 0 for s in ob.scale),
            "rotation_deg": [round(math.degrees(a), 2) for a in eul],
            "unapplied_rotation": any(abs(a) > 1e-4 for a in eul),
            "dimensions_m": dims,
            "bbox_min": [round(v, 4) for v in mn], "bbox_max": [round(v, 4) for v in mx],
            "origin": [round(v, 4) for v in origin],
            "origin_offset_from_bottom_center": [round(origin.x - center.x, 4), round(origin.y - center.y, 4),
                                                 round(origin.z - mn.z, 4)],
            "parent": ob.parent.name if ob.parent else None,
        })
    return out


def _joint_bands(ob, arm, me, mw):
    """Per joint (deform bone with a deform parent): verts in the slab around the
    bone head that are weighted to the bone or its parent."""
    vg = {g.name: g.index for g in ob.vertex_groups}
    bands = []
    for pb in arm.pose.bones:
        b = pb.bone
        if not (b.use_deform and b.parent and b.parent.use_deform):
            continue
        # Twist helpers share a limb with their driver bone; they are not bend joints.
        if "twist" in b.name.lower():
            continue
        if b.name not in vg and b.parent.name not in vg:
            continue
        head = arm.matrix_world @ b.head_local
        # Edge rings at a joint run across the longer of the two limb segments:
        # the shin at the ankle, the forearm at the wrist, the thigh at the hip.
        seg = b if b.length >= b.parent.length else b.parent
        axis = ((arm.matrix_world @ seg.tail_local) - (arm.matrix_world @ seg.head_local)).normalized()
        reach = max(min(b.length, b.parent.length) * 0.35, 1e-4)
        # The limb on both sides of the joint: bone, parent, their twist helpers,
        # and the bone's children. Sibling limbs stay out.
        fam = {b, b.parent, *b.children}
        fam |= {c for c in b.parent.children if "twist" in c.name.lower()}
        gidx = {vg[x.name] for x in fam if x.name in vg}
        ids, ax = [], []
        for v in me.vertices:
            t = (mw @ v.co - head).dot(axis)
            if abs(t) <= reach and any(g.group in gidx and g.weight > 0.05 for g in v.groups):
                ids.append(v.index)
                ax.append(t)
        bands.append({"joint": b.name, "parent": b.parent.name, "reach": reach, "ids": ids, "axial": ax})
    return bands


def _manual_bands(joints, me, mw):
    """Bend zones from given joint positions, for meshes that have no rig yet.

    joints: [{"name": "knee.L", "head": [x,y,z], "axis": [x,y,z], "reach": 0.07, "radius": 0.15}]
    head is the pivot in world space, axis the direction of the limb segment the
    rings run across, reach the half-width of the zone along the axis, radius
    how far from the axis verts may lie (keeps the other leg out).
    """
    from mathutils import Vector as V
    bands = []
    for j in joints:
        head, axis = V(j["head"]), V(j["axis"]).normalized()
        reach, radius = j.get("reach", 0.07), j.get("radius", 0.15)
        ids, ax = [], []
        for v in me.vertices:
            d = mw @ v.co - head
            t = d.dot(axis)
            if abs(t) <= reach and (d - axis * t).length <= radius:
                ids.append(v.index)
                ax.append(t)
        bands.append({"joint": j["name"], "parent": None, "reach": reach, "ids": ids, "axial": ax})
    return bands


def topology_report(names=None, armature=None, joints=None, skinny_ratio=12.0, nonplanar_deg=12.0):
    """Deformation-quality topology checks per mesh.

    Always: quad/tri/ngon mix, valence histogram, skinny faces, non-planar and
    concave quads, edge-length/area spread, and self-intersection.
    With an armature (argument, or found via the Armature modifier), or with
    explicit `joints` (see _manual_bands) for an unrigged mesh: per joint, the
    poles inside the bend zone and how many edge rings cross it. A joint needs
    at least 2 rings to bend without collapsing; 3 is better.

    skinny_faces and nonplanar_quads matter most on deforming or subdivided
    meshes; long thin faces on rigid props (spindles, rails) are normal.
    self_intersections on a joined prop may be deliberate overlapping shells.
    """
    from mathutils.bvhtree import BVHTree
    out = []
    for ob in _objects(names):
        if ob.type != 'MESH':
            continue
        me = ob.data
        mw = ob.matrix_world
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.transform(mw)
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        nf = len(bm.faces) or 1
        quads = sum(1 for f in bm.faces if len(f.verts) == 4)
        tris = sum(1 for f in bm.faces if len(f.verts) == 3)
        ngons = nf - quads - tris if bm.faces else 0
        valence = {}
        for v in bm.verts:
            if v.is_boundary or not v.link_faces:
                continue
            k = len(v.link_edges)
            valence[k] = valence.get(k, 0) + 1
        skinny, nonplanar, concave = [], [], []
        for f in bm.faces:
            edges = [e.calc_length() for e in f.edges]
            area = f.calc_area()
            if area > 1e-12:
                # longest edge against the mean height it implies; 1 is a square
                if max(edges) ** 2 / area > skinny_ratio:
                    skinny.append(f.index)
            if len(f.verts) == 4:
                a, b, c, d = (v.co for v in f.verts)
                n1 = (b - a).cross(c - a)
                n2 = (c - a).cross(d - a)
                if n1.length > 1e-12 and n2.length > 1e-12:
                    ang = math.degrees(n1.angle(n2))
                    if ang > nonplanar_deg:
                        nonplanar.append((f.index, round(ang, 1)))
                    if n1.dot(n2) < 0:
                        concave.append(f.index)
        lengths = sorted(e.calc_length() for e in bm.edges)
        areas = sorted(f.calc_area() for f in bm.faces)

        def spread(xs):
            if not xs:
                return None
            p5, p95 = xs[int(len(xs) * 0.05)], xs[int(len(xs) * 0.95) - 1 if len(xs) > 1 else 0]
            mean = sum(xs) / len(xs)
            sd = (sum((x - mean) ** 2 for x in xs) / len(xs)) ** 0.5
            return {"p5": round(p5, 5), "p95": round(p95, 5), "p95_over_p5": round(p95 / max(p5, 1e-12), 2),
                    "cv": round(sd / max(mean, 1e-12), 3)}

        # Self-intersection: overlapping face pairs that share no vertex.
        tree = BVHTree.FromBMesh(bm)
        verts_of = [set(v.index for v in f.verts) for f in bm.faces]
        selfx = [(a, b) for a, b in tree.overlap(tree) if a < b and not (verts_of[a] & verts_of[b])]
        poles_all = {v.index for v in bm.verts if not v.is_boundary and v.link_faces and len(v.link_edges) != 4}
        bm.free()

        row = {
            "object": ob.name, "faces": nf, "quad_pct": round(100 * quads / nf, 1), "tris": tris, "ngons": ngons,
            "valence_histogram": dict(sorted(valence.items())), "poles": len(poles_all),
            "skinny_faces": len(skinny), "skinny_examples": skinny[:10],
            "nonplanar_quads": len(nonplanar), "nonplanar_worst": sorted(nonplanar, key=lambda t: -t[1])[:5],
            "concave_quads": len(concave),
            "edge_length_spread": spread(lengths), "face_area_spread": spread(areas),
            "self_intersections": len(selfx), "self_intersection_examples": selfx[:10],
        }
        arm_ob = bpy.data.objects.get(armature) if armature else next(
            (m.object for m in ob.modifiers if m.type == 'ARMATURE' and m.object), None)
        if joints or arm_ob:
            bands = _manual_bands(joints, me, mw) if joints else _joint_bands(ob, arm_ob, me, mw)
            joint_rows = []
            for band in bands:
                # The core of the bend zone is the middle 60% of the slab. Poles at
                # the slab's edge (e.g. where a foot branches off below the ankle
                # rings) are reported but do not fail the joint.
                pole_ids = [i for i, t in zip(band["ids"], band["axial"])
                            if i in poles_all and abs(t) <= band["reach"] * 0.6]
                edge_poles = [i for i, t in zip(band["ids"], band["axial"])
                              if i in poles_all and abs(t) > band["reach"] * 0.6]
                # cluster the band's axial positions into rings (edge loops across the limb)
                tol = band["reach"] * 0.08
                rings = 0
                last = None
                for t in sorted(band["axial"]):
                    if last is None or t - last > tol:
                        rings += 1
                    last = t
                joint_rows.append({"joint": band["joint"], "parent": band["parent"], "band_verts": len(band["ids"]),
                                   "rings": rings, "poles_in_bend_zone": len(pole_ids), "pole_verts": pole_ids[:10],
                                   "poles_at_zone_edge": len(edge_poles),
                                   "ok": rings >= 2 and not pole_ids})
            row["joint_source"] = "joints argument" if joints else f"armature {arm_ob.name}"
            row["joints"] = joint_rows
            row["joints_failing"] = [j["joint"] for j in joint_rows if not j["ok"]]
        else:
            row["joints"] = "n.a. (no rig; pass armature= or joints= to check bend zones)"
        out.append(row)
    return out


# --------------------------------------------------------------------------
# UVs
# --------------------------------------------------------------------------

def _uv_islands(bm, uv):
    parent = list(range(len(bm.faces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        f1, f2 = e.link_faces
        l1 = next(l for l in f1.loops if l.edge == e)
        l2 = next(l for l in f2.loops if l.edge == e)
        a1, b1 = l1[uv].uv, l1.link_loop_next[uv].uv
        a2, b2 = l2[uv].uv, l2.link_loop_next[uv].uv
        if ((a1 - b2).length < 1e-5 and (b1 - a2).length < 1e-5) or ((a1 - a2).length < 1e-5 and (b1 - b2).length < 1e-5):
            ra, rb = find(f1.index), find(f2.index)
            if ra != rb:
                parent[ra] = rb
    return [find(i) for i in range(len(bm.faces))]


def _raster(tris_by_island, res):
    """Rasterise UV triangles. Returns owner grid (-1 empty, -2 overlap) and overlap count."""
    owner = [-1] * (res * res)
    hits = [0] * (res * res)
    overlap_cells = 0
    for isl, tris in tris_by_island.items():
        for (a, b, c) in tris:
            minx = max(int(min(a.x, b.x, c.x) * res), 0)
            maxx = min(int(max(a.x, b.x, c.x) * res), res - 1)
            miny = max(int(min(a.y, b.y, c.y) * res), 0)
            maxy = min(int(max(a.y, b.y, c.y) * res), res - 1)
            den = (b.y - c.y) * (a.x - c.x) + (c.x - b.x) * (a.y - c.y)
            if abs(den) < 1e-14:
                continue
            # The jitter keeps sample points off shared edges, so neighbouring
            # triangles never both claim a cell and fake an overlap.
            for y in range(miny, maxy + 1):
                py = (y + 0.5 + 1.37e-4) / res
                for x in range(minx, maxx + 1):
                    px = (x + 0.5 + 2.71e-4) / res
                    w1 = ((b.y - c.y) * (px - c.x) + (c.x - b.x) * (py - c.y)) / den
                    w2 = ((c.y - a.y) * (px - c.x) + (a.x - c.x) * (py - c.y)) / den
                    if w1 >= 0 and w2 >= 0 and w1 + w2 <= 1:
                        i = y * res + x
                        hits[i] += 1
                        if hits[i] == 2:
                            overlap_cells += 1
                        owner[i] = isl if hits[i] == 1 else -2
    return owner, overlap_cells


def _min_gap(owner, res):
    """Multi-source BFS over empty cells. Returns (gap in cells, dist grid)."""
    dist = [-1] * (res * res)
    src = [-1] * (res * res)
    q = deque()
    for i, o in enumerate(owner):
        if o >= 0 or o == -2:
            dist[i] = 0
            src[i] = o
            q.append(i)
    best = None
    while q:
        i = q.popleft()
        x, y = i % res, i // res
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < res and 0 <= ny < res:
                j = ny * res + nx
                if dist[j] == -1:
                    dist[j] = dist[i] + 1
                    src[j] = src[i]
                    q.append(j)
                elif src[j] != src[i] and src[i] >= 0 and src[j] >= 0:
                    gap = dist[i] + dist[j] - 1
                    if best is None or gap < best:
                        best = gap
    return best, dist


def uv_report(names=None, res=256):
    """UV layers, stretch, overlap, island margin and out-of-bounds checks."""
    out = []
    for ob in _objects(names):
        if ob.type != 'MESH':
            continue
        me = ob.data
        row = {"object": ob.name, "uv_layers": [u.name for u in me.uv_layers]}
        if not me.uv_layers:
            row["error"] = "no UV map"
            out.append(row)
            continue
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        uv = bm.loops.layers.uv.active
        total3d = sum(f.calc_area() for f in bm.faces) or 1.0
        uv_areas = []
        oob = 0
        for f in bm.faces:
            pts = [l[uv].uv.copy() for l in f.loops]
            a = 0.0
            for i in range(len(pts)):
                p, q = pts[i], pts[(i + 1) % len(pts)]
                a += p.x * q.y - q.x * p.y
            uv_areas.append(abs(a) / 2)
            if any(p.x < -1e-4 or p.x > 1.0001 or p.y < -1e-4 or p.y > 1.0001 for p in pts):
                oob += 1
        totaluv = sum(uv_areas) or 1e-12
        stretched = []
        zero_uv = 0
        stretched_area = 0.0
        for f, ua in zip(bm.faces, uv_areas):
            a3 = f.calc_area()
            if a3 < 1e-12:
                continue
            if ua < 1e-12:
                zero_uv += 1
                stretched_area += a3
                continue
            ratio = (ua / totaluv) / (a3 / total3d)
            if ratio < 0.5 or ratio > 2.0:
                stretched_area += a3
                stretched.append((ratio, f.index))
        # sort on the raw ratio: a rounded ratio can hit 0 and break log()
        stretched.sort(key=lambda t: abs(math.log(max(t[0], 1e-12))), reverse=True)
        stretched = [(round(r, 3), i) for r, i in stretched]
        isl = _uv_islands(bm, uv)
        tris_by_island = {}
        for f in bm.faces:
            pts = [l[uv].uv.copy() for l in f.loops]
            for i in range(1, len(pts) - 1):
                tris_by_island.setdefault(isl[f.index], []).append((pts[0], pts[i], pts[i + 1]))
        bm.free()
        owner, overlap = _raster(tris_by_island, res)
        gap, _ = _min_gap(owner, res)
        covered = sum(1 for o in owner if o != -1)
        row.update({
            "faces": len(me.polygons), "islands": len(set(isl)),
            "uv_coverage_pct": round(100 * covered / (res * res), 2),
            "overlap_pct_of_uv_area": round(100 * overlap / max(covered, 1), 2),
            "stretched_faces": len(stretched), "stretched_area_pct": round(100 * stretched_area / total3d, 2),
            "worst_stretch_ratios": stretched[:5], "zero_area_uv_faces": zero_uv,
            "out_of_bounds_faces": oob,
            "min_island_gap_uv": round(gap / res, 5) if gap is not None else None,
            "gap_resolution_uv": round(1 / res, 5),
        })
        out.append(row)
    return out


# --------------------------------------------------------------------------
# materials and textures
# --------------------------------------------------------------------------

_NONCOLOR_SOCKETS = {"Roughness", "Metallic", "Normal", "Alpha", "Specular IOR Level", "Transmission Weight",
                     "Coat Weight", "Coat Roughness", "Sheen Weight", "Subsurface Weight", "Anisotropic",
                     "Height", "Strength", "Displacement", "Fac"}
_COLOR_SOCKETS = {"Base Color", "Emission Color", "Color", "Subsurface Color", "Sheen Tint", "Coat Tint",
                  "Specular Tint"}


def _downstream_sockets(node, depth=0):
    """Follow links through reroutes/normal-map/bump/separate nodes to the sockets that consume the data."""
    out = []
    if depth > 6:
        return out
    for o in node.outputs:
        for link in o.links:
            to = link.to_node
            if to.type in ('REROUTE',):
                out += _downstream_sockets(to, depth + 1)
            elif to.type in ('NORMAL_MAP', 'BUMP', 'DISPLACEMENT'):
                out.append(f"{to.type}:{link.to_socket.name}")
            else:
                out.append(link.to_socket.name)
    return out


def material_report(names=None):
    """Slot assignment, image paths, colour spaces and node wiring per object."""
    out = []
    for ob in _objects(names):
        row = {"object": ob.name, "slots": [], "issues": []}
        used = {}
        if ob.type == 'MESH':
            for p in ob.data.polygons:
                used[p.material_index] = used.get(p.material_index, 0) + 1
        nslots = len(ob.material_slots)
        if nslots == 0:
            row["issues"].append("no material slots")
        for idx, cnt in used.items():
            if idx >= max(nslots, 1) and nslots:
                row["issues"].append(f"{cnt} faces use material index {idx} but only {nslots} slots")
        for i, s in enumerate(ob.material_slots):
            mat = s.material
            info = {"index": i, "material": mat.name if mat else None, "link": s.link, "faces": used.get(i, 0),
                    "images": []}
            if mat is None:
                row["issues"].append(f"slot {i} is empty")
            elif used.get(i, 0) == 0 and ob.type == 'MESH':
                row["issues"].append(f"slot {i} ({mat.name}) is assigned to no faces")
            if mat and mat.node_tree:
                out_nodes = [n for n in mat.node_tree.nodes if n.type == 'OUTPUT_MATERIAL']
                if not out_nodes or not any(n.inputs['Surface'].is_linked for n in out_nodes):
                    row["issues"].append(f"{mat.name}: material output Surface not connected")
                for n in mat.node_tree.nodes:
                    if n.type != 'TEX_IMAGE':
                        continue
                    img = n.image
                    consumers = _downstream_sockets(n)
                    entry = {"node": n.name, "image": img.name if img else None, "consumers": consumers}
                    if img is None:
                        row["issues"].append(f"{mat.name}/{n.name}: image texture node has no image")
                    else:
                        fp = bpy.path.abspath(img.filepath) if img.filepath else ""
                        exists = bool(img.packed_file) or img.source == 'GENERATED' or (fp and os.path.exists(fp))
                        cs = img.colorspace_settings.name
                        entry.update({"filepath": _p(fp), "exists": exists, "packed": bool(img.packed_file),
                                      "source": img.source, "colorspace": cs, "size": list(img.size)})
                        if not exists:
                            row["issues"].append(f"{mat.name}/{img.name}: missing file {_p(fp)}")
                        data_use = any(c.split(":")[-1] in _NONCOLOR_SOCKETS or c.startswith(("NORMAL_MAP", "BUMP", "DISPLACEMENT")) for c in consumers)
                        color_use = any(c in _COLOR_SOCKETS for c in consumers)
                        if data_use and not color_use and cs not in ("Non-Color", "Raw", "Linear Rec.709", "Generic Data"):
                            row["issues"].append(f"{mat.name}/{img.name}: drives {consumers} but colorspace is {cs} (expect Non-Color)")
                        if color_use and not data_use and cs in ("Non-Color", "Raw", "Generic Data"):
                            row["issues"].append(f"{mat.name}/{img.name}: drives colour {consumers} but colorspace is {cs} (expect sRGB)")
                    info["images"].append(entry)
            row["slots"].append(info)
        out.append(row)
    return out


def texture_padding_report(names=None, max_res=512):
    """Heuristic seam-bleed check for image textures: fraction of texels just
    outside UV islands (1-4 px) that still hold background colour.

    High values mean the texture has little or no edge padding/dilation, so
    mip-mapping will bleed background colour into seams.
    """
    out = []
    for ob in _objects(names):
        if ob.type != 'MESH' or not ob.data.uv_layers:
            continue
        images = []
        for s in ob.material_slots:
            if s.material and s.material.node_tree:
                images += [n.image for n in s.material.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image
                           and n.image.size[0] > 0 and "Color" in "".join(_downstream_sockets(n))]
        if not images:
            out.append({"object": ob.name, "result": "n.a. (no colour image textures)"})
            continue
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        uv = bm.loops.layers.uv.active
        tris = {0: []}
        for f in bm.faces:
            pts = [l[uv].uv.copy() for l in f.loops]
            for i in range(1, len(pts) - 1):
                tris[0].append((pts[0], pts[i], pts[i + 1]))
        bm.free()
        for img in {i.name: i for i in images}.values():
            w, h = img.size
            res = min(max_res, w, h)
            owner, _ = _raster(tris, res)
            _, dist = _min_gap(owner, res)
            px = list(img.pixels[:])

            def texel(cx, cy):
                ix = min(int((cx + 0.5) / res * w), w - 1)
                iy = min(int((cy + 0.5) / res * h), h - 1)
                k = (iy * w + ix) * 4
                return px[k:k + 4]

            far = [texel(i % res, i // res) for i, d in enumerate(dist) if d > 16][:4000]
            if not far:
                out.append({"object": ob.name, "image": img.name, "result": "n.a. (UVs fill the texture)"})
                continue
            bg = [sorted(c[k] for c in far)[len(far) // 2] for k in range(4)]
            ring = [texel(i % res, i // res) for i, d in enumerate(dist) if 1 <= d <= max(1, round(4 * res / w))]
            same = sum(1 for c in ring if sum(abs(c[k] - bg[k]) for k in range(4)) < 0.03)
            out.append({"object": ob.name, "image": img.name, "size": [w, h],
                        "background_rgba": [round(v, 3) for v in bg],
                        "ring_texels": len(ring),
                        "unpadded_ring_fraction": round(same / max(len(ring), 1), 3)})
    return out


# --------------------------------------------------------------------------
# rigging
# --------------------------------------------------------------------------

def _side(name):
    """Return (side, convention), where convention names the suffix family, e.g. ".L/.R"."""
    n = name.lower()
    for l, r in ((".l", ".r"), ("_l", "_r"), ("-l", "-r"), ("left", "right")):
        family = f"{l.upper()}/{r.upper()}" if l != "left" else "Left/Right"
        if n.endswith(l) or (l == "left" and "left" in n):
            return "L", family
        if n.endswith(r) or (r == "right" and "right" in n):
            return "R", family
    return None, None


def rig_report(armature, meshes=None, max_influences=4):
    arm = bpy.data.objects[armature]
    bones = arm.data.bones
    deform = [b.name for b in bones if b.use_deform]
    names = [b.name for b in bones]
    issues = []
    roots = [b.name for b in bones if b.parent is None]
    default_named = [n for n in names if n.startswith("Bone")]
    conventions = {s for s in (_side(n)[1] for n in names) if s}
    if len(conventions) > 1:
        issues.append(f"mixed side-suffix conventions: {sorted(conventions)}")
    lefts = {n for n in names if _side(n)[0] == "L"}
    unmatched = []
    for n in lefts:
        swapped = (n.replace(".L", ".R").replace("_L", "_R").replace(".l", ".r").replace("_l", "_r")
                   .replace("Left", "Right").replace("left", "right"))
        if swapped not in names:
            unmatched.append(n)
    if meshes is None:
        meshes = [o.name for o in bpy.data.objects if o.type == 'MESH' and
                  any(m.type == 'ARMATURE' and m.object == arm for m in o.modifiers)]
    mesh_rows = []
    for mn in meshes:
        ob = bpy.data.objects[mn]
        mods = [m for m in ob.modifiers if m.type == 'ARMATURE' and m.object == arm]
        vg_names = {g.index: g.name for g in ob.vertex_groups}
        deform_set = set(deform)
        unweighted, over_influence, not_normalized = 0, 0, 0
        for v in ob.data.vertices:
            ws = [g.weight for g in v.groups if vg_names.get(g.group) in deform_set and g.weight > 1e-4]
            if not ws:
                unweighted += 1
            if len(ws) > max_influences:
                over_influence += 1
            if ws and abs(sum(ws) - 1) > 0.02:
                not_normalized += 1
        mesh_rows.append({
            "mesh": mn, "armature_modifier": bool(mods), "parent": ob.parent.name if ob.parent else None,
            "verts": len(ob.data.vertices), "unweighted_verts": unweighted,
            f"verts_over_{max_influences}_influences": over_influence, "not_normalized_verts": not_normalized,
            "groups_without_bone": sorted(set(vg_names.values()) - set(names)),
            "deform_bones_without_group": sorted(deform_set - set(vg_names.values())),
        })
    ik = []
    for pb in arm.pose.bones:
        for c in pb.constraints:
            if c.type == 'IK':
                ik.append({"bone": pb.name, "target": c.target.name if c.target else None,
                           "subtarget": c.subtarget, "pole": c.pole_target.name if c.pole_target else None,
                           "chain_count": c.chain_count})
    return {"armature": armature, "bones": len(names), "deform_bones": len(deform), "roots": roots,
            "hierarchy": {b.name: b.parent.name if b.parent else None for b in bones},
            "default_named_bones": default_named, "unmatched_left_bones": unmatched,
            "issues": issues, "meshes": mesh_rows, "ik_constraints": ik,
            "pose_position": arm.data.pose_position}


def _save_pose(arm):
    return {pb.name: (pb.location.copy(), pb.rotation_quaternion.copy(), pb.rotation_euler.copy(),
                      pb.rotation_axis_angle[:], pb.scale.copy()) for pb in arm.pose.bones}


def _load_pose(arm, saved):
    for pb in arm.pose.bones:
        if pb.name in saved:
            loc, q, e, aa, s = saved[pb.name]
            pb.location, pb.rotation_quaternion, pb.rotation_euler = loc, q, e
            pb.rotation_axis_angle = aa
            pb.scale = s


def _joint_spread(mesh_ob, arm, bone_name, dg, ids=None):
    """Mean distance of the verts around a joint to the joint pivot (the bone head).

    A rigid rotation about the pivot keeps this distance, so a drop when posed
    means the skin collapses at the joint (volume loss, candy-wrapper twist).
    ids: the vertex set chosen at rest; pass it back in for the posed measure.
    """
    ev = mesh_ob.evaluated_get(dg)
    me = ev.to_mesh()
    pb = arm.pose.bones[bone_name]
    head = arm.matrix_world @ pb.head
    axis = ((arm.matrix_world @ pb.tail) - head).normalized()
    reach = (pb.tail - pb.head).length * 0.35
    mw = ev.matrix_world
    if ids is None:
        # Verts in a slab across the joint that belong to this bone's family
        # (the bone, its parent, its children, and twist helpers under the
        # parent). Sibling limbs stay out, so the other leg never counts.
        # A sphere would catch the other leg at the knee and miss most of a
        # wide torso ring at the spine.
        family = {pb.bone, *pb.bone.children}
        if pb.bone.parent:
            family.add(pb.bone.parent)
            family |= {c for c in pb.bone.parent.children if "twist" in c.name.lower()}
        gidx = {mesh_ob.vertex_groups[b.name].index for b in family if b.name in mesh_ob.vertex_groups}
        base = mesh_ob.data.vertices
        ids = []
        for v in me.vertices:
            co = mw @ v.co
            if abs((co - head).dot(axis)) > max(reach, 1e-4):
                continue
            if gidx and not any(g.group in gidx and g.weight > 0.2 for g in base[v.index].groups):
                continue
            ids.append(v.index)
    d = [(mw @ me.vertices[i].co - head).length for i in ids if i < len(me.vertices)]
    ev.to_mesh_clear()
    return ids, (sum(d) / len(d) if d else None)


def _refresh_rig(arm):
    """Re-evaluate drivers and constraints. Setting a custom property from Python
    does not trigger dependent drivers on its own."""
    arm.update_tag(refresh={'OBJECT', 'DATA'})
    bpy.context.view_layer.update()


def pose_test(run_id, armature, poses, mesh=None, prefix="pose", render=True, props=None):
    """Apply test poses one at a time, measure joint thickness change and render.

    poses: {"label": {"bone": [rx, ry, rz] degrees (XYZ euler, local)}}
    props: optional pose-bone custom properties to set during the test, e.g.
    {"foot_ik.L": {"ik_fk": 0}} to test FK legs on an IK rig.
    The armature's action is detached during the test (otherwise the animation
    overrides the test pose in renders). Pose, rotation modes, props and action
    are all restored afterwards. thickness_ratio is the posed/rest mean distance
    of the joint's verts to the joint pivot; below 0.85 suggests volume loss or
    candy-wrapper collapse at that joint.
    """
    arm = bpy.data.objects[armature]
    mesh_ob = bpy.data.objects[mesh] if mesh else next(
        (o for o in bpy.data.objects if o.type == 'MESH' and any(m.type == 'ARMATURE' and m.object == arm for m in o.modifiers)), None)
    saved = _save_pose(arm)
    saved_modes = {pb.name: pb.rotation_mode for pb in arm.pose.bones}
    ad = arm.animation_data
    saved_action = (ad.action, ad.action_slot) if ad and ad.action else None
    saved_props = {b: {k: arm.pose.bones[b][k] for k in kv} for b, kv in (props or {}).items()}
    results = []
    try:
        if saved_action:
            ad.action = None
        for b, kv in (props or {}).items():
            for k, v in kv.items():
                arm.pose.bones[b][k] = v
        _refresh_rig(arm)
        dg = bpy.context.evaluated_depsgraph_get()
        for label, spec in poses.items():
            _load_pose(arm, saved)
            dg.update()
            rest = {b: _joint_spread(mesh_ob, arm, b, dg) for b in spec} if mesh_ob else {}
            for b, deg in spec.items():
                pb = arm.pose.bones[b]
                pb.rotation_mode = 'XYZ'
                pb.rotation_euler = Euler([math.radians(a) for a in deg])
            dg.update()
            posed = {b: _joint_spread(mesh_ob, arm, b, dg, rest[b][0])[1] for b in spec} if mesh_ob else {}
            row = {"pose": label, "bones": spec, "joint_verts": {b: len(rest[b][0]) for b in rest},
                   "thickness_ratio": {b: (round(posed[b] / rest[b][1], 3) if rest.get(b) and rest[b][1] and posed.get(b) else None)
                                       for b in spec}}
            if render and mesh_ob:
                path = os.path.join(run_dir(run_id, "review"), f"{prefix}_{label}.png")
                row["render"] = render_view(path, [mesh_ob.name], "PERSP", engine="BLENDER_WORKBENCH", res=384)["path"]
            results.append(row)
    finally:
        _load_pose(arm, saved)
        for pb in arm.pose.bones:
            pb.rotation_mode = saved_modes[pb.name]
        for b, kv in saved_props.items():
            for k, v in kv.items():
                arm.pose.bones[b][k] = v
        if saved_action:
            ad.action = saved_action[0]
            ad.action_slot = saved_action[1]
        _refresh_rig(arm)
    renders = [r["render"] for r in results if r.get("render")]
    sheet = None
    if renders:
        sheet = contact_sheet(renders, os.path.join(run_dir(run_id, "review"), f"{prefix}_sheet.png"),
                              cols=min(4, len(renders)))["path"]
    return {"armature": armature, "mesh": mesh_ob.name if mesh_ob else None, "results": results,
            "sheet": sheet, "sheet_layout": " | ".join(r["pose"] for r in results if r.get("render")),
            "rest_pose_restored": True, "action_restored": bool(saved_action)}


def ik_test(armature, offset=(0.0, 0.0, 0.15)):
    """Move each IK target by offset and report how far the chain tip ends from it. Restores targets."""
    arm = bpy.data.objects[armature]
    out = []
    for pb in arm.pose.bones:
        for c in pb.constraints:
            if c.type != 'IK' or not c.target:
                continue
            tgt = c.target
            if tgt == arm and c.subtarget:
                tpb = arm.pose.bones[c.subtarget]
                orig = tpb.location.copy()
                tpb.location = orig + Vector(offset)
                bpy.context.view_layer.update()
                goal = arm.matrix_world @ tpb.head
            else:
                orig = tgt.location.copy()
                tgt.location = orig + Vector(offset)
                bpy.context.view_layer.update()
                goal = tgt.matrix_world.translation
            tip = arm.matrix_world @ arm.pose.bones[pb.name].tail
            out.append({"bone": pb.name, "target": tgt.name, "subtarget": c.subtarget,
                        "tip_to_target_m": round((tip - goal).length, 4)})
            if tgt == arm and c.subtarget:
                arm.pose.bones[c.subtarget].location = orig
            else:
                tgt.location = orig
            bpy.context.view_layer.update()
    return out


# --------------------------------------------------------------------------
# animation
# --------------------------------------------------------------------------

def _fcurves(idb):
    ad = getattr(idb, "animation_data", None)
    if not ad or not ad.action:
        return []
    try:
        from bpy_extras.anim_utils import action_get_channelbag_for_slot
        cb = action_get_channelbag_for_slot(ad.action, ad.action_slot)
        return list(cb.fcurves) if cb else []
    except ImportError:
        return list(getattr(ad.action, "fcurves", []))


def anim_report(names=None, spike_k=8.0, loop=False, loop_tol=1e-3):
    """Frame range/fps, key ranges, F-curve spikes, popping and loop seams."""
    scene = bpy.context.scene
    fs, fe = scene.frame_start, scene.frame_end
    objs = [bpy.data.objects[n] for n in names] if names else [o for o in scene.objects if _fcurves(o)]
    rows = []
    for ob in objs:
        curves = _fcurves(ob)
        if not curves:
            rows.append({"object": ob.name, "fcurves": 0})
            continue
        keys = [k.co.x for fc in curves for k in fc.keyframe_points]
        spikes, pops, seams = [], [], []
        for fc in curves:
            # Sample one frame past the end: in a loop, frame_end + 1 is frame_start again.
            vals = [fc.evaluate(f) for f in range(fs, fe + 2)]
            if len(vals) < 4:
                continue
            d1 = [vals[i + 1] - vals[i] for i in range(len(vals) - 1)]
            d2 = [d1[i + 1] - d1[i] for i in range(len(d1) - 1)]
            med2 = sorted(abs(x) for x in d2)[len(d2) // 2]
            med1 = sorted(abs(x) for x in d1)[len(d1) // 2]
            # A smooth one-cycle sine peaks at about 0.034 * range in acceleration, so
            # 0.25 * range only trips on real snaps. This keeps constant-speed curves
            # (median acceleration ~0, e.g. treadmill feet) from flagging every ease.
            span = (max(vals) - min(vals)) or 1e-9
            label = f"{fc.data_path}[{fc.array_index}]"
            for i, x in enumerate(d2):
                if abs(x) > max(spike_k * med2, 0.25 * span, 1e-3):
                    spikes.append({"curve": label, "frame": fs + i + 1, "accel": round(x, 4),
                                   "accel_vs_range": round(abs(x) / span, 3)})
            for i, x in enumerate(d1[:-1]):
                if abs(x) > max(spike_k * med1, 0.5 * span, 1e-3):
                    pops.append({"curve": label, "frames": [fs + i, fs + i + 1], "jump": round(x, 4)})
            if loop:
                # Seam: frame_end + 1 must equal frame_start in value. The slope change
                # across the seam (into frame_end + 1, out of frame_start) is an
                # acceleration, so it is judged by the same rule as spikes elsewhere.
                dv = abs(vals[0] - vals[-1])
                dd = abs(d1[0] - d1[-1])
                if dv > loop_tol or dd > max(spike_k * med2, 0.25 * span, loop_tol * 10):
                    seams.append({"curve": label, "start": round(vals[0], 4), "after_end": round(vals[-1], 4),
                                  "velocity_start": round(d1[0], 4), "velocity_end": round(d1[-1], 4)})
        spikes.sort(key=lambda s: s["accel_vs_range"], reverse=True)
        rows.append({"object": ob.name, "fcurves": len(curves),
                     "key_range": [min(keys), max(keys)] if keys else None,
                     "spikes": spikes[:10], "spike_count": len(spikes),
                     "pops": pops[:10], "pop_count": len(pops),
                     "loop_seam_mismatches": seams[:10] if loop else "n.a."})
    return {"frame_start": fs, "frame_end": fe, "fps": scene.render.fps / scene.render.fps_base,
            "duration_s": round((fe - fs + 1) / (scene.render.fps / scene.render.fps_base), 3), "objects": rows}


def foot_slide(armature, bones=None, contact_band=0.02, step=1):
    """World-space foot tracking. Horizontal motion while a foot is in contact is sliding."""
    scene = bpy.context.scene
    arm = bpy.data.objects[armature]
    if bones is None:
        bones = [b.name for b in arm.pose.bones if any(k in b.name.lower() for k in ("foot", "toe", "heel", "ankle"))]
    cur = scene.frame_current
    track = {b: [] for b in bones}
    try:
        for f in range(scene.frame_start, scene.frame_end + 1, step):
            scene.frame_set(f)
            for b in bones:
                track[b].append((f, arm.matrix_world @ arm.pose.bones[b].head))
    finally:
        scene.frame_set(cur)
    out = []
    for b, pts in track.items():
        if not pts:
            continue
        zmin = min(p.z for _, p in pts)
        worst, total = 0.0, 0.0
        frames, speeds = [], []
        for (f0, p0), (f1, p1) in zip(pts, pts[1:]):
            if p0.z <= zmin + contact_band and p1.z <= zmin + contact_band:
                d = ((p1 - p0).to_2d()).length
                total += d
                speeds.append(d)
                if d > 0.005:
                    frames.append(f1)
                worst = max(worst, d)
        # For an in-place (treadmill) cycle the planted foot should move at an even
        # speed, so judge contact_speed_spread rather than the raw slide.
        out.append({"bone": b, "ground_z": round(zmin, 4), "max_slide_per_frame_m": round(worst, 4),
                    "total_slide_m": round(total, 4), "sliding_frames": frames[:30],
                    "contact_frames": len(speeds),
                    "contact_speed_min": round(min(speeds), 4) if speeds else None,
                    "contact_speed_max": round(max(speeds), 4) if speeds else None,
                    "contact_speed_spread": round(max(speeds) - min(speeds), 4) if speeds else None})
    return out


def interpenetration(pairs=None, frames=None, ground_z=0.0, tol=0.002):
    """BVH overlap for object pairs and ground penetration at sampled frames."""
    from mathutils.bvhtree import BVHTree
    scene = bpy.context.scene
    cur = scene.frame_current
    if frames is None:
        n = 8
        fs, fe = scene.frame_start, scene.frame_end
        frames = sorted({fs, fe, *[round(fs + (fe - fs) * i / (n - 1)) for i in range(n)]})
    meshes = [o for o in scene.objects if o.type == 'MESH' and not o.get(TEMP_TAG) and o.visible_get()]
    out = []
    try:
        for f in frames:
            scene.frame_set(f)
            dg = bpy.context.evaluated_depsgraph_get()
            trees = {}
            row = {"frame": f, "overlaps": [], "below_ground": []}
            for o in meshes:
                ev = o.evaluated_get(dg)
                me = ev.to_mesh()
                verts = [ev.matrix_world @ v.co for v in me.vertices]
                low = min((v.z for v in verts), default=ground_z)
                if low < ground_z - tol:
                    row["below_ground"].append({"object": o.name, "min_z": round(low, 4)})
                trees[o.name] = BVHTree.FromPolygons(verts, [p.vertices[:] for p in me.polygons])
                ev.to_mesh_clear()
            todo = pairs or [(a.name, b.name) for i, a in enumerate(meshes) for b in meshes[i + 1:]]
            for a, b in todo:
                if a in trees and b in trees:
                    hits = trees[a].overlap(trees[b])
                    if hits:
                        row["overlaps"].append({"a": a, "b": b, "face_pairs": len(hits)})
            out.append(row)
    finally:
        scene.frame_set(cur)
    return out


def sample_frames(n=6):
    scene = bpy.context.scene
    fs, fe = scene.frame_start, scene.frame_end
    if fe <= fs:
        return [fs]
    return sorted({fs, fe, *[round(fs + (fe - fs) * i / (n - 1)) for i in range(n)]})


# --------------------------------------------------------------------------
# fur / grooming
# --------------------------------------------------------------------------

def groom_report(names=None):
    """Hair-curve objects: counts, lengths, surface binding, material, density."""
    scene = bpy.context.scene
    obs = [bpy.data.objects[n] for n in names] if names else [o for o in scene.objects if o.type == 'CURVES']
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for ob in obs:
        if ob.type != 'CURVES':
            out.append({"object": ob.name, "error": f"type {ob.type}, expected CURVES"})
            continue
        cv = ob.data
        ev = ob.evaluated_get(dg).data
        # evaluated curves include generated children from geometry-node modifiers
        lens = []
        pos = ev.attributes.get("position")
        if pos is not None and len(ev.curves):
            co = [tuple(p.vector) for p in pos.data]
            for c in ev.curves:
                pts = co[c.first_point_index:c.first_point_index + c.points_length]
                lens.append(sum(((pts[i + 1][0] - pts[i][0]) ** 2 + (pts[i + 1][1] - pts[i][1]) ** 2 +
                                 (pts[i + 1][2] - pts[i][2]) ** 2) ** 0.5 for i in range(len(pts) - 1)))
        lens.sort()
        surf = cv.surface
        area = None
        if surf and surf.type == 'MESH':
            mw = surf.matrix_world
            area = sum((mw.to_3x3() @ p.normal * p.area).length for p in surf.data.polygons)
        mats = [s.material.name if s.material else None for s in ob.material_slots]
        out.append({
            "object": ob.name,
            "guide_curves": len(cv.curves), "evaluated_curves": len(ev.curves),
            "points_per_curve_mean": round(len(ev.points) / max(len(ev.curves), 1), 2),
            "length_m": {"min": round(lens[0], 4), "median": round(lens[len(lens) // 2], 4),
                         "max": round(lens[-1], 4)} if lens else None,
            "surface": surf.name if surf else None, "surface_uv_map": cv.surface_uv_map or None,
            "parent": ob.parent.name if ob.parent else None,
            "modifiers": [f"{m.type}:{m.name}" + (f"[{m.node_group.name}]" if getattr(m, "node_group", None) else "")
                          for m in ob.modifiers],
            "materials": mats,
            "hair_shader": any(s.material and s.material.node_tree and any(
                n.type in ('BSDF_HAIR_PRINCIPLED', 'BSDF_HAIR') for n in s.material.node_tree.nodes)
                for s in ob.material_slots),
            "density_per_cm2": round(len(ev.curves) / (area * 1e4), 2) if area else None,
            "hide_render": ob.hide_render,
        })
    return out


# --------------------------------------------------------------------------
# measurement rigs: identical camera + lights across agents and iterations
# --------------------------------------------------------------------------

def _rig_path(run_id, name):
    return os.path.join(run_dir(run_id, "rigs"), f"{name}.json")


def save_rig(run_id, name, camera, lights, res=(600, 600), engine="CYCLES", samples=64, hide_collections=(),
             view_transform="Standard", look="None", exposure=0.0):
    """Store a measurement rig so later renders are comparable.

    camera: {"location": [x,y,z], "look_at": [x,y,z], "lens": 50}
    lights: [{"type": "SUN", "energy": 3, "rotation_deg": [50,0,150], "location": [x,y,z],
              "color": [1,1,1], "size": 0.1}]
    The rig replaces the scene's own lights and world while it renders, so a
    'key-only' rig measures the asset, not the current lighting.
    hide_collections: collections (e.g. a 'Set') hidden from the render, so set
    pieces cannot shadow or occlude the asset being measured.
    view_transform / look / exposure are pinned for the render, so a later change
    to the scene's colour management cannot shift the measurement.
    """
    spec = {"camera": camera, "lights": lights, "res": list(res), "engine": engine, "samples": samples,
            "hide_collections": list(hide_collections),
            "view_transform": view_transform, "look": look, "exposure": exposure}
    p = _rig_path(run_id, name)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(spec, fh, indent=2)
    return {"rig": _p(p)}


def render_with_rig(run_id, name, path):
    """Render through a saved rig. Scene lights and world are switched off for
    the render and restored; temp camera and lights are removed."""
    with open(_rig_path(run_id, name), encoding="utf-8") as fh:
        spec = json.load(fh)
    scene = bpy.context.scene
    r = scene.render
    saved = {"camera": scene.camera, "world": scene.world, "engine": r.engine,
             "res": (r.resolution_x, r.resolution_y, r.resolution_percentage),
             "fp": r.filepath, "fmt": r.image_settings.file_format,
             "samples": scene.cycles.samples if hasattr(scene, "cycles") else None,
             "tl": scene.cycles.time_limit if hasattr(scene, "cycles") else None,
             "hidden": {o.name: o.hide_render for o in scene.objects if o.type == 'LIGHT'},
             "view": (scene.view_settings.view_transform, scene.view_settings.look, scene.view_settings.exposure),
             "colls": {n: bpy.data.collections[n].hide_render for n in spec.get("hide_collections", [])
                       if n in bpy.data.collections}}
    temps = []
    try:
        c = spec["camera"]
        cd = bpy.data.cameras.new("bf_rig_cam")
        cd.lens = c.get("lens", 50)
        cam = _mark_temp(bpy.data.objects.new("bf_rig_cam", cd))
        scene.collection.objects.link(cam)
        temps.append(cam)
        loc, tgt = Vector(c["location"]), Vector(c["look_at"])
        cam.matrix_world = Matrix.Translation(loc) @ (tgt - loc).to_track_quat('-Z', 'Y').to_matrix().to_4x4()
        scene.camera = cam
        for o in scene.objects:
            if o.type == 'LIGHT' and not o.get(TEMP_TAG):
                o.hide_render = True
        scene.world = None
        for n in saved["colls"]:
            bpy.data.collections[n].hide_render = True
        vs = scene.view_settings
        vs.view_transform = spec.get("view_transform", "Standard")
        vs.look = spec.get("look", "None")
        vs.exposure = spec.get("exposure", 0.0)
        for i, l in enumerate(spec["lights"]):
            ld = bpy.data.lights.new(f"bf_rig_light{i}", l.get("type", "SUN"))
            ld.energy = l.get("energy", 3.0)
            ld.color = l.get("color", [1, 1, 1])
            if hasattr(ld, "angle") and l.get("type", "SUN") == "SUN":
                ld.angle = math.radians(l.get("angle_deg", 1.0))
            elif hasattr(ld, "size"):
                ld.size = l.get("size", 0.1)
            lo = _mark_temp(bpy.data.objects.new(f"bf_rig_light{i}", ld))
            lo.location = l.get("location", [0, 0, 1])
            lo.rotation_euler = Euler([math.radians(a) for a in l.get("rotation_deg", [0, 0, 0])])
            scene.collection.objects.link(lo)
            temps.append(lo)
        r.engine = spec.get("engine", "CYCLES")
        r.resolution_x, r.resolution_y = spec["res"]
        r.resolution_percentage = 100
        if hasattr(scene, "cycles"):
            scene.cycles.samples = spec.get("samples", 64)
            scene.cycles.time_limit = 30
        r.image_settings.file_format = 'PNG'
        r.filepath = path
        t = time.time()
        bpy.ops.render.render(write_still=True)
        return {"path": _p(path), "rig": name, "seconds": round(time.time() - t, 1)}
    finally:
        scene.camera, scene.world, r.engine = saved["camera"], saved["world"], saved["engine"]
        r.resolution_x, r.resolution_y, r.resolution_percentage = saved["res"]
        r.filepath, r.image_settings.file_format = saved["fp"], saved["fmt"]
        if saved["samples"] is not None:
            scene.cycles.samples, scene.cycles.time_limit = saved["samples"], saved["tl"]
        for n, h in saved["hidden"].items():
            if n in bpy.data.objects:
                bpy.data.objects[n].hide_render = h
        for n, h in saved["colls"].items():
            bpy.data.collections[n].hide_render = h
        scene.view_settings.view_transform, scene.view_settings.look, scene.view_settings.exposure = saved["view"]
        for ob in temps:
            data = ob.data
            bpy.data.objects.remove(ob, do_unlink=True)
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            elif isinstance(data, bpy.types.Light):
                bpy.data.lights.remove(data)


def region_points(obj_name, vgroup, min_weight=0.8, facing=None, max_angle_deg=60, side=None):
    """World-space centroid of a vertex group's verts (optionally only those
    whose normal points along `facing`), for use as a region_luma sample.

    side: "+X" or "-X" keeps only verts on that side of the object's local X=0,
    so a symmetric group (both ears) does not average into the gap between them.
    """
    ob = bpy.data.objects[obj_name]
    gi = ob.vertex_groups[vgroup].index
    mw = ob.matrix_world
    n3 = mw.to_3x3()
    fdir = Vector(facing).normalized() if facing else None
    pts = []
    for v in ob.data.vertices:
        if any(g.group == gi and g.weight >= min_weight for g in v.groups):
            if side == "+X" and v.co.x <= 0 or side == "-X" and v.co.x >= 0:
                continue
            if fdir is not None and (n3 @ v.normal).normalized().angle(fdir) > math.radians(max_angle_deg):
                continue
            pts.append(mw @ v.co)
    if not pts:
        return None
    c = sum(pts, Vector()) / len(pts)
    return [round(c.x, 5), round(c.y, 5), round(c.z, 5)]


def region_luma(run_id, rig, image_path, regions, box_px=24):
    """Mean luminance in square boxes around world points, projected through a
    saved rig's camera. regions: {"label": [x, y, z]}. Returns luma per region
    and every pairwise ratio, so two iterations can be compared directly."""
    import numpy as np
    with open(_rig_path(run_id, rig), encoding="utf-8") as fh:
        spec = json.load(fh)
    img = bpy.data.images.load(image_path, check_existing=False)
    try:
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    px = px.reshape(h, w, 4)
    lum = 0.2126 * px[:, :, 0] + 0.7152 * px[:, :, 1] + 0.0722 * px[:, :, 2]
    c = spec["camera"]
    loc, tgt = Vector(c["location"]), Vector(c["look_at"])
    rot = (tgt - loc).to_track_quat('-Z', 'Y').to_matrix()
    sensor = 36.0
    out = {}
    half = box_px // 2
    for label, p in regions.items():
        d = rot.transposed() @ (Vector(p) - loc)
        if d.z >= 0:
            out[label] = None
            continue
        # pinhole projection, sensor fit horizontal, square or wide frame
        fx = c.get("lens", 50) / sensor * w
        u = w / 2 + fx * d.x / -d.z
        v = h / 2 + fx * d.y / -d.z
        x0, y0 = int(u) - half, int(v) - half
        if x0 < 0 or y0 < 0 or x0 + box_px > w or y0 + box_px > h:
            out[label] = None
            continue
        out[label] = {"luma": round(float(lum[y0:y0 + box_px, x0:x0 + box_px].mean()), 4), "pixel": [int(u), int(v)]}
    labels = [k for k, v in out.items() if v]
    ratios = {f"{a}/{b}": round(out[a]["luma"] / max(out[b]["luma"], 1e-6), 3)
              for a in labels for b in labels if a != b}
    return {"rig": rig, "image": _p(image_path), "box_px": box_px, "regions": out, "ratios": ratios}


# --------------------------------------------------------------------------
# shot: camera, lighting, render
# --------------------------------------------------------------------------

def render_shot(path, res_pct=None, samples=None, time_limit=None):
    """Render the scene through its own camera to path (PNG).

    res_pct / samples / time_limit override for this render only and are restored.
    Use a small res_pct and a time_limit for previews so one call stays short.
    """
    scene = bpy.context.scene
    r = scene.render
    if scene.camera is None:
        raise RuntimeError("scene has no camera")
    saved = (r.resolution_percentage, r.filepath, r.image_settings.file_format,
             scene.cycles.samples if hasattr(scene, "cycles") else None,
             scene.cycles.time_limit if hasattr(scene, "cycles") else None,
             scene.eevee.taa_render_samples)
    try:
        if res_pct:
            r.resolution_percentage = res_pct
        if samples:
            if r.engine == 'CYCLES':
                scene.cycles.samples = samples
            else:
                scene.eevee.taa_render_samples = samples
        if time_limit and r.engine == 'CYCLES':
            scene.cycles.time_limit = time_limit
        r.image_settings.file_format = 'PNG'
        r.filepath = path
        t = time.time()
        bpy.ops.render.render(write_still=True)
        return {"path": _p(path), "seconds": round(time.time() - t, 1), "engine": r.engine,
                "resolution": [r.resolution_x * r.resolution_percentage // 100,
                               r.resolution_y * r.resolution_percentage // 100]}
    finally:
        r.resolution_percentage, r.filepath, r.image_settings.file_format = saved[0], saved[1], saved[2]
        if saved[3] is not None:
            scene.cycles.samples, scene.cycles.time_limit = saved[3], saved[4]
        scene.eevee.taa_render_samples = saved[5]


def _image_stats(path):
    import numpy as np
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    px = px.reshape(h, w, 4)[:, :, :3]
    lum = 0.2126 * px[:, :, 0] + 0.7152 * px[:, :, 1] + 0.0722 * px[:, :, 2]
    # Immerkaer's fast noise estimate on the luminance
    k = (lum[:-2, :-2] - 2 * lum[:-2, 1:-1] + lum[:-2, 2:]
         - 2 * lum[1:-1, :-2] + 4 * lum[1:-1, 1:-1] - 2 * lum[1:-1, 2:]
         + lum[2:, :-2] - 2 * lum[2:, 1:-1] + lum[2:, 2:])
    sigma = float(np.sqrt(np.pi / 2) * np.abs(k).sum() / (6 * (w - 2) * (h - 2)))
    hist = np.histogram(lum, bins=10, range=(0, 1))[0]
    return {
        "size": [w, h],
        "mean_luminance": round(float(lum.mean()), 4),
        "clipped_pct": round(float((px.max(axis=2) >= 0.995).mean() * 100), 3),
        "crushed_pct": round(float((lum <= 0.005).mean() * 100), 3),
        "p1_p99_luminance": [round(float(np.percentile(lum, 1)), 4), round(float(np.percentile(lum, 99)), 4)],
        "luminance_histogram_10": [int(x) for x in hist],
        "noise_sigma": round(sigma, 5),
    }


def shot_report(image_path, names=None, focus_target=None):
    """Judge a final shot: exposure and noise from the image, plus composition,
    focus, lighting, atmosphere and render settings from the scene.

    focus_target: world point that must be sharp (e.g. between the eyes). Without
    it, focus error is measured against the subject's bounding-box centre, which
    is wrong for close-ups focused on a face.
    """
    from bpy_extras.object_utils import world_to_camera_view
    scene = bpy.context.scene
    cam = scene.camera
    out = {"image": _image_stats(image_path), "scene": scene.name, "engine": scene.render.engine}
    r = scene.render
    out["render"] = {"resolution": [r.resolution_x, r.resolution_y, r.resolution_percentage],
                     "film_transparent": r.film_transparent,
                     "view_transform": scene.view_settings.view_transform, "look": scene.view_settings.look,
                     "exposure": scene.view_settings.exposure}
    if r.engine == 'CYCLES':
        c = scene.cycles
        out["render"].update({"samples": c.samples, "adaptive": c.use_adaptive_sampling,
                              "denoise": c.use_denoising, "time_limit": c.time_limit,
                              "volume_step_rate": getattr(c, "volume_step_rate", None)})
    if cam is None:
        out["camera"] = "missing"
        return out
    cd = cam.data
    subj = _objects(names) if names else []
    comp = None
    if subj:
        center, radius, mn, mx = _world_bbox(subj)
        p = world_to_camera_view(scene, cam, center)
        corners = [world_to_camera_view(scene, cam, Vector((x, y, z)))
                   for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
        fx = [c.x for c in corners]
        fy = [c.y for c in corners]
        thirds = min(((p.x - tx) ** 2 + (p.y - ty) ** 2) ** 0.5 for tx in (1 / 3, 2 / 3) for ty in (1 / 3, 2 / 3))
        dist = (center - cam.matrix_world.translation).length
        comp = {"subject_center_frame": [round(p.x, 3), round(p.y, 3)], "in_front": p.z > 0,
                "subject_bbox_frame": [round(min(fx), 3), round(min(fy), 3), round(max(fx), 3), round(max(fy), 3)],
                "subject_height_fraction": round(max(fy) - min(fy), 3),
                "cropped": min(fx) < 0 or min(fy) < 0 or max(fx) > 1 or max(fy) > 1,
                "distance_to_nearest_third": round(thirds, 3), "camera_to_subject_m": round(dist, 3)}
        out["composition"] = comp
    dof = cd.dof
    focus = None
    if dof.use_dof:
        if dof.focus_object:
            focus = (dof.focus_object.matrix_world.translation - cam.matrix_world.translation).length
        else:
            focus = dof.focus_distance
    out["camera"] = {"name": cam.name, "lens_mm": cd.lens, "sensor_mm": cd.sensor_width, "type": cd.type,
                     "dof": dof.use_dof, "fstop": dof.aperture_fstop if dof.use_dof else None,
                     "focus_object": dof.focus_object.name if dof.use_dof and dof.focus_object else None,
                     "focus_distance_m": round(focus, 3) if focus else None,
                     "focus_error_m": (round(abs(focus - (Vector(focus_target) - cam.matrix_world.translation).length), 4)
                                       if focus and focus_target else
                                       round(abs(focus - comp["camera_to_subject_m"]), 3) if focus and comp else None),
                     "focus_error_against": "focus_target" if focus_target else "subject bbox centre"}
    lights = [o for o in scene.objects if o.type == 'LIGHT' and not o.hide_render]
    out["lights"] = [{"name": o.name, "type": o.data.type, "energy": o.data.energy,
                      "color": [round(c, 3) for c in o.data.color],
                      "volume_factor": getattr(o.data, "volume_factor", None)} for o in lights]
    emissive = [o.name for o in scene.objects if o.type == 'MESH' and any(
        s.material and s.material.node_tree and any(n.type == 'EMISSION' or (
            n.type == 'BSDF_PRINCIPLED' and n.inputs['Emission Strength'].default_value > 0)
            for n in s.material.node_tree.nodes) for s in o.material_slots)]
    out["emissive_meshes"] = emissive
    w = scene.world
    wv = None
    if w and w.node_tree:
        outn = next((n for n in w.node_tree.nodes if n.type == 'OUTPUT_WORLD'), None)
        wv = bool(outn and outn.inputs['Volume'].is_linked)
    vol_objs = [o.name for o in scene.objects if o.type == 'VOLUME' or (o.type == 'MESH' and any(
        s.material and s.material.node_tree and any(
            n.type == 'OUTPUT_MATERIAL' and n.inputs['Volume'].is_linked for n in s.material.node_tree.nodes)
        for s in o.material_slots))]
    out["atmosphere"] = {"world": w.name if w else None, "world_volume": wv, "volume_objects": vol_objs}
    return out


# --------------------------------------------------------------------------
# cleanup
# --------------------------------------------------------------------------

def cleanup():
    """Remove every object and data-block tagged as review-temporary and restore the viewport."""
    removed = []
    for ob in list(bpy.data.objects):
        if ob.get(TEMP_TAG):
            removed.append(ob.name)
            bpy.data.objects.remove(ob, do_unlink=True)
    for coll in (bpy.data.cameras, bpy.data.lights, bpy.data.meshes, bpy.data.materials):
        for d in list(coll):
            if d.get(TEMP_TAG) and d.users == 0:
                removed.append(d.name)
                coll.remove(d)
    vp = viewport_restore()
    left = [o.name for o in bpy.data.objects if o.get(TEMP_TAG)]
    return {"removed": removed, "temp_left": left, "viewport_restored": vp["restored"]}
