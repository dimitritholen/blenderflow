"""blenderflow modeling helper, loaded into the running Blender next to bf_blender.

Load it with ``execute_blender_code`` after bf_blender (the loader in the build
skill does both):

    spec = importlib.util.spec_from_file_location("bf_model", r"<path to this file>")
    bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
    bpy.app.driver_namespace["bfm"] = bfm

Later calls fetch it with ``bfm = bpy.app.driver_namespace["bfm"]``. A file
load (rollback) clears the namespace and the journal context, so reload and
call ``bfm.begin(run_id, phase)`` again.

What it gives the modeler:

* An artist-level vocabulary. Select faces by part, normal and region instead
  of by index; then extrude, inset, bevel, add an edge loop at a height, pull
  vertices with falloff, smooth. Every operation reports what it touched and
  how the mesh changed, so a wrong selection shows up immediately.
* Parts as vertex groups. ``block(..., part="ear.L")`` and ``assign_part``
  give regions stable names that survive operations and fix rounds.
* A modeling plan with a blueprint: front and side outlines in metres, the
  techniques per part, and which part carries which identity trait.
* Reference images (from an image model) placed as image empties at real
  scale, plus a mask and consistency check against the plan.
* Silhouette matching: the model's exact orthographic silhouette (projected
  triangles, no render needed) against the reference or blueprint, as metric
  IoU and shape IoU, with a diff image as evidence.
* Step sheets: four Workbench views in one image with the target outline drawn
  over the front and side views.
* A modeling journal in the run dir: every operation, with the reason.

Guides (blueprint curves, reference empties) live in the collection
``BF_Guides``. They never render and are removed with ``remove_guides()``.
All functions return plain JSON-serialisable data.
"""

import bpy
import bmesh
import hashlib
import importlib.util
import json
import math
import os
import re
import time
from collections import deque

import numpy as np
from mathutils import Euler, Matrix, Vector

GUIDES = "BF_Guides"
GUIDE_TAG = "bf_guide"
TECHNIQUES = ("box", "primitive", "revolve", "tube", "skin", "boolean", "geometry_nodes", "curve", "other")
VIEW_KEYS = {"front": "FRONT", "side": "LEFT", "top": "TOP"}
ALL = "*"  # part= value for a deliberate whole-mesh operation
ASSEMBLY = ("join", "rigid")  # how a part comes back into the asset after per-unit refinement
DEFORMS = ("smile", "open", "blink", "bend", "squash", "twist", "stretch", "other")  # parts[].deforms, motion
JOINT_DEFORMS = ("bend", "twist")  # deform_check: edge rings across a joint near the part's base
# "stretch": evenly spaced rings along the whole part; every other kind: loops around an opening
SUBJECT_KINDS = ("character", "creature", "prop", "scene")  # plan subject_kind
ALIVE = ("character", "creature")  # subject kinds that are animation_ready unless the plan says otherwise
UNIT_TAG = "bf_unit"  # custom property on a unit object (part_split): its unit
ASSET_TAG = "bf_asset"  # custom property on a unit object: the asset it belongs to
REF_COLLECTION = "BF_Blockout_Ref"  # the split blockout, kept out of the scene
SEAM_ATTR = "bf_seam"  # INT point attribute on the assembled mesh: 1 where faces of two units meet
HIGH_SUFFIX = "_high"  # a high-poly bake source (<Asset>_high, <Asset>_<part>_high, in an <Asset>_high collection)
_HERE = os.path.dirname(os.path.abspath(__file__))
_CTX = {"run_id": None, "phase": None}


# --------------------------------------------------------------------------
# plumbing
# --------------------------------------------------------------------------

def _bf():
    """bf_blender, from the namespace or loaded from next to this file."""
    bf = bpy.app.driver_namespace.get("bf")
    if bf is None:
        spec = importlib.util.spec_from_file_location("bf_blender", os.path.join(_HERE, "bf_blender.py"))
        bf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bf)
        bpy.app.driver_namespace["bf"] = bf
    return bf


def _p(path):
    return path.replace("\\", "/")


def _r(v, n=4):
    return round(float(v), n)


def _vec(v):
    return [_r(x) for x in v]


def _obj(name):
    ob = bpy.data.objects.get(name) if isinstance(name, str) else name
    if ob is None:
        raise ValueError(f"object not found: {name}")
    if ob.type != 'MESH':
        raise ValueError(f"{ob.name} is a {ob.type}, not a mesh")
    return ob


def _bake_source(ob):
    """A high-poly copy kept for baking: named *_high or in a *_high collection. It may carry a
    duplicated unit's bf_unit tag, but it is never a unit object."""
    return ob.name.endswith(HIGH_SUFFIX) or any(c.name.endswith(HIGH_SUFFIX) for c in ob.users_collection)


def _unit_objects():
    """Objects tagged as unit objects by part_split, without high-poly bake sources."""
    return [o for o in bpy.data.objects if o.get(UNIT_TAG) is not None and not _bake_source(o)]


def _object_mode():
    ob = bpy.context.view_layer.objects.active
    if ob is not None and ob.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')


def _ref_dir(run_id):
    return _bf().run_dir(run_id, "reference")


def _plan_path(run_id):
    return os.path.join(_bf().run_dir(run_id), "plan.json")


def _load_plan(run_id):
    path = _plan_path(run_id)
    if not os.path.exists(path):
        raise RuntimeError("no plan.json yet: call save_plan(run_id, plan) first")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _view_axes(view):
    """(right, up, look) world vectors of an orthographic view."""
    rot = _bf().VIEWS[VIEW_KEYS.get(view, view).upper()].to_matrix()
    return rot @ Vector((1, 0, 0)), rot @ Vector((0, 1, 0)), rot @ Vector((0, 0, -1))


def _plan_bbox(plan):
    if plan.get("bbox_m"):
        mn, mx = plan["bbox_m"]
        return Vector(mn), Vector(mx)
    d = plan["dimensions_m"]
    return Vector((-d["width"] / 2, -d["depth"] / 2, 0.0)), Vector((d["width"] / 2, d["depth"] / 2, d["height"]))


def _project_extent(view, mn, mx):
    right, up, _ = _view_axes(view)
    corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
    hs = [c.dot(right) for c in corners]
    vs = [c.dot(up) for c in corners]
    return min(hs), max(hs), min(vs), max(vs)


# --------------------------------------------------------------------------
# journal
# --------------------------------------------------------------------------

def begin(run_id, phase):
    """Start (or resume) journalling for a phase. Call after every helper load."""
    _CTX["run_id"], _CTX["phase"] = run_id, phase
    path = os.path.join(_bf().run_dir(run_id), "modeling_journal.md")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"\n## {phase} ({time.strftime('%H:%M:%S')})\n")
    return {"journal": _p(path), "phase": phase}


def note(text):
    """Add a line of reasoning to the journal (a decision, an observation)."""
    _write_journal(f"- note: {text}")
    return {"noted": True}


def _write_journal(line):
    if not _CTX["run_id"]:
        return False
    path = os.path.join(_bf().run_dir(_CTX["run_id"]), "modeling_journal.md")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line.rstrip() + "\n")
    return True


def _log(op, ob, args, out, why):
    short = ", ".join(f"{k}={v}" for k, v in args.items() if v is not None)
    msg = f"- {op}({ob.name if ob else ''}{', ' if short else ''}{short})"
    msg += f" -> faces {out.get('faces')}, d_faces {out.get('delta_faces')}, non-manifold {out.get('non_manifold_edges')}"
    if why:
        msg += f" | why: {why}"
    if not _write_journal(msg):
        out.setdefault("warnings", []).append("journal off: call bfm.begin(run_id, phase) after loading the helper")
    return out


# --------------------------------------------------------------------------
# bmesh helpers and the per-operation report
# --------------------------------------------------------------------------

def _bm(ob):
    _object_mode()
    bpy.context.view_layer.update()  # matrix_world is stale after a location change until the depsgraph runs
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _commit(ob, bm):
    bm.normal_update()
    bm.to_mesh(ob.data)
    ob.data.update()
    bm.free()


def _stats(ob):
    me = ob.data
    nm = 0
    counts = {}
    for p in me.polygons:
        for ek in p.edge_keys:
            counts[ek] = counts.get(ek, 0) + 1
    nm = sum(1 for c in counts.values() if c != 2)
    return {"verts": len(me.vertices), "faces": len(me.polygons), "non_manifold_edges": nm}


def _dims(ob):
    bpy.context.view_layer.update()
    pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx


def _report(op, ob, before, extra=None):
    after = _stats(ob)
    mn, mx = _dims(ob)
    out = {"ok": True, "op": op, "object": ob.name, **after,
           "delta_verts": after["verts"] - before["verts"],
           "delta_faces": after["faces"] - before["faces"],
           "dimensions_m": _vec(mx - mn), "bbox_m": [_vec(mn), _vec(mx)]}
    if extra:
        out.update(extra)
    if after["non_manifold_edges"] > before["non_manifold_edges"]:
        out.setdefault("warnings", []).append(
            f"non-manifold edges rose from {before['non_manifold_edges']} to {after['non_manifold_edges']}")
    sel = sum(1 for p in ob.data.polygons if p.select)
    out["selected_faces"] = sel
    return out


def _deform(bm):
    return bm.verts.layers.deform.verify()


def _group_index(ob, part, create=False):
    vg = ob.vertex_groups.get(part)
    if vg is None:
        if not create:
            raise ValueError(f"{ob.name} has no part '{part}'. Parts: {[g.name for g in ob.vertex_groups]}")
        vg = ob.vertex_groups.new(name=part)
    return vg.index


def _part_faces(ob, bm, part):
    if part == ALL:
        return list(bm.faces)
    gi = _group_index(ob, part)
    dl = _deform(bm)
    return [f for f in bm.faces if all(v[dl].get(gi, 0.0) >= 0.5 for v in f.verts)]


def _part_verts(ob, bm, part):
    if part == ALL:
        return list(bm.verts)
    gi = _group_index(ob, part)
    dl = _deform(bm)
    return [v for v in bm.verts if v[dl].get(gi, 0.0) >= 0.5]


def _selected_faces(bm):
    return [f for f in bm.faces if f.select]


def _set_selection(bm, faces):
    for f in bm.faces:
        f.select = False
    for e in bm.edges:
        e.select = False
    for v in bm.verts:
        v.select = False
    for f in faces:
        f.select = True
    bm.select_flush(True)


def _normal_world(ob, n):
    return (ob.matrix_world.to_3x3().inverted_safe().transposed() @ n).normalized()


def _axis_vec(a):
    if isinstance(a, str):
        s = -1.0 if a.startswith("-") else 1.0
        k = a.strip("+-").upper()
        return Vector({"X": (s, 0, 0), "Y": (0, s, 0), "Z": (0, 0, s)}[k])
    return Vector(a).normalized()


def _sel_summary(ob, faces):
    if not faces:
        return {"count": 0}
    mw = ob.matrix_world
    pts = [mw @ v.co for f in faces for v in f.verts]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    n = Vector((0, 0, 0))
    area = 0.0
    for f in faces:
        a = f.calc_area()
        n += _normal_world(ob, f.normal) * a
        area += a
    return {"count": len(faces), "bbox_m": [_vec(mn), _vec(mx)], "center_m": _vec((mn + mx) / 2),
            "avg_normal": _vec(n.normalized() if n.length > 1e-9 else n), "area_m2": _r(area, 6)}


def _scope_faces(ob, bm, part=None):
    """Faces an operation works on: the part (``"*"`` is the whole mesh), else the selection.

    An empty selection never widens to the whole mesh: a select() that matched
    nothing must not turn the next scale into a whole-object transform.
    """
    if part:
        return _part_faces(ob, bm, part)
    return _selected_faces(bm)


def _refuse(op, ob, bm, part):
    """Report for an operation whose scope resolved to nothing; the mesh is left unchanged."""
    bm.free()
    hint = (f"part '{part}' has no faces" if part else
            "nothing selected: call select(...) first, pass part=, or part=\"*\" for the whole mesh")
    return {"ok": False, "op": op, "object": ob.name, "error": "selection is empty", "hint": hint}


# --------------------------------------------------------------------------
# blockout primitives (real sizes, transforms baked into the mesh)
# --------------------------------------------------------------------------

def _new_mesh_object(name, bm, collection=None, location=(0, 0, 0), part=None):
    me = bpy.data.meshes.new(name)
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    coll = bpy.data.collections.get(collection) if collection else None
    if collection and coll is None:
        coll = bpy.data.collections.new(collection)
        bpy.context.scene.collection.children.link(coll)
    (coll or bpy.context.scene.collection).objects.link(ob)
    ob.location = location
    bpy.context.view_layer.update()
    vg = ob.vertex_groups.new(name=part or name)
    vg.add(list(range(len(me.vertices))), 1.0, 'REPLACE')
    return ob


def block(name, shape="box", size=(1, 1, 1), location=(0, 0, 0), rotation_deg=(0, 0, 0), segments=16,
          part=None, collection=None, why=None):
    """Create a blockout primitive at real size. The whole mesh becomes part ``part`` (default: name).

    shape: box | cylinder | cone | sphere. size is the full extent in metres
    (x, y, z). For a cone, size x/y is the base and the top radius is 0.
    Rotation is baked into the mesh, so transforms stay clean (scale 1, rotation 0).
    """
    _object_mode()
    bm = bmesh.new()
    sx, sy, sz = size
    if shape == "box":
        bmesh.ops.create_cube(bm, size=1.0)
    elif shape in ("cylinder", "cone"):
        bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segments, radius1=0.5,
                              radius2=0.5 if shape == "cylinder" else 0.0, depth=1.0)
    elif shape == "sphere":
        bmesh.ops.create_uvsphere(bm, u_segments=segments, v_segments=max(6, segments // 2), radius=0.5)
    else:
        raise ValueError("shape must be box, cylinder, cone or sphere")
    if shape == "cone":
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    rot = Euler([math.radians(a) for a in rotation_deg]).to_matrix().to_4x4()
    bmesh.ops.transform(bm, matrix=rot @ Matrix.Diagonal((sx, sy, sz, 1.0)), verts=bm.verts)
    ob = _new_mesh_object(name, bm, collection, location, part)
    before = {"verts": 0, "faces": 0, "non_manifold_edges": 0}
    out = _report("block", ob, before, {"part": part or name})
    return _log("block", ob, {"shape": shape, "size": list(size), "location": list(location)}, out, why)


def revolve(name, profile, segments=24, location=(0, 0, 0), part=None, collection=None, why=None):
    """Spin a profile around the Z axis (bottles, vases, wheels, heads seen from the side).

    profile: [[radius, z], ...] from bottom to top, in metres. Points with radius 0
    close the shape on the axis.
    """
    _object_mode()
    bm = bmesh.new()
    vs = [bm.verts.new((max(r, 0.0), 0.0, z)) for r, z in profile]
    edges = [bm.edges.new((vs[i], vs[i + 1])) for i in range(len(vs) - 1)]
    bmesh.ops.spin(bm, geom=vs + edges, cent=(0, 0, 0), axis=(0, 0, 1), angle=math.tau, steps=segments,
                   use_merge=True)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    ob = _new_mesh_object(name, bm, collection, location, part)
    out = _report("revolve", ob, {"verts": 0, "faces": 0, "non_manifold_edges": 0}, {"part": part or name})
    return _log("revolve", ob, {"points": len(profile), "segments": segments}, out, why)


def tube(name, points, radius, segments=8, caps=True, location=(0, 0, 0), part=None, collection=None, why=None):
    """A mesh tube along a polyline (handles, cables, tails, whiskers). points: [[x, y, z], ...] in metres."""
    _object_mode()
    cu = bpy.data.curves.new(name + "_path", 'CURVE')
    cu.dimensions = '3D'
    sp = cu.splines.new('POLY')
    sp.points.add(len(points) - 1)
    for p, co in zip(sp.points, points):
        p.co = (co[0], co[1], co[2], 1.0)
    cu.bevel_depth = radius
    cu.bevel_resolution = max(0, segments // 4 - 1)
    cu.use_fill_caps = caps
    tmp = bpy.data.objects.new(name + "_path", cu)
    bpy.context.scene.collection.objects.link(tmp)
    dg = bpy.context.evaluated_depsgraph_get()
    me = bpy.data.meshes.new_from_object(tmp.evaluated_get(dg))
    bpy.data.objects.remove(tmp, do_unlink=True)
    bpy.data.curves.remove(cu)
    bm = bmesh.new()
    bm.from_mesh(me)
    bpy.data.meshes.remove(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    ob = _new_mesh_object(name, bm, collection, location, part)
    out = _report("tube", ob, {"verts": 0, "faces": 0, "non_manifold_edges": 0}, {"part": part or name})
    return _log("tube", ob, {"points": len(points), "radius": radius}, out, why)


def skin_blockout(name, nodes, subsurf=1, location=(0, 0, 0), part=None, collection=None, why=None):
    """Organic blockout from a skeleton of spheres (creatures, limbs, trunks).

    nodes: [{"name": "hip", "co": [x, y, z], "radius": 0.1, "parent": None}, ...]
    The first node without a parent is the skin root. Adds Skin (+ Subsurf)
    modifiers; call apply_modifiers(name) once the proportions are right, then
    refine the mesh with the other operations.
    """
    _object_mode()
    bm = bmesh.new()
    idx = {}
    for n in nodes:
        idx[n["name"]] = bm.verts.new(n["co"])
    for n in nodes:
        if n.get("parent"):
            bm.edges.new((idx[n["parent"]], idx[n["name"]]))
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    coll = bpy.data.collections.get(collection) if collection else None
    if collection and coll is None:
        coll = bpy.data.collections.new(collection)
        bpy.context.scene.collection.children.link(coll)
    (coll or bpy.context.scene.collection).objects.link(ob)
    ob.location = location
    ob.modifiers.new("Skin", 'SKIN')
    order = list(idx)
    sv = me.skin_vertices[0].data
    root_done = False
    for i, n in enumerate(nodes):
        r = n["radius"]
        sv[order.index(n["name"])].radius = (r, r)
        if not n.get("parent") and not root_done:
            sv[order.index(n["name"])].use_root = True
            root_done = True
    if subsurf:
        m = ob.modifiers.new("Subdivision", 'SUBSURF')
        m.levels = m.render_levels = subsurf
    ob["bf_part_on_apply"] = part or name
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    mn = Vector((min((ev.matrix_world @ Vector(c)).x for c in ev.bound_box),
                 min((ev.matrix_world @ Vector(c)).y for c in ev.bound_box),
                 min((ev.matrix_world @ Vector(c)).z for c in ev.bound_box)))
    mx = Vector((max((ev.matrix_world @ Vector(c)).x for c in ev.bound_box),
                 max((ev.matrix_world @ Vector(c)).y for c in ev.bound_box),
                 max((ev.matrix_world @ Vector(c)).z for c in ev.bound_box)))
    out = {"op": "skin_blockout", "object": ob.name, "nodes": len(nodes), "modifiers": [m.name for m in ob.modifiers],
           "evaluated_dimensions_m": _vec(mx - mn), "next": "apply_modifiers(name) when the proportions are right"}
    _write_journal(f"- skin_blockout({name}, nodes={len(nodes)})" + (f" | why: {why}" if why else ""))
    return out


def apply_modifiers(name, names=None, why=None):
    """Apply modifiers (all, or the named ones) so the mesh can be edited further."""
    ob = _obj(name)
    _object_mode()
    before = _stats(ob)
    applied = []
    for m in list(ob.modifiers):
        mname = m.name
        if names and mname not in names:
            continue
        with bpy.context.temp_override(object=ob, active_object=ob):
            bpy.ops.object.modifier_apply(modifier=mname)
        applied.append(mname)
    part = ob.get("bf_part_on_apply")
    if part:
        vg = ob.vertex_groups.get(part) or ob.vertex_groups.new(name=part)
        vg.add(list(range(len(ob.data.vertices))), 1.0, 'REPLACE')
        del ob["bf_part_on_apply"]
    out = _report("apply_modifiers", ob, before, {"applied": applied})
    return _log("apply_modifiers", ob, {"names": names}, out, why)


def mirror(name, axis="X", clipping=True, merge=True, why=None):
    """Add a Mirror modifier (model one half, the other follows). Keeps it live; apply later if needed."""
    ob = _obj(name)
    m = ob.modifiers.get("Mirror") or ob.modifiers.new("Mirror", 'MIRROR')
    m.use_axis[0], m.use_axis[1], m.use_axis[2] = ("X" in axis), ("Y" in axis), ("Z" in axis)
    m.use_clip = clipping
    m.use_mirror_merge = merge
    out = {"op": "mirror", "object": ob.name, "axis": axis, "clipping": clipping,
           "modifiers": [x.name for x in ob.modifiers]}
    _write_journal(f"- mirror({ob.name}, axis={axis})" + (f" | why: {why}" if why else ""))
    return out


# --------------------------------------------------------------------------
# parts and selection
# --------------------------------------------------------------------------

def assign_part(name, part, exclusive=True, why=None):
    """Name the currently selected faces as a part (vertex group).

    New geometry inherits the parts of what it was extruded from, so a leg
    extruded from the seat starts as "seat". assign_part moves it: with
    exclusive=True, vertices used only by the selected faces leave their other
    parts. Vertices on the border stay in both parts (they are the joint).
    """
    if part == ALL:
        raise ValueError(f"'{ALL}' is reserved for the whole mesh: pick a real part name")
    ob = _obj(name)
    bm = _bm(ob)
    faces = _selected_faces(bm)
    if not faces:
        bm.free()
        raise ValueError("nothing selected: call select(...) first")
    gi = _group_index(ob, part, create=True)
    dl = _deform(bm)
    fset = set(faces)
    for f in faces:
        for v in f.verts:
            if exclusive and all(lf in fset for lf in v.link_faces):
                for k in [k for k in v[dl].keys() if k != gi]:
                    del v[dl][k]
            v[dl][gi] = 1.0
    summ = _sel_summary(ob, faces)
    _commit(ob, bm)
    out = {"op": "assign_part", "object": ob.name, "part": part, "selection": summ}
    _write_journal(f"- assign_part({ob.name}, {part}, faces={summ['count']})" + (f" | why: {why}" if why else ""))
    return out


def parts(name):
    """List the parts of an object with face counts and world bounding boxes."""
    ob = _obj(name)
    bm = _bm(ob)
    out = {}
    for vg in ob.vertex_groups:
        faces = _part_faces(ob, bm, vg.name)
        out[vg.name] = _sel_summary(ob, faces)
    bm.free()
    return {"object": ob.name, "parts": out}


def select(name, part=None, normal=None, max_angle=35.0, within=None, extend=False):
    """Select faces the way an artist would describe them.

    part: only faces of this part. normal: "+Z", "-Y" or a vector; keeps faces
    whose world normal is within max_angle degrees. within: [[xmin, ymin, zmin],
    [xmax, ymax, zmax]] world box for face centres. extend: add to the selection.
    Returns what got selected; check it before you operate.
    """
    ob = _obj(name)
    bm = _bm(ob)
    faces = _part_faces(ob, bm, part) if part else list(bm.faces)
    mw = ob.matrix_world
    if normal is not None:
        nv = _axis_vec(normal)
        lim = math.cos(math.radians(max_angle))
        faces = [f for f in faces if _normal_world(ob, f.normal).dot(nv) >= lim]
    if within is not None:
        mn, mx = Vector(within[0]), Vector(within[1])
        def inside(f):
            c = mw @ f.calc_center_median()
            return all(mn[i] - 1e-6 <= c[i] <= mx[i] + 1e-6 for i in range(3))
        faces = [f for f in faces if inside(f)]
    if extend:
        faces = list({*faces, *_selected_faces(bm)})
    _set_selection(bm, faces)
    summ = _sel_summary(ob, faces)
    _commit(ob, bm)
    out = {"op": "select", "object": ob.name, "selection": summ}
    if not faces:
        out["warnings"] = ["selection is empty: loosen max_angle or the box"]
    return out


# --------------------------------------------------------------------------
# operations on the selection (or a part)
# --------------------------------------------------------------------------

def extrude(name, distance, direction=None, part=None, why=None):
    """Extrude the selected faces (or a part) as one region by ``distance`` metres.

    direction: None = average face normal; or "+Z", "-X", or a vector. The new
    cap becomes the selection, ready for the next step.
    """
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    faces = _scope_faces(ob, bm, part)
    if not faces:
        return _refuse("extrude", ob, bm, part)
    if direction is None:
        n = Vector((0, 0, 0))
        for f in faces:
            n += f.normal * f.calc_area()
        d_local = n.normalized()
    else:
        d_world = _axis_vec(direction)
        d_local = (ob.matrix_world.to_3x3().inverted_safe() @ d_world).normalized()
    ret = bmesh.ops.extrude_face_region(bm, geom=faces)
    new_verts = [g for g in ret["geom"] if isinstance(g, bmesh.types.BMVert)]
    new_faces = [g for g in ret["geom"] if isinstance(g, bmesh.types.BMFace)]
    bmesh.ops.delete(bm, geom=faces, context='FACES')
    bmesh.ops.translate(bm, vec=d_local * distance, verts=new_verts)
    _set_selection(bm, new_faces)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    summ = _sel_summary(ob, new_faces)
    _commit(ob, bm)
    out = _report("extrude", ob, before, {"selection": summ})
    return _log("extrude", ob, {"distance": distance, "direction": direction, "part": part}, out, why)


def inset(name, thickness, depth=0.0, individual=False, part=None, why=None):
    """Inset the selected faces (panels, eye sockets, rims). The inner faces stay selected."""
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    faces = _scope_faces(ob, bm, part)
    if not faces:
        return _refuse("inset", ob, bm, part)
    if individual:
        bmesh.ops.inset_individual(bm, faces=faces, thickness=thickness, depth=depth, use_even_offset=True)
    else:
        bmesh.ops.inset_region(bm, faces=faces, thickness=thickness, depth=depth, use_even_offset=True)
    _set_selection(bm, faces)
    summ = _sel_summary(ob, faces)
    _commit(ob, bm)
    out = _report("inset", ob, before, {"selection": summ})
    return _log("inset", ob, {"thickness": thickness, "depth": depth, "part": part}, out, why)


def bevel(name, width, segments=2, angle=30.0, part=None, boundary_only=False, why=None):
    """Bevel edges whose faces meet at more than ``angle`` degrees.

    Scope: part (``"*"`` = whole object), else the selection. boundary_only bevels
    only the outline of the selection (e.g. the rim of an inset panel).
    """
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    faces = set(_scope_faces(ob, bm, part))
    if not faces:
        return _refuse("bevel", ob, bm, part)
    edges = set()
    for f in faces:
        for e in f.edges:
            lf = e.link_faces
            if len(lf) != 2:
                continue
            if boundary_only:
                if (lf[0] in faces) != (lf[1] in faces):
                    edges.add(e)
            elif lf[0] in faces and lf[1] in faces and math.degrees(e.calc_face_angle(0.0)) >= angle:
                edges.add(e)
    if not edges:
        bm.free()
        out = {"ok": False, "op": "bevel", "object": ob.name, "edges": 0,
               "warnings": ["no edges matched: lower angle or check scope"]}
        return out
    bmesh.ops.bevel(bm, geom=list(edges), offset=width, offset_type='OFFSET', segments=segments, profile=0.5,
                    affect='EDGES', clamp_overlap=True)
    _commit(ob, bm)
    out = _report("bevel", ob, before, {"edges_beveled": len(edges)})
    return _log("bevel", ob, {"width": width, "segments": segments, "angle": angle, "part": part}, out, why)


def loop_cut(name, axis="Z", at=0.0, part=None, why=None):
    """Add an edge loop where the plane ``axis = at`` (world) crosses the mesh or a part.

    The human version: "add a loop at knee height" is loop_cut(body, "Z", 0.25, part="leg.L").
    """
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    faces = _part_faces(ob, bm, part) if part else list(bm.faces)
    geom = list({*faces, *(e for f in faces for e in f.edges), *(v for f in faces for v in f.verts)})
    a = _axis_vec(axis.strip("+-") if isinstance(axis, str) else axis)
    inv = ob.matrix_world.inverted_safe()
    co_l = inv @ (a * at)
    no_l = (ob.matrix_world.to_3x3().transposed() @ a).normalized()
    ret = bmesh.ops.bisect_plane(bm, geom=geom, plane_co=co_l, plane_no=no_l, dist=1e-6)
    cut_edges = [g for g in ret["geom_cut"] if isinstance(g, bmesh.types.BMEdge)]
    _commit(ob, bm)
    out = _report("loop_cut", ob, before, {"new_loop_edges": len(cut_edges)})
    if not cut_edges:
        out.setdefault("warnings", []).append("plane missed the geometry: check axis/at against the part bbox")
    return _log("loop_cut", ob, {"axis": axis, "at": at, "part": part}, out, why)


def _scope_verts(ob, bm, part):
    """Vertices of the part (``"*"`` is the whole mesh), else of the selection; never widens."""
    if part:
        return _part_verts(ob, bm, part)
    return list({v for f in _selected_faces(bm) for v in f.verts})


def move(name, offset, part=None, why=None):
    """Move the selection (or a part) by a world offset in metres."""
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    vs = _scope_verts(ob, bm, part)
    if not vs:
        return _refuse("move", ob, bm, part)
    d = ob.matrix_world.to_3x3().inverted_safe() @ Vector(offset)
    bmesh.ops.translate(bm, vec=d, verts=vs)
    _commit(ob, bm)
    out = _report("move", ob, before, {"verts_moved": len(vs)})
    return _log("move", ob, {"offset": list(offset), "part": part}, out, why)


def scale(name, factor, pivot=None, part=None, why=None):
    """Scale the selection (or a part) around a world pivot (default: its centre). factor: number or [x, y, z]."""
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    vs = _scope_verts(ob, bm, part)
    if not vs:
        return _refuse("scale", ob, bm, part)
    f3 = (factor,) * 3 if isinstance(factor, (int, float)) else tuple(factor)
    mw = ob.matrix_world
    if pivot is None:
        pts = [mw @ v.co for v in vs]
        mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        pivot = (mn + mx) / 2
    pivot = Vector(pivot)
    inv = mw.inverted_safe()
    for v in vs:
        w = mw @ v.co
        w = pivot + Vector(((w - pivot).x * f3[0], (w - pivot).y * f3[1], (w - pivot).z * f3[2]))
        v.co = inv @ w
    _commit(ob, bm)
    out = _report("scale", ob, before, {"verts_scaled": len(vs), "pivot": _vec(pivot)})
    return _log("scale", ob, {"factor": factor, "part": part}, out, why)


def rotate(name, axis="Z", degrees=0.0, pivot=None, part=None, why=None):
    """Rotate the selection (or a part) around a world axis through a pivot (default: its centre)."""
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    vs = _scope_verts(ob, bm, part)
    if not vs:
        return _refuse("rotate", ob, bm, part)
    mw = ob.matrix_world
    if pivot is None:
        pts = [mw @ v.co for v in vs]
        pivot = sum(pts, Vector()) / max(len(pts), 1)
    pivot = Vector(pivot)
    rot = Matrix.Rotation(math.radians(degrees), 3, _axis_vec(axis))
    inv = mw.inverted_safe()
    for v in vs:
        v.co = inv @ (pivot + rot @ (mw @ v.co - pivot))
    _commit(ob, bm)
    out = _report("rotate", ob, before, {"verts_rotated": len(vs), "pivot": _vec(pivot)})
    return _log("rotate", ob, {"axis": axis, "degrees": degrees, "part": part}, out, why)


def pull(name, center, offset, radius, falloff="SMOOTH", part=None, why=None):
    """Push or pull vertices with a soft falloff (proportional editing).

    Every vertex within ``radius`` metres of ``center`` (world) moves by
    ``offset`` times a weight that fades to 0 at the radius.
    falloff: SMOOTH | SPHERE | LINEAR | CONSTANT.
    """
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    vs = _part_verts(ob, bm, part) if part else list(bm.verts)
    if not vs:
        return _refuse("pull", ob, bm, part)
    mw = ob.matrix_world
    inv3 = mw.to_3x3().inverted_safe()
    c = Vector(center)
    off_l = inv3 @ Vector(offset)
    moved = 0
    for v in vs:
        d = (mw @ v.co - c).length
        if d >= radius:
            continue
        t = d / radius
        w = {"SMOOTH": 1 - (3 * t * t - 2 * t * t * t), "SPHERE": math.sqrt(max(0.0, 1 - t * t)),
             "LINEAR": 1 - t, "CONSTANT": 1.0}[falloff.upper()]
        v.co += off_l * w
        moved += 1
    _commit(ob, bm)
    out = _report("pull", ob, before, {"verts_moved": moved})
    if not moved:
        out.setdefault("warnings", []).append("no vertices within radius of center")
    return _log("pull", ob, {"center": list(center), "offset": list(offset), "radius": radius, "part": part}, out, why)


def smooth(name, factor=0.5, iterations=2, part=None, why=None):
    """Relax vertices (soften lumpy organic forms). Scope: part (``"*"`` = whole mesh), else the selection."""
    ob = _obj(name)
    before = _stats(ob)
    bm = _bm(ob)
    vs = _scope_verts(ob, bm, part)
    if not vs:
        return _refuse("smooth", ob, bm, part)
    has_mirror = any(m.type == 'MIRROR' and m.use_clip for m in ob.modifiers)
    for _ in range(iterations):
        bmesh.ops.smooth_vert(bm, verts=vs, factor=factor, use_axis_x=True, use_axis_y=True, use_axis_z=True,
                              mirror_clip_x=has_mirror, clip_dist=1e-4)
    _commit(ob, bm)
    out = _report("smooth", ob, before, {"verts": len(vs)})
    return _log("smooth", ob, {"factor": factor, "iterations": iterations, "part": part}, out, why)


def describe(name):
    """Snapshot of an object for the modeler: stats, dimensions, parts, modifiers."""
    ob = _obj(name)
    mn, mx = _dims(ob)
    return {"object": ob.name, **_stats(ob), "dimensions_m": _vec(mx - mn), "bbox_m": [_vec(mn), _vec(mx)],
            "modifiers": [m.name for m in ob.modifiers], "parts": parts(name)["parts"]}


# --------------------------------------------------------------------------
# masks: rasterising silhouettes in metric space
# --------------------------------------------------------------------------

class _Grid:
    """A metric 2D grid over a view: h (right) and v (up) in metres."""

    def __init__(self, h0, h1, v0, v1, res=320, margin=0.06):
        span = max(h1 - h0, v1 - v0, 1e-6)
        pad = span * margin
        self.h0, self.v0 = h0 - pad, v0 - pad
        self.px = (span + 2 * pad) / res
        self.w = max(1, int(math.ceil((h1 - h0 + 2 * pad) / self.px)))
        self.h = max(1, int(math.ceil((v1 - v0 + 2 * pad) / self.px)))

    def centers(self):
        hs = self.h0 + (np.arange(self.w) + 0.5) * self.px
        vs = self.v0 + (np.arange(self.h) + 0.5) * self.px
        return hs, vs


def _mesh_tris_2d(objs, view):
    right, up, _ = _view_axes(view)
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for ob in objs:
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            me.calc_loop_triangles()
            n = len(me.vertices)
            co = np.empty(n * 3, dtype=np.float64)
            me.vertices.foreach_get("co", co)
            co = co.reshape(n, 3)
            mw = np.array(ev.matrix_world)
            co = co @ mw[:3, :3].T + mw[:3, 3]
            t = len(me.loop_triangles)
            idx = np.empty(t * 3, dtype=np.int64)
            me.loop_triangles.foreach_get("vertices", idx)
            idx = idx.reshape(t, 3)
            h = co @ np.array(right)
            v = co @ np.array(up)
            out.append(np.stack([h[idx], v[idx]], axis=-1))
        finally:
            ev.to_mesh_clear()
    return np.concatenate(out) if out else np.zeros((0, 3, 2))


def _raster_tris(tris, grid):
    mask = np.zeros((grid.h, grid.w), dtype=bool)
    if len(tris) == 0:
        return mask
    hs, vs = grid.centers()
    px = (tris[:, :, 0] - grid.h0) / grid.px - 0.5
    py = (tris[:, :, 1] - grid.v0) / grid.px - 0.5
    x0 = np.clip(np.floor(px.min(1)).astype(int), 0, grid.w - 1)
    x1 = np.clip(np.ceil(px.max(1)).astype(int), 0, grid.w - 1)
    y0 = np.clip(np.floor(py.min(1)).astype(int), 0, grid.h - 1)
    y1 = np.clip(np.ceil(py.max(1)).astype(int), 0, grid.h - 1)
    for i in range(len(tris)):
        (ax, ay), (bx, by), (cx, cy) = zip(px[i], py[i])
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(area) < 1e-12:
            continue
        xs = np.arange(x0[i], x1[i] + 1)
        ys = np.arange(y0[i], y1[i] + 1)
        X, Y = np.meshgrid(xs, ys)
        w0 = (bx - X) * (cy - Y) - (by - Y) * (cx - X)
        w1 = (cx - X) * (ay - Y) - (cy - Y) * (ax - X)
        w2 = (ax - X) * (by - Y) - (ay - Y) * (bx - X)
        eps = -1e-9 * abs(area)
        if area > 0:
            ins = (w0 >= eps) & (w1 >= eps) & (w2 >= eps)
        else:
            ins = (w0 <= -eps) & (w1 <= -eps) & (w2 <= -eps)
        mask[y0[i]:y1[i] + 1, x0[i]:x1[i] + 1] |= ins
    return _close(mask)


def _shift(m, dy, dx):
    out = np.zeros_like(m)
    h, w = m.shape
    out[max(dy, 0):h + min(dy, 0), max(dx, 0):w + min(dx, 0)] = m[max(-dy, 0):h + min(-dy, 0), max(-dx, 0):w + min(-dx, 0)]
    return out


def _dilate(m):
    return m | _shift(m, 1, 0) | _shift(m, -1, 0) | _shift(m, 0, 1) | _shift(m, 0, -1)


def _erode(m):
    return m & _shift(m, 1, 0) & _shift(m, -1, 0) & _shift(m, 0, 1) & _shift(m, 0, -1)


def _close(m):
    return _erode(_dilate(m)) | m


def _raster_polygon(poly_hv, grid):
    hs, vs = grid.centers()
    H, V = np.meshgrid(hs, vs)
    inside = np.zeros(H.shape, dtype=bool)
    pts = np.asarray(poly_hv, dtype=np.float64)
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if y1 == y2:
            continue
        cond = (y1 > V) != (y2 > V)
        xint = x1 + (V - y1) * (x2 - x1) / (y2 - y1)
        inside ^= cond & (H < xint)
    return inside


def _outline_to_hv(view, pts):
    """Plan outlines use world pairs: front [x, z], side [y, z], top [x, y]."""
    right, up, _ = _view_axes(view)
    out = []
    for a, b in pts:
        w = {"front": Vector((a, 0, b)), "side": Vector((0, a, b)), "top": Vector((a, b, 0))}[view]
        out.append((w.dot(right), w.dot(up)))
    return out


def _bbox_mask(m):
    ys, xs = np.nonzero(m)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())


def _shape_norm(m, G=160):
    bb = _bbox_mask(m)
    if bb is None:
        return np.zeros((G, 1), dtype=bool)
    x0, x1, y0, y1 = bb
    crop = m[y0:y1 + 1, x0:x1 + 1]
    h, w = crop.shape
    nw = max(1, int(round(w / h * G)))
    yi = np.minimum((np.arange(G) * h / G).astype(int), h - 1)
    xi = np.minimum((np.arange(nw) * w / nw).astype(int), w - 1)
    return crop[yi][:, xi]


def _iou(a, b):
    u = (a | b).sum()
    return float((a & b).sum() / u) if u else 0.0


def _shape_iou(a, b):
    na, nb = _shape_norm(a), _shape_norm(b)
    W = max(na.shape[1], nb.shape[1])
    def pad(m):
        out = np.zeros((m.shape[0], W), dtype=bool)
        o = (W - m.shape[1]) // 2
        out[:, o:o + m.shape[1]] = m
        return out
    return _iou(pad(na), pad(nb))


def _save_mask_png(path, layers, size=None):
    """layers: list of (bool mask, rgb). Later layers paint over earlier ones; background white."""
    h, w = layers[0][0].shape
    rgba = np.ones((h, w, 4), dtype=np.float32)
    for m, rgb in layers:
        rgba[m, 0], rgba[m, 1], rgba[m, 2] = rgb
    _save_rgba(path, rgba)
    return _p(path)


def _save_rgba(path, rgba):
    h, w = rgba.shape[:2]
    img = bpy.data.images.new("bf_tmp_mask", w, h, alpha=True)
    try:
        img.pixels.foreach_set(rgba.astype(np.float32).ravel())
        img.filepath_raw = path
        img.file_format = 'PNG'
        img.save()
    finally:
        bpy.data.images.remove(img)


def _load_rgba(path, max_side=None):
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        if w == 0 or h == 0:
            raise RuntimeError(f"could not read image: {path}")
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    px = px.reshape(h, w, 4)
    step = 1
    if max_side and max(w, h) > max_side:
        step = int(math.ceil(max(w, h) / max_side))
        px = px[::step, ::step]
    return px, step, (w, h)


# --------------------------------------------------------------------------
# plan and blueprint
# --------------------------------------------------------------------------

def _guides():
    coll = bpy.data.collections.get(GUIDES)
    if coll is None:
        coll = bpy.data.collections.new(GUIDES)
        bpy.context.scene.collection.children.link(coll)
    coll.hide_render = True
    return coll


def _tag_guide(ob):
    ob[GUIDE_TAG] = True
    ob.hide_render = True
    ob.hide_select = True
    return ob


def _deform_errors(p):
    """save_plan's check of a part's optional ``deforms`` and ``deform_region``."""
    errs = []

    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    d = p.get("deforms")
    if "deforms" in p and (not isinstance(d, list) or any(x not in DEFORMS for x in d)):
        errs.append(f"deforms must be a list of {DEFORMS}")
    if "deform_region" not in p:
        return errs
    r = p["deform_region"]
    if not isinstance(r, dict):
        return errs + ["deform_region must be {center, axis, radius, inner_radius} (every key optional)"]
    extra = sorted(set(r) - {"center", "axis", "radius", "inner_radius"})
    if extra:
        errs.append(f"deform_region has unknown keys {extra}")
    for k in ("center", "axis"):
        if k in r and not (isinstance(r[k], list) and len(r[k]) == 3 and all(num(v) for v in r[k])):
            errs.append(f"deform_region.{k} must be [x, y, z]")
        elif k == "axis" and k in r and not any(r[k]):
            errs.append("deform_region.axis must not be zero")
    if "radius" in r and not (num(r["radius"]) and r["radius"] > 0):
        errs.append("deform_region.radius must be a positive number (metres)")
    if "inner_radius" in r and not (num(r["inner_radius"]) and r["inner_radius"] >= 0):
        errs.append("deform_region.inner_radius must be a number of at least 0 (metres)")
    elif num(r.get("radius")) and num(r.get("inner_radius")) and r["inner_radius"] >= r["radius"]:
        errs.append("deform_region.inner_radius must be smaller than radius")
    return errs


def animation_ready(plan):
    """Whether deform_check gates this plan: ``animation_ready`` when the plan sets it, else
    true for a character or creature and false for a prop or scene. A plan without
    subject_kind (older plans) is animation_ready only when a part lists ``deforms``."""
    if isinstance(plan.get("animation_ready"), bool):
        return plan["animation_ready"]
    if plan.get("subject_kind") in SUBJECT_KINDS:
        return plan["subject_kind"] in ALIVE
    return any(p.get("deforms") for p in plan.get("parts", []))


def _motion_check(plan, names, errors, warnings):
    """save_plan's check of subject_kind, animation_ready and the motion plan.

    Appends to errors and warnings; returns a copy of the plan in which every part a move
    names carries the move's kinds as ``deforms`` (deform_check reads those).
    """
    import copy
    kind = plan.get("subject_kind")
    if kind is None:
        warnings.append(f"no subject_kind (one of {SUBJECT_KINDS}): animation_ready falls back to "
                        f"{animation_ready(plan)}; set it")
    elif kind not in SUBJECT_KINDS:
        errors.append(f"subject_kind must be one of {SUBJECT_KINDS}")
    if "animation_ready" in plan and not isinstance(plan["animation_ready"], bool):
        errors.append("animation_ready must be true or false")
    motion = plan.get("motion")
    if motion is None:
        warnings.append("no motion plan: list the subject's natural moves under 'motion' "
                        "(it decides which parts deform and which extra parts, such as eyelids, are needed)")
        motion = []
    elif not isinstance(motion, list):
        errors.append("motion must be a list of moves {name, deforms, parts, requires}")
        motion = []
    derived = {}
    for i, m in enumerate(motion):
        if not isinstance(m, dict):
            errors.append(f"motion[{i}] must be {{name, deforms, parts, requires}}")
            continue
        label = m.get("name") if isinstance(m.get("name"), str) and m["name"].strip() else None
        if label is None:
            errors.append(f"motion[{i}] needs a name (\"blink\", \"neck retract\")")
            label = f"motion[{i}]"
        kinds = m.get("deforms")
        if not isinstance(kinds, list) or not kinds or any(k not in DEFORMS for k in kinds):
            errors.append(f"move '{label}': deforms must be a non-empty list of {DEFORMS}")
            kinds = []
        moved = m.get("parts")
        if not isinstance(moved, list) or not moved:
            errors.append(f"move '{label}': parts must list the parts it deforms")
            moved = []
        req = m.get("requires", [])
        if not isinstance(req, list):
            errors.append(f"move '{label}': requires must be a list of part names")
            req = []
        for n in moved + req:
            if n not in names:
                errors.append(f"move '{label}' names unknown part '{n}': add the part to the plan")
        both = [str(n).lower() for n in moved + req]
        if "blink" in kinds and not any("lid" in n for n in both):
            errors.append(f"move '{label}' blinks but names no eyelid part: plan eyelid parts "
                          "(eyelid.L, eyelid.R) and list them in its parts")
        if "open" in kinds and "mouth" in label.lower() and not any("lip" in n or "inner" in n for n in both):
            warnings.append(f"move '{label}' opens a mouth but names no lip or inner-mouth part: "
                            "plan them (lips.upper, mouth_inner) so the opening has loops to open")
        for n in moved:
            if isinstance(n, str):
                derived.setdefault(n, set()).update(k for k in kinds if k in DEFORMS)
    out = copy.deepcopy(plan)
    for p in out.get("parts", []):
        if "name" not in p:
            continue
        want = derived.get(p["name"])
        if want is not None:
            if "deforms" in p and isinstance(p["deforms"], list) and set(p["deforms"]) != want:
                errors.append(f"part {p['name']}: deforms {p['deforms']} disagree with the motion plan "
                              f"{sorted(want)}; drop the part's deforms or fix the moves")
            p["deforms"] = [k for k in DEFORMS if k in want]
        elif p.get("deforms") and plan.get("motion") is not None:
            errors.append(f"part {p['name']}: deforms {p['deforms']} but no move in the motion plan names it")
        if "deform_region" in p and not p.get("deforms"):
            warnings.append(f"part {p['name']} has a deform_region but no deforms: deform_check() skips it")
    return out


def _whole(v):
    """A positive whole number (bool and float are not)."""
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _budget_check(plan, errors, warnings):
    """save_plan's check of the triangle budget: plan ``budget_tris`` and parts[].tris.

    Both are optional, positive whole numbers. With budget_tris set, every part with geometry
    (a bbox_m; boolean cut-outs have none) should carry ``tris`` (warning), the parts' tris must
    not add up to more than the budget (error) and should use at least 70% of it (warning).
    """
    budget = plan.get("budget_tris")
    if "budget_tris" in plan and not _whole(budget):
        errors.append("budget_tris must be a whole number above 0 (triangles, a quad counts 2)")
        budget = None
    total, missing = 0, []
    for p in plan.get("parts", []):
        if "name" not in p:
            continue
        if "tris" in p:
            if _whole(p["tris"]):
                total += p["tris"]
            else:
                errors.append(f"part {p['name']}: tris must be a whole number above 0 (all its instances)")
        elif p.get("bbox_m"):
            missing.append(p["name"])
    if budget is None:
        return
    if missing:
        warnings.append(f"budget_tris {budget} but no tris on {', '.join(missing)}: split the budget over "
                        "every part with geometry (parts[].tris), so tri_budget can gate each part")
    if total > budget:
        errors.append(f"parts' tris add up to {total}, over budget_tris {budget}")
    elif total < 0.7 * budget:
        warnings.append(f"parts' tris add up to {total}, under 70% of budget_tris {budget}: spend the rest "
                        "where the silhouette and the deforming joints need it")


def save_plan(run_id, plan):
    """Validate and store the modeling plan, draw the blueprint guides and a blueprint sheet.

    plan = {
      "subject": "rabbit", "style": "stylised",
      "subject_kind": "creature",  # character | creature | prop | scene (missing: a warning, for old plans)
      "animation_ready": true,     # optional; default true for a character or creature, false otherwise
      "budget_tris": 12000,        # optional: the triangle budget of the whole asset (game target)
      "dimensions_m": {"width": x-extent, "depth": y-extent, "height": z-extent},
      "facing": "-Y",            # the subject looks at the FRONT camera
      "parts": [{"name": "head", "technique": "skin", "traits": ["muzzle"],
                 "bbox_m": [[xmin, ymin, zmin], [xmax, ymax, zmax]],  # where the part sits, world metres
                 "count": 1,          # repeated instances (4 legs, 8 spokes); bbox_m then spans all of them
                 "floating": false,   # true only if it must not touch the rest (a halo)
                 "unit": "head",      # optional: the unit it is refined in after the blockout
                                      # (default: its own name; eye.L and eye.R can share "eyes")
                 "assembly": "join",  # optional: "join" (default) merges into the body mesh in
                                      # assemble(); "rigid" stays a separate object (hat, shell)
                 "tris": 1800,        # optional: the part's share of budget_tris, all instances
                                      # together (count); tri_budget() gates it
                 "deforms": ["smile", "open"],  # optional: how the part must deform (rig or animation
                                      # in scope): smile | open | blink | bend | squash | twist | other
                 "deform_region": {"center": [x, y, z], "axis": [x, y, z], "radius": r, "inner_radius": r0},
                                      # optional, world metres, every key optional: the opening (mouth
                                      # slit, eye) the loops ring; see deform_check() for the defaults
                 "notes": "..."}],
      "identity_traits": {"long ears": ["ear.L", "ear.R"], ...},
      "motion": [{"name": "blink", "deforms": ["blink"], "parts": ["eyelid.L", "eyelid.R"],
                  "requires": []},   # optional extra parts the move needs (an inner mouth)
                 {"name": "neck retract", "deforms": ["stretch", "bend"], "parts": ["neck"]}, ...],
      "outlines": {"front": [[x, z], ...], "side": [[y, z], ...], "top": [[x, y], ...] (optional)},
      "bbox_m": [[xmin, ymin, zmin], [xmax, ymax, zmax]]  (optional; default: bottom centre at origin)
    }
    Outlines are closed polygons in metres, world coordinates. Front is seen
    from -Y (x right, z up); side from -X (+y is LEFT in that view, so the face
    of a subject facing -Y is on the right).

    motion: the subject's natural moves, written for every subject (a missing motion plan is a
    warning, for old plans). Each move names the parts it deforms and how, in the ``deforms``
    vocabulary; a retract is stretch (plus bend when it curls). Every part a move names gets the
    union of its moves' kinds as ``deforms`` in the stored plan; a part's own ``deforms`` must
    agree. Errors: unknown parts, a blink without an eyelid part (a part named *lid*).

    budget_tris and parts[].tris: positive whole numbers (anything else is an error). With
    budget_tris set, the parts' tris must not add up to more than it (error), should use at
    least 70% of it (warning), and every part with a bbox_m should have tris (warning).
    """
    if plan.get("kind") == "scene":
        return _save_scene_plan(run_id, plan)
    errors, warnings = [], []
    for k in ("subject", "dimensions_m", "parts", "identity_traits", "outlines"):
        if k not in plan:
            errors.append(f"missing '{k}'")
    d = plan.get("dimensions_m", {})
    for k in ("width", "depth", "height"):
        if not isinstance(d.get(k), (int, float)) or d.get(k, 0) <= 0:
            errors.append(f"dimensions_m.{k} must be a positive number")
    names = set()
    for p in plan.get("parts", []):
        if "name" not in p:
            errors.append("every part needs a name")
            continue
        names.add(p["name"])
        if p.get("technique") not in TECHNIQUES:
            errors.append(f"part {p['name']}: technique must be one of {TECHNIQUES}")
        bb = p.get("bbox_m")
        if bb is None:
            if p.get("technique") != "boolean":
                errors.append(f"part {p['name']}: needs bbox_m [[xmin,ymin,zmin],[xmax,ymax,zmax]] "
                              "(only boolean cut-outs may leave it out)")
        elif (not isinstance(bb, list) or len(bb) != 2 or any(len(c) != 3 for c in bb)
              or any(bb[0][k] >= bb[1][k] for k in range(3))):
            errors.append(f"part {p['name']}: bbox_m must be [[min x,y,z],[max x,y,z]] with min < max")
        if "symmetric" in p and not isinstance(p["symmetric"], bool):
            errors.append(f"part {p['name']}: symmetric must be true or false")
        c = p.get("count", 1)
        if not isinstance(c, int) or c < 1:
            errors.append(f"part {p['name']}: count must be a whole number of at least 1")
        if p.get("assembly", "join") not in ASSEMBLY:
            errors.append(f"part {p['name']}: assembly must be one of {ASSEMBLY}")
        u = p.get("unit", p["name"])
        if not isinstance(u, str) or not u.strip():
            errors.append(f"part {p['name']}: unit must be a non-empty name")
        elif p.get("floating") and p.get("assembly", "join") == "join":
            warnings.append(f"part {p['name']} is floating but assembly join: assemble() puts it in the body "
                            "mesh as a loose island; mark it rigid to keep it a separate object")
        errors += [f"part {p['name']}: {e}" for e in _deform_errors(p)]
    _budget_check(plan, errors, warnings)
    for u in _plan_units(plan):
        mixed = {pp.get("assembly", "join") for pp in plan.get("parts", [])
                 if "name" in pp and (pp.get("unit") or pp["name"]) == u["unit"]}
        if len(mixed) > 1:
            errors.append(f"unit {u['unit']} mixes join and rigid parts ({', '.join(u['parts'])}): "
                          "a unit is either merged into the body or kept separate")
    plan = _motion_check(plan, names, errors, warnings)
    for trait, owners in plan.get("identity_traits", {}).items():
        if not owners:
            errors.append(f"identity trait '{trait}' has no part that builds it")
        for o in owners:
            if o not in names:
                errors.append(f"identity trait '{trait}' names unknown part '{o}'")
    outl = plan.get("outlines", {})
    for v in ("front", "side"):
        if len(outl.get(v, [])) < 3:
            errors.append(f"outlines.{v} needs at least 3 points")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings}

    mn, mx = _plan_bbox(plan)
    span = max(mx - mn)
    for p in plan["parts"]:
        bb = p.get("bbox_m")
        if bb and any(bb[0][k] < mn[k] - 0.05 * span or bb[1][k] > mx[k] + 0.05 * span for k in range(3)):
            warnings.append(f"part {p['name']} reaches outside the asset's dimensions_m box")
    for v in [k for k in ("front", "side", "top") if outl.get(k)]:
        hv = _outline_to_hv(v, outl[v])
        h0, h1, v0, v1 = _project_extent(v, mn, mx)
        oh = max(p[0] for p in hv) - min(p[0] for p in hv)
        ov = max(p[1] for p in hv) - min(p[1] for p in hv)
        for label, got, want in (("horizontal", oh, h1 - h0), ("vertical", ov, v1 - v0)):
            if want > 0 and abs(got - want) / want > 0.1:
                warnings.append(f"outlines.{v} {label} extent {got:.3f} m differs from the plan's {want:.3f} m")

    path = _plan_path(run_id)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=2)

    coll = _guides()
    created = []
    for v in [k for k in ("front", "side", "top") if outl.get(k)]:
        nm = f"BF_Blueprint_{v}"
        old = bpy.data.objects.get(nm)
        if old is not None:
            cu = old.data
            bpy.data.objects.remove(old, do_unlink=True)
            bpy.data.curves.remove(cu)
        cu = bpy.data.curves.new(nm, 'CURVE')
        cu.dimensions = '3D'
        sp = cu.splines.new('POLY')
        pts = outl[v]
        sp.points.add(len(pts) - 1)
        span = max(mx - mn)
        for p, (a, b) in zip(sp.points, pts):
            if v == "front":
                co = (a, mx.y + span * 0.5, b)
            elif v == "side":
                co = (mx.x + span * 0.5, a, b)
            else:
                co = (a, b, mn.z - span * 0.05)
            p.co = (*co, 1.0)
        sp.use_cyclic_u = True
        ob = _tag_guide(bpy.data.objects.new(nm, cu))
        coll.objects.link(ob)
        created.append(nm)

    bpy.context.view_layer.update()
    sheet = blueprint_sheet(run_id)
    _write_journal(f"- save_plan: {len(names)} parts, traits {list(plan['identity_traits'])}")
    return {"ok": True, "plan": _p(path), "guides": created, "blueprint_sheet": sheet["path"],
            "animation_ready": animation_ready(plan), "warnings": warnings}


def _target_mask(run_id, plan, view, grid):
    """The target silhouette for a view: an imported reference if present, else the blueprint outline."""
    meta = os.path.join(_ref_dir(run_id), f"{view}.json")
    if os.path.exists(meta):
        with open(meta, encoding="utf-8") as fh:
            m = json.load(fh)
        mask = np.load(m["mask_npy"])
        hs, vs = grid.centers()
        H, V = np.meshgrid(hs, vs)
        sgn = -1.0 if m.get("flip") else 1.0
        cols = np.floor(m["cx_px"] + sgn * (H - m["h_center_m"]) / m["m_per_px"]).astype(int)
        rows = np.floor(m["bottom_px"] + (V - m["v_min_m"]) / m["m_per_px"]).astype(int)
        ok = (cols >= 0) & (cols < mask.shape[1]) & (rows >= 0) & (rows < mask.shape[0])
        out = np.zeros(H.shape, dtype=bool)
        out[ok] = mask[rows[ok], cols[ok]]
        return out, "reference"
    pts = plan.get("outlines", {}).get(view)
    if not pts:
        return None, None
    return _raster_polygon(_outline_to_hv(view, pts), grid), "blueprint"


def blueprint_sheet(run_id, res=420):
    """Black-on-white front and side blueprint silhouettes side by side, at the same scale (for the critic)."""
    plan = _load_plan(run_id)
    mn, mx = _plan_bbox(plan)
    panels = []
    span = 0
    for v in ("front", "side"):
        h0, h1, v0, v1 = _project_extent(v, mn, mx)
        span = max(span, h1 - h0, v1 - v0)
    for v in ("front", "side"):
        h0, h1, v0, v1 = _project_extent(v, mn, mx)
        hc, vc = (h0 + h1) / 2, (v0 + v1) / 2
        g = _Grid(hc - span / 2, hc + span / 2, vc - span / 2, vc + span / 2, res=res, margin=0.08)
        m = _raster_polygon(_outline_to_hv(v, plan["outlines"][v]), g)
        panels.append(m)
    hmax = max(p.shape[0] for p in panels)
    gap = np.zeros((hmax, 12), dtype=bool)
    def fit(p):
        out = np.zeros((hmax, p.shape[1]), dtype=bool)
        out[:p.shape[0]] = p
        return out
    sheet = np.concatenate([fit(panels[0]), gap, fit(panels[1])], axis=1)
    sep = np.zeros_like(sheet)
    sep[:, panels[0].shape[1] + 5:panels[0].shape[1] + 7] = True
    path = os.path.join(_ref_dir(run_id), "blueprint_sheet.png")
    _save_mask_png(path, [(sheet, (0.0, 0.0, 0.0)), (sep, (0.75, 0.75, 0.75))])
    return {"path": _p(path), "layout": "left: front (from -Y), right: side (from -X, face on the right)"}


# --------------------------------------------------------------------------
# reference images (generated by an image model, placed at real scale)
# --------------------------------------------------------------------------

def _largest_component(mask):
    h, w = mask.shape
    seen = np.zeros_like(mask)
    best = None
    best_n = 0
    flat = mask.ravel()
    ys, xs = np.nonzero(mask)
    for sy, sx in zip(ys, xs):
        if seen[sy, sx]:
            continue
        comp = []
        dq = deque([(sy, sx)])
        seen[sy, sx] = True
        while dq:
            y, x = dq.popleft()
            comp.append(y * w + x)
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        if len(comp) > best_n:
            best_n, best = len(comp), comp
    out = np.zeros(h * w, dtype=bool)
    if best:
        out[np.array(best)] = True
    return out.reshape(h, w), int(best_n)


def _fill_small_holes(mask, max_frac=0.004):
    inv = ~mask
    h, w = mask.shape
    seen = np.zeros_like(mask)
    limit = max(4, int(mask.sum() * max_frac))
    filled = mask.copy()
    ys, xs = np.nonzero(inv)
    for sy, sx in zip(ys, xs):
        if seen[sy, sx]:
            continue
        comp = []
        border = False
        dq = deque([(sy, sx)])
        seen[sy, sx] = True
        while dq:
            y, x = dq.popleft()
            comp.append((y, x))
            if y in (0, h - 1) or x in (0, w - 1):
                border = True
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and inv[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        if not border and len(comp) <= limit:
            for y, x in comp:
                filled[y, x] = True
    return filled


def _runs(row):
    """(start, end) of every run of True in a 1D boolean array, end exclusive."""
    d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def _run_lengths(m):
    """For every True pixel, the length of the horizontal run it sits in (0 elsewhere)."""
    out = np.zeros(m.shape, dtype=np.int32)
    for y in range(m.shape[0]):
        for s0, e0 in _runs(m[y]):
            out[y, s0:e0] = e0 - s0
    return out


def _box_any(m, r, axis):
    """True where any pixel within r along ``axis`` is True (a 1D box dilation)."""
    pad = [(r + 1, r) if a == axis else (0, 0) for a in (0, 1)]
    c = np.cumsum(np.pad(m.astype(np.int32), pad), axis=axis)
    n = m.shape[axis]
    hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
    lo = np.take(c, np.arange(0, n), axis=axis)
    return hi - lo > 0


def _remove_lines(mask, step=1, min_frac=0.12):
    """Drop thin straight lines (panel frames, grid lines, rules) from a figure mask.

    A track is a long run along one axis (at least min_frac of that dimension,
    after closing 1-2 px gaps so dashed lines count); its thin stretches (the
    mask is thin across them) are line candidates. A figure crossing a frame
    line (an ear tip, a boot) is thick there, so it is never a candidate. The
    candidates of a track are removed when any thin stretch has a free end, one
    that runs into background or a corner instead of a solid part: a frame or
    ground line. A thin part held at both ends by solid parts (a lamp pole
    between base and shade, a chair leg) stays.
    """
    thin = max(2, int(math.ceil(6 / step)))
    r = thin + 2
    dens = mask.astype(np.float32)  # becomes the box sum of the mask, radius r
    for ax in (0, 1):
        c = np.cumsum(np.pad(dens, [(r + 1, r) if a == ax else (0, 0) for a in (0, 1)]), axis=ax)
        n = mask.shape[ax]
        dens = (np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax) - np.take(c, np.arange(n), axis=ax))
    solid = mask & (dens / (2 * r + 1) ** 2 > 0.5)
    lines = np.zeros_like(mask)
    for t in (False, True):
        m, sd = (mask.T, solid.T) if t else (mask, solid)
        closed = ~_box_any(~_box_any(m, 1, 1), 1, 1)  # closing along the run axis
        min_len = min_frac * m.shape[1]
        hit = m & (_run_lengths(closed) >= min_len) & (_run_lengths(m.T).T <= thin)
        found = np.zeros_like(m)
        for y in np.flatnonzero(hit.any(axis=1)):
            for s0, e0 in _runs(closed[y]):
                hs = hit[y, s0:e0]
                if e0 - s0 < min_len or not hs.any():
                    continue
                for a, b in _runs(hs):
                    a, b = a + s0, b + s0
                    if not (a > s0 and sd[y, max(s0, a - r):a].any() and b < e0 and sd[y, b:min(e0, b + r)].any()):
                        found[y, s0:e0] |= hs
                        break
        lines |= found.T if t else found
    return mask & ~lines


def _image_mask(px, threshold=0.15, step=1):
    rgb = px[:, :, :3]
    a = px[:, :, 3]
    if a.min() < 0.5 and a.max() > 0.5:
        return a > 0.5, "alpha"
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    bg = np.median(border, axis=0)
    dist = np.abs(rgb - bg).max(axis=2)
    # A studio backdrop is rarely flat (vignette, gradient): fit a smooth quadratic
    # background to the pixels that look like background, so light clothing in the
    # middle is not lost against a background that is darker at the border.
    h, w = dist.shape
    yy, xx = np.mgrid[0:h, 0:w]
    u, v = (xx / max(w - 1, 1) * 2 - 1).ravel(), (yy / max(h - 1, 1) * 2 - 1).ravel()
    basis = np.stack([np.ones_like(u), u, v, u * u, u * v, v * v], axis=1)
    flat = rgb.reshape(-1, 3)
    for _ in range(2):
        idx = np.flatnonzero((dist <= threshold).ravel())
        if len(idx) < 0.1 * h * w:
            break
        idx = idx[::max(1, len(idx) // 20000)]
        coef = np.linalg.lstsq(basis[idx], flat[idx], rcond=None)[0]
        dist = np.abs(flat - basis @ coef).max(axis=1).reshape(h, w)
    return _remove_lines(dist > threshold, step), "background_distance"


def _components(mask):
    """All 4-connected components of a boolean mask, as arrays of flat indices."""
    h, w = mask.shape
    seen = np.zeros_like(mask)
    comps = []
    ys, xs = np.nonzero(mask)
    for sy, sx in zip(ys, xs):
        if seen[sy, sx]:
            continue
        comp = []
        dq = deque([(sy, sx)])
        seen[sy, sx] = True
        while dq:
            y, x = dq.popleft()
            comp.append(y * w + x)
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        comps.append(np.array(comp))
    return comps


def reference_split(run_id, image_path, min_share=0.01, threshold=0.15, margin=0.08, figure_share=0.25):
    """Split a reference sheet with several views (front | side | back, or a 2x2 grid) into one image per view.

    Finds the separate figures on a plain background after removing frame and
    grid lines; labels and specks smaller than min_share of the biggest figure
    are dropped. A piece of at least figure_share of the biggest is a figure; a
    smaller piece close to a figure joins it (a hat, a held prop), and one far
    from every figure is an inset (a hand close-up) that comes back under
    "insets", not "views". Views come in reading order: rows top to bottom, left
    to right inside a row. Look at the crops and decide which is the front and
    which the side, then pass each to reference_import. A figure the background
    check could not separate comes back as one crop: then crop by hand.
    """
    px, step, (W, H) = _load_rgba(image_path, max_side=900)
    raw, method = _image_mask(px, threshold, step)
    h, w = raw.shape
    comps = _components(raw)
    if not comps:
        return {"ok": False, "issues": ["no figure found against the background"]}
    big = max(len(c) for c in comps)
    comps = [c for c in comps if len(c) >= min_share * big]
    figs = [[c] for c in comps if len(c) >= figure_share * big]
    near = max(3, int(0.03 * max(h, w)))
    grown, cols = [], []
    for g in figs:
        m = np.zeros(h * w, dtype=bool)
        m[g[0]] = True
        grown.append(_box_any(_box_any(m.reshape(h, w), near, 0), near, 1).ravel())
        cols.append((int((g[0] % w).min()), int((g[0] % w).max())))
    loose = []
    for c in comps:
        if len(c) >= figure_share * big:
            continue
        cx = ((c % w).min() + (c % w).max()) / 2  # a hat sits over its figure; an inset beside it does not
        hits = [int(gm[c].sum()) if lo <= cx <= hi else 0 for gm, (lo, hi) in zip(grown, cols)]
        k = int(np.argmax(hits))
        if hits[k]:
            figs[k].append(c)
        else:
            loose.append([c])

    def box(parts):
        idx = np.concatenate(parts)
        ys, xs = idx // w, idx % w
        return [int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())]

    fboxes = [box(g) for g in figs]
    iboxes = [box(g) for g in loose]
    # reading order; pixel rows run bottom-up, so the top row has the highest y
    rows = []
    for i in sorted(range(len(fboxes)), key=lambda i: -(fboxes[i][2] + fboxes[i][3])):
        b = fboxes[i]
        for row in rows:
            r = fboxes[row[0]]
            if min(b[3], r[3]) - max(b[2], r[2]) > 0.5 * min(b[3] - b[2], r[3] - r[2]):
                row.append(i)
                break
        else:
            rows.append([i])
    rows = [sorted(row, key=lambda i: fboxes[i][0]) for row in rows]

    full, _, _ = _load_rgba(image_path)
    rdir = _ref_dir(run_id)
    stem = os.path.splitext(os.path.basename(image_path))[0]
    every = fboxes + iboxes

    def crop(b, name):
        x0, x1, y0, y1 = b
        mw, mh = int((x1 - x0) * margin) + 4, int((y1 - y0) * margin) + 4
        lx, hx, ly, hy = x0 - mw, x1 + mw, y0 - mh, y1 + mh
        for o in every:  # the margin stops halfway to a neighbouring figure or inset
            if o is b:
                continue
            if o[2] <= y1 and o[3] >= y0:
                if o[1] < x0:
                    lx = max(lx, (o[1] + x0) // 2)
                if o[0] > x1:
                    hx = min(hx, (o[0] + x1) // 2)
            if o[0] <= x1 and o[1] >= x0:
                if o[3] < y0:
                    ly = max(ly, (o[3] + y0) // 2)
                if o[2] > y1:
                    hy = min(hy, (o[2] + y1) // 2)
        X0, X1 = max(0, lx * step), min(W, (hx + 1) * step)
        Y0, Y1 = max(0, ly * step), min(H, (hy + 1) * step)
        path = os.path.join(rdir, f"{stem}_{name}.png")
        _save_rgba(path, full[Y0:Y1, X0:X1].copy())
        return path

    n = len(fboxes)
    out = []
    for ri, row in enumerate(rows):
        for ci, i in enumerate(row):
            x0, x1, y0, y1 = fboxes[i]
            path = crop(fboxes[i], f"view{len(out) + 1}")
            out.append({"path": _p(path), "position": f"{len(out) + 1} of {n}", "row": ri + 1, "column": ci + 1,
                        "aspect_w_over_h": round((x1 - x0 + 1) / (y1 - y0 + 1), 3), "height_px": (y1 - y0 + 1) * step})
    insets = []
    for k, (x0, x1, y0, y1) in enumerate(iboxes):
        path = crop(iboxes[k], f"inset{k + 1}")
        insets.append({"path": _p(path), "center_from_top_left": [round((x0 + x1 + 1) / 2 / w, 3),
                                                                   round(1 - (y0 + y1 + 1) / 2 / h, 3)]})
    issues = []
    if len(out) == 1:
        issues.append("only one figure found: the image is a single view, or the views touch")
    _write_journal(f"- reference_split({os.path.basename(image_path)}) -> {len(out)} view(s), {len(insets)} inset(s)")
    return {"ok": True, "views": out, "insets": insets, "order": "rows top to bottom, left to right inside a row",
            "issues": issues, "method": method}


def photo_sheet(run_id, paths, label="research_photos", cell=256, cols=4):
    """Candidate photos side by side, each scaled into a cell, for picking the clearest views cheaply.

    Order is left to right, top to bottom, the same order as paths; the result lists which
    file sits at which position. One sheet of 12 photos costs about as much to look at as
    two single photos.
    """
    panels = []
    for pth in paths:
        px, _, _ = _load_rgba(pth)
        a = px[:, :, 3:4]
        px[:, :, :3] = px[:, :, :3] * a + (1 - a)
        px[:, :, 3] = 1
        h, w = px.shape[:2]
        sc = min(cell / w, cell / h)
        nw, nh = max(1, int(w * sc)), max(1, int(h * sc))
        yi = np.minimum((np.arange(nh) / sc).astype(int), h - 1)
        xi = np.minimum((np.arange(nw) / sc).astype(int), w - 1)
        small = px[yi][:, xi]
        tile = np.ones((cell, cell, 4), dtype=np.float32)
        tile[:, :, :3] = 0.92
        y0, x0 = (cell - nh) // 2, (cell - nw) // 2
        tile[y0:y0 + nh, x0:x0 + nw] = small
        panels.append(tile)
    cols = max(1, min(cols, len(panels)))
    rows = (len(panels) + cols - 1) // cols
    gap = 6
    H, W = rows * cell + (rows - 1) * gap, cols * cell + (cols - 1) * gap
    sheet = np.ones((H, W, 4), dtype=np.float32)
    for i, t in enumerate(panels):
        r, c = divmod(i, cols)
        top = H - r * (cell + gap) - cell
        sheet[top:top + cell, c * (cell + gap):c * (cell + gap) + cell] = t
    out = os.path.join(_bf().run_dir(run_id, "research"), f"{label}.png")
    _save_rgba(out, sheet)
    return {"path": _p(out), "positions": [{"position": i + 1, "file": _p(pth)} for i, pth in enumerate(paths)],
            "layout": f"{cols} per row, numbered left to right, top to bottom, starting at 1"}


def reference_import(run_id, view, image_path, flip=False, threshold=0.15):
    """Turn a generated reference image into a scaled guide and a target silhouette.

    view: "front" or "side". The subject is scaled so its height matches the
    plan; the image is placed as an image empty behind the model, visible only
    in that orthographic view. flip mirrors it (use when the subject faces the
    wrong way). Returns the mask stats and how its proportions compare with the
    plan. The mask is saved for silhouette_match and the critic.
    """
    if view not in ("front", "side"):
        raise ValueError("view must be front or side")
    plan = _load_plan(run_id)
    px, step, (W0, H0) = _load_rgba(image_path, max_side=640)
    raw, method = _image_mask(px, threshold, step)
    comp, n = _largest_component(raw)
    mask = _fill_small_holes(comp)
    h, w = mask.shape
    bb = _bbox_mask(mask)
    issues = []
    if bb is None or n < 0.002 * h * w:
        return {"ok": False, "issues": ["no subject found against the background"], "view": view}
    x0, x1, y0, y1 = bb
    if x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1:
        issues.append("subject touches the image border (cropped): regenerate with more margin")
    fill = float(mask.sum() / ((x1 - x0 + 1) * (y1 - y0 + 1)))
    if fill < 0.15:
        issues.append(f"subject fills only {fill:.0%} of its box: probably noise or a line drawing")
    if mask.sum() > 0.85 * h * w:
        issues.append("mask covers almost the whole image: background not separable")

    mn, mx = _plan_bbox(plan)
    h0, h1, v0, v1 = _project_extent(view, mn, mx)
    bh = y1 - y0 + 1
    mpp = (v1 - v0) / bh
    cx = (x0 + x1 + 1) / 2
    width_m = (x1 - x0 + 1) * mpp
    want = h1 - h0
    width_err = (width_m - want) / want if want else 0.0

    rdir = _ref_dir(run_id)
    npy = os.path.join(rdir, f"{view}_mask.npy")
    np.save(npy, mask)
    mpng = os.path.join(rdir, f"{view}_mask.png")
    _save_mask_png(mpng, [(mask, (0.0, 0.0, 0.0))])
    meta = {"view": view, "image": _p(image_path), "mask_npy": _p(npy), "mask_png": _p(mpng), "flip": bool(flip),
            "m_per_px": mpp, "cx_px": cx, "bottom_px": y0, "h_center_m": (h0 + h1) / 2, "v_min_m": v0,
            "mask_size_px": [w, h], "downsample": step, "method": method,
            "width_m_at_plan_height": round(width_m, 4), "plan_width_m": round(want, 4),
            "width_error": round(width_err, 4), "fill": round(fill, 3), "issues": issues}
    with open(os.path.join(rdir, f"{view}.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)

    # image empty, behind the model, aligned to the view
    coll = _guides()
    nm = f"BF_Reference_{view}"
    old = bpy.data.objects.get(nm)
    if old is not None:
        bpy.data.objects.remove(old, do_unlink=True)
    img = bpy.data.images.load(image_path, check_existing=True)
    emp = _tag_guide(bpy.data.objects.new(nm, None))
    emp.empty_display_type = 'IMAGE'
    emp.data = img
    full_w, full_h = W0, H0
    mpp_full = mpp / step
    emp.empty_display_size = max(full_w, full_h) * mpp_full
    u = (cx * step) / full_w
    vfrac = (y0 * step) / full_h
    if flip:
        emp.scale = (-1.0, 1.0, 1.0)  # mirrors around the anchor column, so the offset stays
    emp.empty_image_offset = (-u, -vfrac)
    emp.empty_image_depth = 'BACK'
    emp.show_empty_image_only_axis_aligned = True
    emp.use_empty_image_alpha = True
    emp.color[3] = 0.5
    right, up, look = _view_axes(view)
    rot = _bf().VIEWS[VIEW_KEYS[view]]
    span = max(mx - mn)
    anchor = right * ((h0 + h1) / 2) + up * v0
    emp.location = anchor + look * span
    emp.rotation_euler = rot
    coll.objects.link(emp)

    if abs(width_err) > 0.15:
        issues.append(f"at the plan's height the reference is {width_err:+.0%} off the plan's "
                      f"{'width' if view == 'front' else 'depth'}")
    meta["issues"] = issues
    with open(os.path.join(rdir, f"{view}.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
    bpy.context.view_layer.update()
    _write_journal(f"- reference_import({view}, flip={flip}) width_error {width_err:+.1%}, issues {len(issues)}")
    return {"ok": not issues, "view": view, "mask_png": _p(mpng), "guide": nm, "width_error": round(width_err, 4),
            "fill": round(fill, 3), "issues": issues}


def reference_consistency(run_id, tolerance=0.15):
    """Do the imported references agree with the plan and with each other?

    Both views are scaled to the plan's height, so a front width or side depth
    that is off by more than ``tolerance`` means the image model drew different
    proportions than the plan: regenerate, or fall back to the blueprint.
    """
    rdir = _ref_dir(run_id)
    views = {}
    issues = []
    for v in ("front", "side"):
        p = os.path.join(rdir, f"{v}.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                views[v] = json.load(fh)
    if not views:
        return {"ok": False, "issues": ["no references imported"], "views": {}}
    for v, m in views.items():
        for i in m.get("issues", []):
            issues.append(f"{v}: {i}")
        if abs(m["width_error"]) > tolerance and not any("off the plan" in i for i in m.get("issues", [])):
            issues.append(f"{v}: width error {m['width_error']:+.0%} exceeds {tolerance:.0%}")
    if "front" in views and "side" in views:
        a, b = views["front"]["width_error"], views["side"]["width_error"]
        if abs(a - b) > tolerance:
            issues.append(f"front and side disagree on proportions ({a:+.0%} vs {b:+.0%} against the plan)")
    plan = _load_plan(run_id)
    sugg = dict(plan["dimensions_m"])
    if "front" in views:
        sugg["width"] = views["front"]["width_m_at_plan_height"]
    if "side" in views:
        sugg["depth"] = views["side"]["width_m_at_plan_height"]
    return {"ok": not issues, "issues": issues,
            "views": {v: {"width_error": m["width_error"], "fill": m["fill"], "mask_png": m["mask_png"]}
                      for v, m in views.items()},
            "missing": [v for v in ("front", "side") if v not in views],
            "suggested_dimensions_m": sugg,
            "note": "with the user's own images, adopt suggested_dimensions_m in the plan and re-import"}


def _figure_stats(path, threshold=0.15, max_side=400):
    """Mask, figure count, box and colour statistics of a picture of the subject."""
    px, step, size = _load_rgba(path, max_side=max_side)
    raw, method = _image_mask(px, threshold, step)
    h, w = raw.shape
    comps = sorted(_components(raw), key=len, reverse=True)
    if not comps or len(comps[0]) < 0.002 * h * w:
        return {"found": False, "size_px": list(size)}, None, px
    big = len(comps[0])
    figures = sum(1 for c in comps if len(c) >= 0.25 * big)
    mask = np.zeros(h * w, dtype=bool)
    for c in comps:
        if len(c) >= 0.05 * big:
            mask[c] = True
    mask = _fill_small_holes(mask.reshape(h, w))
    x0, x1, y0, y1 = _bbox_mask(mask)
    crop = mask[y0:y1 + 1]
    rows = crop.sum(axis=1).astype(np.float64)  # bottom-up: band 0 is the bottom of the subject
    bands = np.array([b.sum() for b in np.array_split(rows, 10)])
    rgb = np.clip(px[:, :, :3][mask], 0, 1)
    hist = np.histogram(np.minimum((rgb * 4).astype(int), 3) @ np.array([16, 4, 1]), bins=64, range=(0, 64))[0]
    return {"found": True, "size_px": list(size), "figures": int(figures), "method": method,
            "aspect_w_over_h": _r((x1 - x0 + 1) / (y1 - y0 + 1), 3),
            "fill": _r(mask.sum() / ((x1 - x0 + 1) * (y1 - y0 + 1)), 3),
            "touches_border": bool(x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1),
            "height_bands_bottom_up": [_r(b, 3) for b in bands / max(bands.sum(), 1)],
            "mean_rgb": _vec(rgb.mean(axis=0))}, hist / max(hist.sum(), 1), px


def reference_vs_user(run_id, view_png, user_png, view="side", threshold=0.15):
    """Cheap check of a generated view against the user's own image, before reference_import.

    A numeric check cannot judge likeness across viewpoints (a 3/4 image against an
    orthographic side view), so this only catches what is measurable and leaves the
    likeness to the critic (GATE: reference) with the side-by-side sheet it saves.
    issues (ok false; regenerate with a correction): no subject found, the subject touches
    the border (cropped), or several figures (a turnaround sheet, extra views).
    warnings (advisory, pass them to the critic): palette_distance (0 = the same colours,
    1 = none shared; above 0.5 the colours differ), height_profile_distance (how the
    subject's mass is spread over its height, 0 to 1; above 0.3 the stacking differs, e.g.
    a shell sitting much lower or higher; view-dependent, so a hint only), and an aspect
    far outside what a view of the same subject can show.
    Saves <reference>/<view>_vs_user.png (user | generated, same height) and .json.
    """
    rdir = _ref_dir(run_id)
    user, uh, upx = _figure_stats(user_png, threshold)
    gen, gh, gpx = _figure_stats(view_png, threshold)
    issues, warnings = [], []
    if not gen.get("found"):
        issues.append("no subject found against the background of the generated view")
    if not user.get("found"):
        warnings.append("the user's image has no subject separable from its background: compare by eye only")
    if gen.get("found"):
        if gen["touches_border"]:
            issues.append("the subject touches the image border (cropped): regenerate with more margin")
        if gen["figures"] > 1:
            issues.append(f"{gen['figures']} figures in the generated image: it must show one single view")
    out = {"view": view, "user": user, "generated": gen}
    if gen.get("found") and user.get("found"):
        pal = 1.0 - float(np.minimum(uh, gh).sum())
        prof = 0.5 * float(np.abs(np.array(user["height_bands_bottom_up"]) - np.array(gen["height_bands_bottom_up"])).sum())
        out["palette_distance"], out["height_profile_distance"] = _r(pal, 3), _r(prof, 3)
        if pal > 0.5:
            warnings.append(f"colours differ from the user's image (palette distance {pal:.2f})")
        if prof > 0.3:
            warnings.append(f"the mass sits at other heights than in the user's image (profile distance {prof:.2f})")
        ratio = gen["aspect_w_over_h"] / user["aspect_w_over_h"]
        if not 1 / 3 <= ratio <= 3:
            warnings.append(f"aspect {gen['aspect_w_over_h']} against the user's {user['aspect_w_over_h']}: "
                            "a view of the same subject rarely differs that much")
    side = []
    for name, px in (("user", upx), ("generated", gpx)):
        h, w = px.shape[:2]
        H = 384
        W = max(1, int(round(w * H / h)))
        ys = np.minimum(((np.arange(H) + 0.5) * h / H).astype(int), h - 1)
        xs = np.minimum(((np.arange(W) + 0.5) * w / W).astype(int), w - 1)
        p = os.path.join(rdir, f"{view}_vs_user_{name}.png")
        _save_rgba(p, px[ys][:, xs])
        side.append(p)
    sheet = os.path.join(rdir, f"{view}_vs_user.png")
    _bf().contact_sheet(side, sheet, cols=2)
    for p in side:
        os.remove(p)
    out.update({"ok": not issues, "issues": issues, "warnings": warnings, "sheet": _p(sheet),
                "sheet_layout": "left: the user's image | right: the generated view",
                "critic_check": "likeness across viewpoints is not measurable here: the critic compares "
                                "the sheet (GATE: reference) before reference_import"})
    path = os.path.join(rdir, f"{view}_vs_user.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    out["json"] = _p(path)
    _write_journal(f"- reference_vs_user({view}) issues {len(issues)}, warnings {len(warnings)}")
    return out


def reference_clear(run_id, view):
    """Forget an imported reference for a view, so the blueprint becomes the target again."""
    rdir = _ref_dir(run_id)
    for suffix in (".json", "_mask.npy", "_mask.png"):
        p = os.path.join(rdir, f"{view}{suffix}")
        if os.path.exists(p):
            os.remove(p)
    ob = bpy.data.objects.get(f"BF_Reference_{view}")
    if ob is not None:
        bpy.data.objects.remove(ob, do_unlink=True)
    return {"cleared": view}


def remove_guides():
    """Remove blueprint curves, reference empties, guide cameras (BF_PlanCamera, BF_LikenessCam
    from bf.camera_match), the BF_Guides collection and the blockout reference that part_split
    kept in BF_Blockout_Ref (end of the modeling stage, and after the final likeness check)."""
    removed = []
    for ob in list(bpy.data.objects):
        if ob.get(GUIDE_TAG):
            data = ob.data
            removed.append(ob.name)
            bpy.data.objects.remove(ob, do_unlink=True)
            if isinstance(data, bpy.types.Curve) and data.users == 0:
                bpy.data.curves.remove(data)
            elif isinstance(data, bpy.types.Image) and data.users == 0:
                bpy.data.images.remove(data)
            elif isinstance(data, bpy.types.Mesh) and data.users == 0:
                bpy.data.meshes.remove(data)  # the blockout reference that part_split kept
            elif isinstance(data, bpy.types.Camera) and data.users == 0:
                bpy.data.cameras.remove(data)
    coll = bpy.data.collections.get(GUIDES)
    if coll is not None and not coll.objects:
        bpy.data.collections.remove(coll)
    ref = bpy.data.collections.get(REF_COLLECTION)
    if ref is not None and not ref.objects:
        bpy.data.collections.remove(ref)
    return {"removed": removed}


# --------------------------------------------------------------------------
# silhouette matching (the blockout gate and the review)
# --------------------------------------------------------------------------

def silhouette_match(run_id, names, label="match", views=("front", "side"), res=320):
    """Compare the model's exact silhouette with the target (reference, else blueprint) per view.

    iou: in metres, so position and scale count. shape_iou: both silhouettes
    scaled to the same height, so only the shape counts. mirrored_shape_iou:
    the same with the target mirrored; much higher than shape_iou means the
    reference faces the wrong way (re-import with flip=True).
    Saves a diff image per view: grey = both, red = only the model, blue = only the target.
    """
    plan = _load_plan(run_id)
    bf = _bf()
    objs = bf._objects(names)
    pmn, pmx = _plan_bbox(plan)
    out = {}
    rdir = bf.run_dir(run_id, "review")
    for v in views:
        tris = _mesh_tris_2d(objs, v)
        if len(tris) == 0:
            out[v] = {"error": "no geometry"}
            continue
        h0, h1, v0, v1 = _project_extent(v, pmn, pmx)
        h0 = min(h0, float(tris[:, :, 0].min()))
        h1 = max(h1, float(tris[:, :, 0].max()))
        v0 = min(v0, float(tris[:, :, 1].min()))
        v1 = max(v1, float(tris[:, :, 1].max()))
        g = _Grid(h0, h1, v0, v1, res=res)
        model = _raster_tris(tris, g)
        target, source = _target_mask(run_id, plan, v, g)
        if target is None:
            out[v] = {"error": f"no target for {v}"}
            continue
        iou = _iou(model, target)
        s_iou = _shape_iou(model, target)
        m_iou = _shape_iou(model, target[:, ::-1])
        mb, tb = _bbox_mask(model), _bbox_mask(target)
        def ext(bb):
            return [round((bb[1] - bb[0] + 1) * g.px, 4), round((bb[3] - bb[2] + 1) * g.px, 4)] if bb else None
        diff = os.path.join(rdir, f"{label}_{v}.png")
        _save_mask_png(diff, [(model & target, (0.55, 0.55, 0.55)), (model & ~target, (0.85, 0.1, 0.1)),
                              (target & ~model, (0.15, 0.35, 0.95))])
        rec = {"source": source, "iou": round(iou, 3), "shape_iou": round(s_iou, 3),
               "mirrored_shape_iou": round(m_iou, 3), "model_extent_m": ext(mb), "target_extent_m": ext(tb),
               "only_model_pct": round(float((model & ~target).sum() / max(target.sum(), 1) * 100), 1),
               "only_target_pct": round(float((target & ~model).sum() / max(target.sum(), 1) * 100), 1),
               "diff_png": _p(diff)}
        if m_iou > s_iou + 0.05:
            rec["warning"] = "target matches better mirrored: the reference likely faces the wrong way"
        out[v] = rec
    path = os.path.join(rdir, f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    _write_journal(f"- silhouette_match({label}): " + ", ".join(
        f"{v} iou {r.get('iou')} shape {r.get('shape_iou')}" for v, r in out.items()))
    return {"views": out, "json": _p(path)}


# --------------------------------------------------------------------------
# part match: are the planned parts there, in the right number, place and size?
# --------------------------------------------------------------------------

def _part_geometry(objs, part):
    """World-space vertices and connected pieces of one part: its vertex group, else objects named after it."""
    dg = bpy.context.evaluated_depsgraph_get()
    pts, pieces = [], 0
    for ob in objs:
        vg = ob.vertex_groups.get(part)
        coll = bpy.data.collections.get(part)
        by_name = (ob.name == part or ob.name.endswith("_" + part) or ob.name.startswith(part + "_")
                   or (coll is not None and ob.name in coll.all_objects))
        if vg is None and not by_name:
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            bm = bmesh.new()
            bm.from_mesh(me)
        finally:
            ev.to_mesh_clear()
        bm.transform(ev.matrix_world)
        dl = bm.verts.layers.deform.active
        if vg is not None and dl is not None:
            keep = {v.index for v in bm.verts if v[dl].get(vg.index, 0.0) >= 0.5}
        elif by_name:
            keep = {v.index for v in bm.verts}
        else:
            keep = set()
        if keep:
            # Count pieces over vertices that belong to this part only: joint vertices shared with
            # another part (where a leg meets the seat) must not glue separate instances together.
            others = {g.index for g in ob.vertex_groups if g.name != part and g.name != ob.name}
            bm.verts.ensure_lookup_table()
            if vg is not None and dl is not None and others:
                own = {i for i in keep
                       if not any(bm.verts[i][dl].get(o, 0.0) >= 0.5 for o in others)}
            else:
                own = set(keep)
            if not own:
                own = set(keep)
            seen = set()
            for v0 in own:
                if v0 in seen:
                    continue
                pieces += 1
                stack = [v0]
                seen.add(v0)
                while stack:
                    vi = stack.pop()
                    for e in bm.verts[vi].link_edges:
                        o = e.other_vert(bm.verts[vi]).index
                        if o in own and o not in seen:
                            seen.add(o)
                            stack.append(o)
            pts += [v.co.copy() for v in bm.verts if v.index in keep]
        bm.free()
    return pts, pieces


def part_match(run_id, names, label="parts", size_tol=0.15, unit=None):
    """Compare every planned part with the model: present, count, position and size per axis.

    unit: only the parts of this plan unit (see units()). Pass it when ``names`` is one unit
    object after part_split; otherwise every other unit's parts are reported as missing.

    status per part: ok | missing | count | size | offset. size: an axis is more than size_tol
    off the planned size. offset: the centre is more than size_tol x the part's largest planned
    size away. Parts the plan does not list are reported as unplanned (informational).
    Saves <review_dir>/<label>.json.
    """
    plan = _load_plan(run_id)
    bf = _bf()
    objs = bf._objects(names)
    rows, issues = [], 0
    planned = set()
    only = None
    if unit is not None:
        only = next((u["parts"] for u in _plan_units(plan) if u["unit"] == unit), None)
        if only is None:
            raise ValueError(f"plan has no unit '{unit}'")
    for p in plan["parts"]:
        planned.add(p["name"])
        if only is not None and p["name"] not in only:
            continue
        bb = p.get("bbox_m")
        if not bb:
            continue
        want_mn, want_mx = Vector(bb[0]), Vector(bb[1])
        want_size = want_mx - want_mn
        want_c = (want_mn + want_mx) / 2
        pts, pieces = _part_geometry(objs, p["name"])
        row = {"part": p["name"], "planned_size_m": _vec(want_size), "planned_center_m": _vec(want_c),
               "count_planned": p.get("count", 1)}
        if not pts:
            row["status"] = "missing"
            rows.append(row)
            issues += 1
            continue
        mn = Vector((min(v.x for v in pts), min(v.y for v in pts), min(v.z for v in pts)))
        mx = Vector((max(v.x for v in pts), max(v.y for v in pts), max(v.z for v in pts)))
        size, c = mx - mn, (mn + mx) / 2
        ratios = [round(size[k] / want_size[k], 3) if want_size[k] > 1e-6 else None for k in range(3)]
        off = (c - want_c).length
        row.update({"size_m": _vec(size), "center_m": _vec(c), "size_ratio_xyz": ratios,
                    "center_offset_m": round(off, 4), "count_found": pieces})
        problems = []
        if (p.get("count", 1) != pieces and p.get("count_check", True)
                and p.get("kind") not in ("scatter", "vegetation", "terrain", "rock")):
            problems.append("count")  # scattered elements are counted as instances by scene_checks
        if any(r is not None and abs(r - 1) > size_tol for r in ratios):
            problems.append("size")
        if off > size_tol * max(want_size):
            problems.append("offset")
        row["status"] = ",".join(problems) or "ok"
        issues += bool(problems)
        rows.append(row)
    unplanned = sorted({g.name for ob in objs for g in ob.vertex_groups} - planned - {ob.name for ob in objs})
    out = {"parts": rows, "issues": issues, "unplanned_parts": unplanned,
           "allow_floating": [p["name"] for p in plan["parts"] if p.get("floating")]}
    path = os.path.join(bf.run_dir(run_id, "review"), f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    out["json"] = _p(path)
    _write_journal(f"- part_match({label}): {issues} part issue(s) of {len(rows)}")
    return out


def proportions(run_id, names, parts=None, label="proportions"):
    """Planned and modelled size of each part as a fraction of the planned height, for the critic.

    Both are divided by the PLANNED height (models are built at real size), so one wrong part
    never shifts the others' numbers; the text also states both subject heights, so an overall
    scale error still shows. parts: default the parts named in the plan's identity_traits.
    Returns rows and ``text``, a few lines to paste into the critic's prompt.
    """
    plan = _load_plan(run_id)
    if parts is None:
        parts = sorted({p for ps in plan.get("identity_traits", {}).values() for p in ps})
    pm = part_match(run_id, names, label=f"{label}_parts")
    by_part = {r["part"]: r for r in pm["parts"]}
    want_h = plan["dimensions_m"]["height"]
    _, _, mn, mx = _bf()._world_bbox(_bf()._objects(names))
    have_h = (mx - mn).z or want_h
    rows, lines = [], []
    for name in parts:
        r = by_part.get(name)
        if r is None:
            continue
        row = {"part": name, "planned_frac_xyz": [round(v / want_h, 3) for v in r["planned_size_m"]]}
        if "size_m" in r:
            row["model_frac_xyz"] = [round(v / want_h, 3) for v in r["size_m"]]
        rows.append(row)
        model = (" ".join(f"{a}={v}" for a, v in zip("xyz", row["model_frac_xyz"]))
                 if "model_frac_xyz" in row else "missing")
        lines.append(f"- {name}: planned " + " ".join(f"{a}={v}" for a, v in zip("xyz", row["planned_frac_xyz"]))
                     + f"; model {model}")
    text = (f"PROPORTIONS (part size as a fraction of the planned height {want_h} m; the model is "
            f"{round(have_h, 3)} m tall. 'planned' is the modeler's plan, estimated from the references or "
            f"blueprint, not a measurement of them; x = width, y = depth, z = height):\n" + "\n".join(lines))
    return {"parts": rows, "text": text, "subject_height_m": {"planned": want_h, "model": round(have_h, 4)}}


def geometry_checks(run_id, names, label="geo", unit=None):
    """part_match plus connectivity in one call, compact: what a gate or review needs.

    unit: check only that plan unit's parts (one unit object after part_split).
    """
    pm = part_match(run_id, names, label=f"{label}_parts", unit=unit)
    plan = _load_plan(run_id)
    conn = _bf().connectivity_report(names, allow_floating=[p["name"] for p in plan["parts"] if p.get("floating")])
    bad_parts = [{k: r[k] for k in r if k in ("part", "status", "size_ratio_xyz", "center_offset_m",
                                                  "count_found", "count_planned")}
                 for r in pm["parts"] if r["status"] != "ok"]
    return {"part_issues": bad_parts, "unplanned_parts": pm["unplanned_parts"], "parts_json": pm["json"],
            "floating": [f for f in conn.get("floating", []) if not f["allowed"]],
            "grounded": conn.get("grounded"), "pieces": conn.get("pieces")}


# --------------------------------------------------------------------------
# per-part refinement: split the blockout into units, keep each unit's work
# isolated, then assemble the units back into one asset
# --------------------------------------------------------------------------

def _plan_units(plan):
    """Units in plan order: [{"unit", "parts", "assembly", "bbox_m", "symmetric", "deforms", "tris"}]
    (see units())."""
    out, by = [], {}
    for p in plan.get("parts", []):
        if "name" not in p:
            continue
        u = p.get("unit") or p["name"]
        if not isinstance(u, str):
            u = p["name"]  # save_plan reports the bad value
        rec = by.get(u)
        if rec is None:
            rec = by[u] = {"unit": u, "parts": [], "assembly": "rigid", "bbox_m": None, "symmetric": True,
                           "deforms": False, "tris": None}
            out.append(rec)
        rec["parts"].append(p["name"])
        if _whole(p.get("tris")):
            rec["tris"] = (rec["tris"] or 0) + p["tris"]
        if p.get("deforms"):
            rec["deforms"] = True
        if p.get("assembly", "join") != "rigid":
            rec["assembly"] = "join"
        if p.get("symmetric") is False:
            rec["symmetric"] = False
        bb = p.get("bbox_m")
        if bb:
            if rec["bbox_m"] is None:
                rec["bbox_m"] = [list(bb[0]), list(bb[1])]
            else:
                rec["bbox_m"] = [[min(rec["bbox_m"][0][k], bb[0][k]) for k in range(3)],
                                 [max(rec["bbox_m"][1][k], bb[1][k]) for k in range(3)]]
    for rec in out:  # symmetric about X = 0 unless a part says otherwise or the box is off-centre
        bb = rec["bbox_m"]
        if rec["symmetric"] and bb:
            w = bb[1][0] - bb[0][0]
            rec["symmetric"] = w > 0 and abs(bb[0][0] + bb[1][0]) <= 0.05 * w
        elif not bb:
            rec["symmetric"] = False
    return out


def symmetry(run_id, names, axis="X", tol_mm=0.5, label="symmetry"):
    """How far each object is from its own mirror image across world axis = 0.

    For every vertex, the distance from its mirrored position to the nearest vertex. Returns
    per object mean_mm, p95_mm and max_mm, and ok (p95 within tol_mm for every object); saves
    <review_dir>/<label>.json. A unit modelled as +X with a live Mirror scores 0. Run it on the
    unit object in a part gate when units() marks the unit symmetric.
    """
    from mathutils import kdtree
    k = "XYZ".index(axis.upper())
    bf = _bf()
    rows, ok = [], True
    for ob in bf._objects(names):
        if ob.type != 'MESH' or not len(ob.data.vertices):
            continue
        mw = ob.matrix_world
        pts = [mw @ v.co for v in ob.data.vertices]
        kd = kdtree.KDTree(len(pts))
        for i, q in enumerate(pts):
            kd.insert(q, i)
        kd.balance()
        d = []
        for q in pts:
            m = q.copy()
            m[k] = -m[k]
            d.append(kd.find(m)[2])
        d.sort()
        row = {"object": ob.name, "verts": len(d), "mean_mm": round(1000 * sum(d) / len(d), 3),
               "p95_mm": round(1000 * d[int(0.95 * (len(d) - 1))], 3), "max_mm": round(1000 * d[-1], 3)}
        row["ok"] = row["p95_mm"] <= tol_mm
        ok = ok and row["ok"]
        rows.append(row)
    out = {"ok": ok, "axis": axis.upper(), "tol_mm": tol_mm, "objects": rows}
    path = os.path.join(bf.run_dir(run_id, "review"), f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    out["json"] = bf._p(path)
    return out


# --------------------------------------------------------------------------
# deformation: can the parts the motion plan moves actually deform?
# --------------------------------------------------------------------------

def _part_holders(objs, part, dg):
    """[(object, world bmesh with normals)] of the objects that hold ``part``: its vertex group
    with weight, else objects named after it (as _part_geometry; a group that selects nothing,
    say after a voxel remesh dropped the weights, falls back to the name). Caller frees."""
    out = []
    for ob in objs:
        if ob.type != 'MESH':
            continue
        vg = ob.vertex_groups.get(part)
        coll = bpy.data.collections.get(part)
        by_name = (ob.name == part or ob.name.endswith("_" + part) or ob.name.startswith(part + "_")
                   or (coll is not None and ob.name in coll.all_objects))
        if vg is None and not by_name:
            continue
        bm = _world_bm(ob, dg)
        bm.normal_update()
        dl = bm.verts.layers.deform.active
        held = by_name or (dl is not None and any(v[dl].get(vg.index, 0.0) >= 0.5 for v in bm.verts))
        if held and len(bm.verts):
            out.append((ob, bm))
        else:
            bm.free()
    return out


def _seam_verts(bm):
    """Indices of the assembly seam vertices (assemble() marks them in ``bf_seam``); empty
    before assembly."""
    layer = bm.verts.layers.int.get(SEAM_ATTR)
    return set() if layer is None else {v.index for v in bm.verts if v[layer]}


def _edge_loop(e, limit):
    """The edge loop through ``e``: (edges, verts in order, closed).

    Walks through 4-valent manifold vertices, taking the edge that shares no face with the
    edge it came in on, in both directions until it closes or stops at a pole or boundary.
    """
    def step(edge, v):
        if v.is_boundary or len(v.link_edges) != 4:
            return None
        fs = set(edge.link_faces)
        nxt = [x for x in v.link_edges if x is not edge and not fs.intersection(x.link_faces)]
        return nxt[0] if len(nxt) == 1 else None

    v0, v1 = e.verts
    edges, verts, cur, v = [e], [v0], e, v1
    while len(edges) <= limit:
        if v is v0:
            return edges, verts, True
        verts.append(v)
        cur = step(cur, v)
        if cur is None or cur is e:
            break
        edges.append(cur)
        v = cur.other_vert(v)
    cur, v = e, v0  # open: walk the other way too, so every edge of it is seen once
    while len(edges) <= limit:
        cur = step(cur, v)
        if cur is None or cur is e:
            break
        edges.append(cur)
        v = cur.other_vert(v)
    return edges, verts, False


def _region_loops(holders, center, axis, radius, inner, seams):
    """Loops, poles and edge alignment in the annulus inner..radius around ``center`` (projected
    on the plane perpendicular to ``axis``), over the surface that faces along ``axis``."""
    u = axis.orthogonal().normalized()
    w = axis.cross(u)
    lo, hi = math.sin(math.radians(15)), math.cos(math.radians(15))
    loops = poles = zone_n = aligned = edges_n = seam_n = 0
    pole_at = []
    for ob, bm in holders:
        zone = {}
        for v in bm.verts:
            d = v.co - center
            x, y = d.dot(u), d.dot(w)
            r = math.hypot(x, y)
            # facing along the axis (within ~96 deg): the face, not the back of the head
            if inner <= r <= radius and v.link_faces and v.normal.dot(axis) > -0.1:
                zone[v.index] = math.atan2(y, x)
        zone_n += len(zone)
        seam_n += len(set(zone) & seams.get(ob.name, set()))
        bm.verts.ensure_lookup_table()
        for i in zone:
            v = bm.verts[i]
            if len(v.link_edges) != (3 if v.is_boundary else 4):
                poles += 1
                if len(pole_at) < 10:
                    pole_at.append(_vec(v.co))
        seen = set()
        for e in bm.edges:
            a, b = e.verts
            if a.index not in zone or b.index not in zone:
                continue
            d = b.co - a.co
            dp = d - axis * d.dot(axis)
            mid = (a.co + b.co) / 2 - center
            rad = mid - axis * mid.dot(axis)
            if dp.length > 1e-9 and rad.length > 1e-9:
                edges_n += 1
                c = abs(dp.normalized().dot(rad.normalized()))
                aligned += c >= hi or c <= lo
            if e.index in seen:
                continue
            le, lv, closed = _edge_loop(e, len(bm.edges))
            seen.update(x.index for x in le)
            if not closed or any(v.index not in zone for v in lv):
                continue
            ang = [zone[v.index] for v in lv]
            turn = sum((ang[(k + 1) % len(ang)] - ang[k] + math.pi) % (2 * math.pi) - math.pi
                       for k in range(len(ang)))
            if round(abs(turn) / (2 * math.pi)) == 1:
                loops += 1
    return {"concentric_loops": loops, "poles_in_zone": poles, "pole_examples": pole_at,
            "zone_verts": zone_n, "seam_verts_in_zone": seam_n,
            "alignment": round(aligned / edges_n, 3) if edges_n else None}


def _part_axis(plan, p, reg):
    """Main axis (base -> tip), length, base point and half extent across the axis of a part,
    from its bbox_m: the longest box axis, pointing away from the asset centre
    (deform_region.axis overrides the direction)."""
    mn, mx = Vector(p["bbox_m"][0]), Vector(p["bbox_m"][1])
    size = mx - mn
    c = (mn + mx) / 2
    if reg.get("axis"):
        axis = Vector(reg["axis"]).normalized()
    else:
        k = max(range(3), key=lambda i: size[i])
        axis = Vector([1.0 if i == k else 0.0 for i in range(3)])
        amn, amx = _plan_bbox(plan)
        if (c - (amn + amx) / 2).dot(axis) < 0:
            axis = -axis
    corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
    t = [(q - c).dot(axis) for q in corners]
    perp = max(((q - c) - axis * (q - c).dot(axis)).length for q in corners)
    return axis, max(t) - min(t), c + axis * min(t), perp


def _face_region(p, reg, facing):
    """center, axis, radius, inner_radius of a face-type deform zone, with the defaults."""
    bb = p.get("bbox_m")
    axis = Vector(reg["axis"]).normalized() if reg.get("axis") else facing
    center = Vector(reg["center"]) if reg.get("center") else (Vector(bb[0]) + Vector(bb[1])) / 2
    if reg.get("radius"):
        radius = reg["radius"]
    else:
        mn, mx = Vector(bb[0]), Vector(bb[1])
        u = axis.orthogonal().normalized()
        w = axis.cross(u)
        corners = [Vector((x, y, z)) for x in (mn.x, mx.x) for y in (mn.y, mx.y) for z in (mn.z, mx.z)]
        radius = 0.5 * max(max(q.dot(d) for q in corners) - min(q.dot(d) for q in corners) for d in (u, w))
    return center, axis, radius, reg.get("inner_radius", 0.25 * radius)


def deform_check(run_id, names, unit=None, label="deform", max_poles=0):
    """Can the parts the plan deforms (parts[].deforms, derived from the motion plan) deform?

    One row per part and check kind; unit: only that plan unit's parts (one unit object after
    part_split). kind per deform:
    * "face" (smile, open, blink, squash, other): the annulus around the part's deform_region
      (default: centre = bbox_m centre, axis = the plan's facing (-Y), radius = half the
      largest bbox extent across the axis, inner_radius = 0.25 x radius: the opening itself,
      where poles are allowed). Only the surface facing along the axis counts, so the back of a
      head never adds loops. concentric_loops: closed quad edge loops (walked through 4-valent
      vertices, opposite edge) that lie entirely in the annulus and wind exactly once around
      the centre. poles_in_zone: zone vertices of valence other than 4 (3 on a boundary).
      alignment: share of zone edges within 15 deg of tangential or radial (information).
      ok: concentric_loops >= 2 (3 recommended) and poles_in_zone <= max_poles.
    * "joint" (bend, twist): a joint across the part near its base. Main axis = the longest
      bbox_m axis, pointing away from the asset centre (a tail points back, a neck up);
      head = base + 0.25 x length (deform_region.center overrides), reach = 0.15 x length, so
      the band covers 0.1 to 0.4 of the length and stays off the cap or the body junction,
      where poles are normal; radius = 1.5 x the half extent across the axis. Checked with
      bf.topology_report(joints=[...]): ok with >= 2 rings and no pole in the band's core.
    * "stretch": evenly spaced rings along the part: the same with head at mid-length and
      reach 0.4 x length (0.1 to 0.9 of the length); ok with >= 4 rings and no core pole.
    Joint and stretch rows carry ``joint`` in the format topology_report takes, so a reviewer
    can rerun it. Both read the base mesh (topology_report); face rows the evaluated mesh.
    seam_verts_in_zone: assembly seam vertices (assemble() marks them in the ``bf_seam``
    attribute) inside the zone; a deforming region should not sit on a seam (warning).
    animation_ready false (see animation_ready()): informational only, ok stays true and the
    failures are listed under ``notes``. status per row: ok | fail | missing (no geometry).
    Returns {ok, animation_ready, parts, warnings, notes, json}; saves <review_dir>/<label>.json.
    """
    plan = _load_plan(run_id)
    bf = _bf()
    objs = bf._objects(names)
    ready = animation_ready(plan)
    warnings = []
    try:
        facing = _axis_vec(plan.get("facing", "-Y"))
        if facing.length < 1e-9:
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        facing = Vector((0, -1, 0))
        warnings.append(f"plan facing {plan.get('facing')!r} is not an axis: using -Y")
    only = None
    if unit is not None:
        only = next((u["parts"] for u in _plan_units(plan) if u["unit"] == unit), None)
        if only is None:
            raise ValueError(f"plan has no unit '{unit}'")
    dg = bpy.context.evaluated_depsgraph_get()
    rows = []
    for p in plan["parts"]:
        kinds_of = p.get("deforms") or []
        if not kinds_of or (only is not None and p["name"] not in only):
            continue
        kinds = [k for k, hit in (("face", any(k not in JOINT_DEFORMS and k != "stretch" for k in kinds_of)),
                                  ("joint", any(k in JOINT_DEFORMS for k in kinds_of)),
                                  ("stretch", "stretch" in kinds_of)) if hit]
        reg = p.get("deform_region") or {}
        holders = _part_holders(objs, p["name"], dg)
        try:
            seams = {ob.name: _seam_verts(bm) for ob, bm in holders}
            for kind in kinds:
                row = {"part": p["name"], "deforms": kinds_of, "kind": kind}
                rows.append(row)
                if not holders:
                    row.update(status="missing", ok=False, why="no geometry for this part in the given objects")
                    continue
                if not p.get("bbox_m") and (kind != "face" or not (reg.get("center") and reg.get("radius"))):
                    row.update(status="fail", ok=False, why="no bbox_m or deform_region to place the zone")
                    continue
                why = []
                if kind == "face":
                    center, axis, radius, inner = _face_region(p, reg, facing)
                    m = _region_loops(holders, center, axis, radius, inner, seams)
                    row.update(m)
                    row["region"] = {"center": _vec(center), "axis": _vec(axis), "radius": _r(radius),
                                     "inner_radius": _r(inner)}
                    if m["zone_verts"] == 0:
                        why.append("no vertices in the zone: check deform_region against the mesh")
                    if m["concentric_loops"] < 2:
                        why.append(f"{m['concentric_loops']} closed loop(s) around the opening, needs 2 "
                                   "(3 recommended)")
                    if m["poles_in_zone"] > max_poles:
                        why.append(f"{m['poles_in_zone']} pole(s) in the loop zone (allowed {max_poles})")
                    if not why and m["concentric_loops"] == 2:
                        warnings.append(f"{p['name']}: 2 loops around the opening pass; 3 deform better")
                else:
                    if p.get("count", 1) > 1:
                        warnings.append(f"{p['name']} ({kind}): count {p['count']}, so its bbox_m spans every "
                                        "instance and the derived joint misses them; plan one part per instance")
                    axis, length, base, perp = _part_axis(plan, p, reg)
                    if kind == "joint":
                        head = Vector(reg["center"]) if reg.get("center") else base + axis * (0.25 * length)
                        reach, need = 0.15 * length, 2
                    else:
                        head, reach, need = base + axis * (0.5 * length), 0.4 * length, 4
                    joint = {"name": p["name"], "head": _vec(head), "axis": _vec(axis), "reach": _r(reach),
                             "radius": _r(reg.get("radius") or 1.5 * perp)}
                    best = None
                    for r in bf.topology_report([ob.name for ob, _ in holders], joints=[joint]):
                        j = r["joints"][0]
                        if best is None or j["band_verts"] > best["band_verts"]:
                            best = j
                    seam_n = 0
                    for ob, bm in holders:
                        bm.verts.ensure_lookup_table()
                        for i in seams[ob.name]:
                            d = bm.verts[i].co - head
                            t = d.dot(axis)
                            seam_n += abs(t) <= reach and (d - axis * t).length <= joint["radius"]
                    row.update({"rings": best["rings"], "rings_needed": need, "band_verts": best["band_verts"],
                                "poles_in_core": best["poles_in_bend_zone"],
                                "poles_at_zone_edge": best["poles_at_zone_edge"],
                                "seam_verts_in_zone": seam_n, "joint": joint})
                    across = "bend" if kind == "joint" else "length"
                    if best["rings"] < need:
                        why.append(f"{best['rings']} edge ring(s) across the {across}, needs {need}")
                    if best["poles_in_bend_zone"]:
                        why.append(f"{best['poles_in_bend_zone']} pole(s) in the core of the zone")
                if row.get("seam_verts_in_zone"):
                    warnings.append(f"{p['name']} ({kind}): {row['seam_verts_in_zone']} assembly seam vertices "
                                    "in the deform zone; a deforming region should not sit on a seam")
                row.update(ok=not why, status="fail" if why else "ok", why="; ".join(why) or "ok")
        finally:
            for _, bm in holders:
                bm.free()
    failing = [r for r in rows if not r["ok"]]
    notes = [] if ready else [f"{r['part']} ({r['kind']}): {r['why']}" for r in failing]
    if not rows:
        notes.append("no part in scope lists deforms (check the plan's motion section)")
    out = {"ok": not failing or not ready, "animation_ready": ready, "parts": rows,
           "warnings": warnings, "notes": notes}
    path = os.path.join(bf.run_dir(run_id, "review"), f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    out["json"] = bf._p(path)
    _write_journal(f"- deform_check({label}): {len(failing)} of {len(rows)} failing"
                   + ("" if ready else " (informational: not animation_ready)"))
    return out


# --------------------------------------------------------------------------
# triangle budget: what the engine will count, per part, against the plan
# --------------------------------------------------------------------------

BUDGET_TOL = 0.10  # tri_budget: a part may run 10% over its planned tris before it fails


def tri_budget(run_id, names, unit=None, label="tris"):
    """Count triangles as a game engine does (a quad is 2, an n-gon n - 2) per part and per
    object, on the EVALUATED mesh (live modifiers count: a Subdivision at level 2 is 16x), and
    compare them with the plan's ``tris`` per part and ``budget_tris`` for the whole.

    Part of a face: the planned part whose vertex group (weight >= 0.5, on the evaluated mesh)
    holds the most of the face's vertices, as part_split() assigns faces, so a face on a joint
    counts once. Ties go to the larger summed weight over the face's vertices (a Subdivision
    interpolates weights, so near a joint the vertices sit in both groups), then to the part
    listed first in the plan. A face with no vertex in any
    planned group counts as ``unassigned``. An object without planned groups but named after a
    part (as part_match matches names: a rigid ``Asset_helmet``) counts whole for that part.
    So the parts' tris plus unassigned (plus ``outside_unit``) add up to the objects' total.
    unit: report only that plan unit's parts (one unit object after part_split); faces of
    other planned parts then count as ``outside_unit``, and ``unit_tris`` (total minus
    outside_unit: the unit's parts plus unassigned, such as seam caps) is compared with the
    unit's planned tris (``unit_planned``, x 1.10) instead of the total with budget_tris.

    ok per part: tris <= planned x 1.10 (BUDGET_TOL: up to 10% over is redistribution, more is
    a fail); a part without planned tris is not judged. The total fails when it is over
    budget_tris (no tolerance: the budget is the brief's number), or for a unit over its
    planned sum x 1.10. Unassigned faces are a warning: tris nobody planned for.
    A plan without budget_tris reports the counts only: ok is true and a note says why.
    Returns {ok, total, budget, parts: [{part, tris, planned, ratio, ok}], objects:
    [{object, tris}], unassigned, outside_unit, unit_tris, unit_planned, total_ok, warnings,
    notes, json}; saves <review_dir>/<label>.json. A part row over its share also has ``why``.
    """
    plan = _load_plan(run_id)
    bf = _bf()
    objs = [ob for ob in bf._objects(names) if ob.type == 'MESH']
    order = [p["name"] for p in plan.get("parts", []) if "name" in p]
    rank = {n: i for i, n in enumerate(order)}
    planned = {p["name"]: p["tris"] for p in plan.get("parts", []) if "name" in p and _whole(p.get("tris"))}
    only = None
    if unit is not None:
        only = next((u["parts"] for u in _plan_units(plan) if u["unit"] == unit), None)
        if only is None:
            raise ValueError(f"plan has no unit '{unit}'")
    budget = plan.get("budget_tris") if _whole(plan.get("budget_tris")) else None
    dg = bpy.context.evaluated_depsgraph_get()
    counts = {n: 0 for n in order}
    obj_rows, unassigned = [], 0
    for ob in objs:
        bm = bmesh.new()
        bm.from_object(ob, dg)  # evaluated, vertex group weights kept
        try:
            gi = {g.index: g.name for g in ob.vertex_groups if g.name in rank}
            dl = bm.verts.layers.deform.active
            whole = None if gi and dl is not None else _named_part(ob, order)
            n_ob = 0
            for f in bm.faces:
                t = len(f.verts) - 2
                n_ob += t
                if whole is not None:
                    counts[whole] += t
                    continue
                if not gi or dl is None:
                    unassigned += t
                    continue
                held, wsum = {}, {}
                for v in f.verts:
                    for k, w in v[dl].items():
                        if k in gi:
                            wsum[gi[k]] = wsum.get(gi[k], 0.0) + w
                            if w >= 0.5:
                                held[gi[k]] = held.get(gi[k], 0) + 1
                if not held:
                    unassigned += t
                    continue
                part = min(held, key=lambda n: (-held[n], -wsum[n], rank[n]))
                counts[part] += t
        finally:
            bm.free()
        obj_rows.append({"object": ob.name, "tris": n_ob})
    total = sum(r["tris"] for r in obj_rows)
    warnings, notes, rows = [], [], []
    judged = budget is not None
    for n in order:
        if only is not None and n not in only:
            continue
        want = planned.get(n)
        row = {"part": n, "tris": counts[n], "planned": want,
               "ratio": round(counts[n] / want, 3) if want else None}
        over = want is not None and counts[n] > want * (1 + BUDGET_TOL)
        row["ok"] = not (over and judged)
        if over:
            row["why"] = (f"{counts[n]} tris, {row['ratio']}x the planned {want} "
                          f"(more than {int(100 * BUDGET_TOL)}% over)")
            if not judged:
                notes.append(f"{n}: {row['why']}")
        rows.append(row)
    outside, unit_tris, cap = 0, None, budget
    if only is not None:
        outside = sum(c for n, c in counts.items() if n not in only)
        unit_tris = total - outside  # the unit's parts plus unassigned (seam caps, overlap ring)
        cap = sum(planned[n] for n in only if n in planned) or None
        total_ok = not judged or cap is None or unit_tris <= cap * (1 + BUDGET_TOL)
    else:
        total_ok = not judged or total <= budget
    if unassigned:
        warnings.append(f"{unassigned} tris in no planned part (unassigned): assign them a part, "
                        "or plan for them")
    if not judged:
        notes.insert(0, "the plan has no budget_tris: counts only, nothing is judged")
    elif not total_ok:
        warnings.append(f"unit {unit}: {unit_tris} tris, over its planned {cap} by more than "
                        f"{int(100 * BUDGET_TOL)}%" if only is not None
                        else f"total {total} tris over budget_tris {budget}")
    out = {"ok": all(r["ok"] for r in rows) and total_ok, "total": total, "budget": budget,
           "unit": unit, "unit_tris": unit_tris, "unit_planned": cap if only is not None else None,
           "total_ok": total_ok, "tolerance": BUDGET_TOL, "parts": rows, "objects": obj_rows,
           "unassigned": unassigned, "outside_unit": outside, "warnings": warnings, "notes": notes}
    path = os.path.join(bf.run_dir(run_id, "review"), f"{label}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    out["json"] = bf._p(path)
    failing = [r["part"] for r in rows if not r["ok"]]
    _write_journal(f"- tri_budget({label}): {total} tris" + (f" of {cap}" if cap else "")
                   + (f", over: {', '.join(failing)}" if failing else "")
                   + ("" if total_ok else ", total over budget"))
    return out


def units(run_id):
    """The plan's refinement units, in plan order.

    A unit is what one modeler agent refines on its own after the blockout gate: the parts
    whose ``unit`` names it. Without ``unit`` every part is its own unit; a mirrored pair
    (eye.L / eye.R) or parts that must be shaped together share one.
    Returns [{"unit", "parts", "assembly", "bbox_m", "symmetric", "deforms", "tris"}]. symmetric: the unit's box is
    centred on X = 0 (within 5% of its width) and no part sets ``symmetric: false`` (a spiral
    shell, a sword on one hip); such a unit is modelled as +X with a live Mirror and gated
    with symmetry(). assembly is "rigid" only when every
    part of the unit is rigid (save_plan refuses a unit that mixes join and rigid parts);
    bbox_m is the union of the parts' bbox_m, None when no part has one (boolean cut-outs).
    deforms: a part of the unit lists ``deforms``; gate the unit with deform_check().
    tris: the sum of the unit's parts' planned ``tris`` (parts without one add nothing), None
    when no part has one; gate the unit with tri_budget().
    """
    return _plan_units(_load_plan(run_id))


def _asset_name(plan, asset=None, fallback=None):
    """The asset name: given, else the plan subject in TitleCase ("toy robot" -> "ToyRobot")."""
    if asset:
        return asset
    words = [w for w in re.split(r"[^0-9A-Za-z]+", str(plan.get("subject") or "")) if w]
    return "".join(w[:1].upper() + w[1:] for w in words) or fallback


def _named_part(ob, parts):
    """The planned part an object stands for by its name (as _part_geometry matches), or None."""
    for part in parts:
        coll = bpy.data.collections.get(part)
        if (ob.name == part or ob.name.endswith("_" + part) or ob.name.startswith(part + "_")
                or (coll is not None and ob.name in coll.all_objects)):
            return part
    return None


def _world_bm(ob, dg):
    """Evaluated mesh of ``ob`` (modifiers applied, vertex group weights kept) in world space."""
    bm = bmesh.new()
    bm.from_object(ob, dg)
    bm.transform(ob.matrix_world)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _remove_object(ob):
    me = ob.data if ob.type == 'MESH' else None
    bpy.data.objects.remove(ob, do_unlink=True)
    if me is not None and me.users == 0:
        bpy.data.meshes.remove(me)


def _bbox_overlap(a, b):
    """Smallest per-axis overlap depth of two [min, max] boxes (negative: the gap between them)."""
    return min(min(a[1][k], b[1][k]) - max(a[0][k], b[0][k]) for k in range(3))


def part_split(run_id, source, asset=None, overlap_rings=1, why=None):
    """Split the approved blockout into one closed object per unit, for per-unit refinement.

    source: the blockout object name, or a list of names (a body mesh plus separate eyes).
    Faces go to the unit whose parts' vertex groups (weight >= 0.5) cover most of their
    vertices; faces in no planned group join the unit of the nearest assigned face. An object
    without planned groups but named for a part (as part_match matches names) goes whole to
    that part's unit; a source with neither is left in place with a warning.
    Each unit becomes ``<asset>_<unit>`` (asset default: the plan subject in TitleCase) in the
    source's collection, with custom properties bf_unit / bf_asset / bf_assembly. A join unit
    is grown ``overlap_rings`` face rings into neighbouring join units, so neighbours overlap
    and the boolean union in assemble() has volume to merge; rigid units are not grown and join
    units do not grow into rigid ones (a rigid accessory must not carry a sliver of body, nor
    the body a band of the accessory). Every open border is then capped (filled and poked to a
    fan), so each unit object is a closed volume. Rings only grow inside one source mesh: a
    unit from a separate source object (eyes as their own spheres) must already intersect its
    neighbour, or assemble() keeps it as a loose island.
    Vertex groups: the unit object keeps only its own parts' groups, on the vertices of its own
    faces (border vertices included). Overlap-ring and cap vertices belong to no group, so
    part-scoped operations and part_match on the unit's parts see exactly the unit's parts.
    The source objects leave the scene: renamed ``BF_Ref_<name>``, tagged as guides (no
    render) and kept in the collection ``BF_Blockout_Ref``, which is not linked to the scene
    (link it to look at the blockout again); remove_guides() deletes them.
    A plan with at most one unit that has geometry is not split: returns ok with skipped: true.
    Returns per unit: object, parts, assembly, faces, manifold, non_manifold_edges, caps and
    neighbours ([{unit, overlap_m}]: units whose boxes touch or overlap; overlap_m > 0 means
    the volumes overlap).
    """
    plan = _load_plan(run_id)
    plan_units = _plan_units(plan)
    order = {u["unit"]: i for i, u in enumerate(plan_units)}
    rigid = {u["unit"] for u in plan_units if u["assembly"] == "rigid"}
    part_unit = {p: u["unit"] for u in plan_units for p in u["parts"]}
    _object_mode()
    objs = [_obj(n) for n in ([source] if isinstance(source, str) else source)]
    asset = _asset_name(plan, asset, objs[0].name)
    done = sorted(o.name for o in _unit_objects() if o.get(ASSET_TAG) == asset)
    if done:
        return {"ok": False, "error": f"asset {asset} is already split", "objects": done,
                "hint": "assemble() first, or pass another asset="}
    warnings = []
    dg = bpy.context.evaluated_depsgraph_get()
    loaded, pieces, used = [], {u: [] for u in order}, []
    try:
        for ob in objs:
            if ob.modifiers:
                warnings.append(f"{ob.name}: modifiers {[m.name for m in ob.modifiers]} are baked into the units")
            gmap = {g.index: part_unit[g.name] for g in ob.vertex_groups if g.name in part_unit}
            whole = None if gmap else _named_part(ob, list(part_unit))
            if not gmap and whole is None:
                warnings.append(f"{ob.name} carries no planned part (no vertex group, no part name): left in place")
                continue
            bm = _world_bm(ob, dg)
            loaded.append(bm)
            used.append(ob)
            dl = bm.verts.layers.deform.active
            owner = {}
            if whole is not None:
                owner = {f.index: part_unit[whole] for f in bm.faces}
            elif dl is not None:
                for f in bm.faces:
                    score = {}
                    for v in f.verts:
                        us = {gmap[gi] for gi, w in v[dl].items() if gi in gmap and w >= 0.5}
                        for u in us:
                            s = score.setdefault(u, [0, 0])
                            s[0] += 1
                            s[1] += len(us) == 1
                    if score:
                        owner[f.index] = max(score, key=lambda u: (score[u][0], score[u][1], -order[u]))
            if not owner:
                warnings.append(f"{ob.name}: no face has a planned part with weight >= 0.5: left in place")
                used.pop()
                continue
            queue = deque(owner)  # unassigned faces join the unit of the face they touch
            while queue:
                fi = queue.popleft()
                for e in bm.faces[fi].edges:
                    for g in e.link_faces:
                        if g.index not in owner:
                            owner[g.index] = owner[fi]
                            queue.append(g.index)
            rest = [f for f in bm.faces if f.index not in owner]
            if rest:  # islands without any planned part: nearest assigned face
                from mathutils.kdtree import KDTree
                kd = KDTree(len(owner))
                for fi in owner:
                    kd.insert(bm.faces[fi].calc_center_median(), fi)
                kd.balance()
                for f in rest:
                    owner[f.index] = owner[kd.find(f.calc_center_median())[1]]
                warnings.append(f"{ob.name}: {len(rest)} face(s) in no planned part went to the nearest unit")
            names = {g.index: g.name for g in ob.vertex_groups}
            for u in sorted(set(owner.values()), key=order.get):
                core = {f for f in bm.faces if owner[f.index] == u}
                grown = set(core)
                for _ in range(0 if u in rigid else max(0, int(overlap_rings))):
                    ring = {g for f in grown for v in f.verts for g in v.link_faces
                            if g not in grown and owner[g.index] not in rigid}
                    if not ring:
                        break
                    grown |= ring
                pieces[u].append((bm, dl, names, core, grown, whole))
        with_geo = [u for u in order if pieces[u]]
        if len(with_geo) <= 1:
            return {"ok": True, "skipped": True, "asset": asset, "units": with_geo, "warnings": warnings,
                    "reason": "the plan has at most one unit with geometry: refine the blockout as one object"}

        coll = (objs[0].users_collection[0] if objs[0].users_collection else bpy.context.scene.collection)
        made = []
        for u in plan_units:
            ps = pieces[u["unit"]]
            if not ps:
                warnings.append(f"unit {u['unit']} ({', '.join(u['parts'])}) has no geometry in the source")
                continue
            groups = list(u["parts"])
            nbm = bmesh.new()
            ndl = nbm.verts.layers.deform.verify()
            for bm, dl, names, core, grown, whole in ps:
                core_v = {v for f in core for v in f.verts}
                vmap = {}
                for f in sorted(grown, key=lambda f: f.index):
                    for v in f.verts:
                        if v in vmap:
                            continue
                        nv = vmap[v] = nbm.verts.new(v.co)
                        if v not in core_v:
                            continue  # overlap ring: no part
                        if whole is not None:
                            nv[ndl][groups.index(whole)] = 1.0
                        elif dl is not None:
                            for gi, w in v[dl].items():
                                if names.get(gi) in groups and w > 0:
                                    nv[ndl][groups.index(names[gi])] = w
                    try:
                        nbm.faces.new([vmap[v] for v in f.verts])
                    except ValueError:
                        pass  # the same face twice
            border = [e for e in nbm.edges if e.is_boundary]
            caps = []
            if border:
                caps = bmesh.ops.holes_fill(nbm, edges=border, sides=0)["faces"]
                if caps:
                    bmesh.ops.poke(nbm, faces=caps)
            bmesh.ops.recalc_face_normals(nbm, faces=nbm.faces)
            me = bpy.data.meshes.new(f"{asset}_{u['unit']}")
            nbm.to_mesh(me)
            nbm.free()
            uob = bpy.data.objects.new(f"{asset}_{u['unit']}", me)
            coll.objects.link(uob)
            for g in groups:
                uob.vertex_groups.new(name=g)
            uob[UNIT_TAG], uob[ASSET_TAG], uob["bf_assembly"] = u["unit"], asset, u["assembly"]
            st = _stats(uob)
            made.append({"unit": u["unit"], "object": uob.name, "parts": u["parts"], "assembly": u["assembly"],
                         "faces": st["faces"], "manifold": st["non_manifold_edges"] == 0,
                         "non_manifold_edges": st["non_manifold_edges"], "caps": len(caps)})
            if st["non_manifold_edges"]:
                warnings.append(f"{uob.name}: {st['non_manifold_edges']} non-manifold edges after capping")
    finally:
        for bm in loaded:
            bm.free()

    boxes = {}
    for m in made:
        mn, mx = _dims(bpy.data.objects[m["object"]])
        boxes[m["unit"]] = [list(mn), list(mx)]
    tol = 1e-4
    for m in made:
        m["neighbours"] = [{"unit": o["unit"], "overlap_m": _r(_bbox_overlap(boxes[m["unit"]], boxes[o["unit"]]))}
                           for o in made if o is not m and _bbox_overlap(boxes[m["unit"]], boxes[o["unit"]]) >= -tol]

    ref = bpy.data.collections.get(REF_COLLECTION) or bpy.data.collections.new(REF_COLLECTION)
    ref.use_fake_user = True
    refs = []
    for ob in used:
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        ref.objects.link(ob)
        ob.name = f"BF_Ref_{ob.name}"
        ob[GUIDE_TAG] = True
        ob.hide_render = True
        refs.append(ob.name)
    _write_journal(f"- part_split({asset}, rings={overlap_rings}): "
                   + ", ".join(f"{m['object']} ({m['assembly']}, {m['faces']} faces)" for m in made)
                   + (f" | why: {why}" if why else ""))
    return {"ok": True, "asset": asset, "units": made, "reference": {"collection": REF_COLLECTION, "objects": refs},
            "warnings": warnings}


def part_fingerprint(names=None):
    """A cheap checksum per object: {object name: hex}. Take one before a unit phase.

    names: these objects only; default every object in the scene except guides and review
    temporaries (take it with the default when you pass it to part_scope_check, so that
    added and removed objects show). The checksum covers type, matrix_world, parent,
    modifiers and, for meshes, vertex and face counts and rounded coordinate sums.
    """
    bpy.context.view_layer.update()  # a pending location change is not in matrix_world until the depsgraph runs
    if names:
        obs = [bpy.data.objects[n] for n in names if n in bpy.data.objects]
    else:
        obs = [o for o in bpy.context.scene.objects if not o.get(GUIDE_TAG) and not o.get("bf_review_temp")]
    out = {}
    for ob in obs:
        row = [ob.type, [round(v, 5) for col in ob.matrix_world for v in col],
               ob.parent.name if ob.parent else "", [m.name for m in getattr(ob, "modifiers", [])]]
        if ob.type == 'MESH':
            me = ob.data
            co = np.empty(len(me.vertices) * 3, np.float32)
            me.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3).astype(np.float64)
            row += [len(me.vertices), len(me.polygons), [round(float(s), 4) for s in co.sum(0)],
                    round(float(np.abs(co).sum()), 4), [g.name for g in ob.vertex_groups]]
        out[ob.name] = hashlib.sha1(json.dumps(row).encode()).hexdigest()[:16]
    return out


def part_scope_check(run_id, before, unit):
    """Did a unit phase touch only its own unit? Compare part_fingerprint() from before with now.

    Allowed: changes to the unit's object (bf_unit == unit), and objects added, changed or
    removed whose name starts with that object's name (helpers the unit made, such as
    ``Rabbit_eyes_lid``, or a ``Rabbit_eyes_high`` bake source), unless they are another
    unit's object. A high-poly bake source (named *_high or in a *_high collection) is never
    taken for a unit object, even when it is a copy that kept the bf_unit tag. Everything else that changed,
    appeared or disappeared is a violation. Returns {"ok", "unit", "object", "changed",
    "added", "removed", "violations": [{"object", "change"}]}.
    """
    if unit not in {u["unit"] for u in units(run_id)}:
        raise ValueError(f"unit '{unit}' is not in the plan: {[u['unit'] for u in units(run_id)]}")
    own = sorted(o.name for o in _unit_objects() if o.get(UNIT_TAG) == unit)
    if not own:
        return {"ok": False, "unit": unit, "error": f"no object has bf_unit = '{unit}': run part_split first"}
    other_units = {o.name for o in _unit_objects() if o.get(UNIT_TAG) != unit}
    now = part_fingerprint()

    def allowed(n):
        return n in own or (n.startswith(tuple(own)) and n not in other_units)

    changed = sorted(n for n in before if n in now and before[n] != now[n])
    added = sorted(n for n in now if n not in before)
    removed = sorted(n for n in before if n not in now)
    violations = ([{"object": n, "change": "changed"} for n in changed if not allowed(n)]
                  + [{"object": n, "change": "added"} for n in added if not allowed(n)]
                  + [{"object": n, "change": "removed"} for n in removed if not allowed(n) or n in own])
    out = {"ok": not violations, "unit": unit, "object": own[0], "changed": changed, "added": added,
           "removed": removed, "violations": violations}
    _write_journal(f"- part_scope_check({unit}): {'ok' if out['ok'] else 'OUT OF SCOPE ' + str(violations)}")
    return out


def _weights(v, dl, names):
    if dl is None:
        return {}
    return {names[gi]: w for gi, w in v[dl].items() if gi in names and w > 0}


def assemble(run_id, asset=None, game=False, seam_smooth=0.5, seam_width=None, why=None):
    """Put the refined units back together into the finished asset.

    Join units are merged into one object ``<asset>`` with an EXACT boolean union (the unit
    objects' evaluated meshes, so live modifiers count). The seam band, every vertex within
    ``seam_width`` metres (default 2% of the asset's largest dimension) of a vertex where
    faces of different units meet, is then relaxed with factor ``seam_smooth`` (0 = off),
    fading out towards the band's edge, like an artist's smooth brush over the join.
    Vertex groups: Blender's EXACT boolean drops the operands' groups, so every part group is
    rebuilt. Each face carries the index of the unit face it came from through the union; a
    vertex takes the weights of the nearest original vertex among the source faces around it
    (vertices on a seam get the parts of both sides, like the joint vertices of assign_part);
    a vertex whose source faces carry no part (an overlap ring or cap that ended up outside)
    takes the nearest part vertex of any unit.
    Rigid units stay separate objects, parented to ``<asset>`` (transform kept), with custom
    properties bf_rigid = True and bf_part (the part; comma-separated when the unit has
    several). game=True instead joins the rigid units into ``<asset>`` as separate islands
    (no union), keeping their groups, and lists their parts in ``bf_rigid_parts``.
    The work is done on temporary copies: when the union fails, comes out non-manifold or
    loses a part that had vertices, nothing in the scene changes and ok is false with the
    units involved. On success the consumed unit objects are deleted.
    The seam vertices (where faces of different units meet) are marked 1 in the INT point
    attribute ``bf_seam``.
    Returns objects, part_presence ({part: vertex count with weight >= 0.5}), manifold,
    non_manifold_edges, floating (unexpected floating pieces, connectivity_report),
    seam_verts, seam_band_verts and warnings.
    """
    plan = _load_plan(run_id)
    plan_units = _plan_units(plan)
    _object_mode()
    cands = [o for o in _unit_objects() if o.type == 'MESH']
    if asset is None:
        assets = sorted({o.get(ASSET_TAG) for o in cands})
        asset = assets[0] if len(assets) == 1 else _asset_name(plan)
    by_unit, warnings = {}, []
    for o in sorted(cands, key=lambda o: o.name):
        if o.get(ASSET_TAG) != asset:
            continue
        if o[UNIT_TAG] in by_unit:
            warnings.append(f"unit {o[UNIT_TAG]} has more than one object; using {by_unit[o[UNIT_TAG]].name}")
            continue
        by_unit[o[UNIT_TAG]] = o
    join_u = [u for u in plan_units if u["assembly"] == "join" and u["unit"] in by_unit]
    rigid_u = [u for u in plan_units if u["assembly"] == "rigid" and u["unit"] in by_unit]
    for u in plan_units:
        if u["unit"] not in by_unit:
            warnings.append(f"unit {u['unit']} has no object for asset {asset}: not assembled")
    if not join_u:
        return {"ok": False, "error": f"no join unit objects for asset {asset}: run part_split first",
                "warnings": warnings}
    dg = bpy.context.evaluated_depsgraph_get()
    temps, src, group_names = [], [], []
    rbm = None

    def gidx(name):
        if name not in group_names:
            group_names.append(name)
        return group_names.index(name)

    try:
        for ui, u in enumerate(join_u):
            ob = by_unit[u["unit"]]
            bm = _world_bm(ob, dg)
            dl = bm.verts.layers.deform.active
            names = {g.index: g.name for g in ob.vertex_groups}
            ul = bm.faces.layers.int.new("bf_unit")
            sl = bm.faces.layers.int.new("bf_src")
            for f in bm.faces:
                f[ul], f[sl] = ui, len(src)
                src.append([(v.co.copy(), _weights(v, dl, names)) for v in f.verts])
            for v in bm.verts:
                for name in _weights(v, dl, names):
                    gidx(name)
            me = bpy.data.meshes.new(f"bf_assemble_{u['unit']}")
            bm.to_mesh(me)
            bm.free()
            t = bpy.data.objects.new(me.name, me)
            t["bf_review_temp"] = True
            bpy.context.scene.collection.objects.link(t)
            temps.append(t)
        base = temps[0]
        for t in temps[1:]:
            m = base.modifiers.new(f"union_{t.name}", 'BOOLEAN')
            m.operation, m.solver, m.object = 'UNION', 'EXACT', t
        for t in temps[1:]:
            t.hide_set(True)
        dg = bpy.context.evaluated_depsgraph_get()
        rbm = bmesh.new()
        rbm.from_object(base, dg)
        sl = rbm.faces.layers.int.get("bf_src")
        ul = rbm.faces.layers.int.get("bf_unit")
        unit_names = [u["unit"] for u in join_u]
        if not rbm.faces or sl is None or ul is None:
            return {"ok": False, "error": "boolean union produced no usable geometry; the scene is unchanged",
                    "units": unit_names, "warnings": warnings}
        nm = sum(1 for e in rbm.edges if len(e.link_faces) != 2)
        if nm:
            return {"ok": False, "error": f"boolean union is not manifold ({nm} edges); the scene is unchanged",
                    "units": unit_names, "non_manifold_edges": nm, "warnings": warnings,
                    "hint": "look for units that only touch (no overlap) or self-intersect; fix them and retry"}

        # rebuild the part groups from the source faces
        from mathutils.kdtree import KDTree
        grouped = [(co, w) for face in src for co, w in face if w]
        kd = KDTree(max(len(grouped), 1))
        for i, (co, _) in enumerate(grouped):
            kd.insert(co, i)
        kd.balance()
        rdl = rbm.verts.layers.deform.verify()
        rbm.verts.ensure_lookup_table()
        for v in rbm.verts:
            v[rdl].clear()
            cands_v = [c for f in v.link_faces for c in src[f[sl]]]
            w = {}
            if cands_v:
                d0 = min((c[0] - v.co).length for c in cands_v)
                for co, ws in cands_v:
                    if (co - v.co).length <= d0 + 1e-6:
                        for k, x in ws.items():
                            w[k] = max(w.get(k, 0.0), x)
            if not w and grouped:
                w = grouped[kd.find(v.co)[1]][1]
            for k, x in w.items():
                v[rdl][gidx(k)] = x

        # seam band: where faces of different units meet, smoothed with a fading weight
        # new layers invalidate held BMVert references: add the seam mark before listing the seam
        seam_layer = rbm.verts.layers.int.new(SEAM_ATTR)  # deform_check warns when a deform zone holds one
        seam = [v for v in rbm.verts if len({f[ul] for f in v.link_faces}) > 1]
        for v in seam:
            v[seam_layer] = 1
        mn = Vector((min(v.co.x for v in rbm.verts), min(v.co.y for v in rbm.verts), min(v.co.z for v in rbm.verts)))
        mx = Vector((max(v.co.x for v in rbm.verts), max(v.co.y for v in rbm.verts), max(v.co.z for v in rbm.verts)))
        width = seam_width if seam_width is not None else 0.02 * max(mx - mn)
        band = {}
        if seam and width > 0:
            skd = KDTree(len(seam))
            for i, v in enumerate(seam):
                skd.insert(v.co, i)
            skd.balance()
            for v in rbm.verts:
                d = skd.find(v.co)[2]
                if d <= width:
                    t = 1 - d / width
                    band[v] = t * t * (3 - 2 * t)
        if band and seam_smooth > 0:
            for _ in range(2):
                new = {}
                for v, wt in band.items():
                    nb = [e.other_vert(v).co for e in v.link_edges]
                    if nb:
                        new[v] = v.co + (sum(nb, Vector()) / len(nb) - v.co) * seam_smooth * wt
                for v, co in new.items():
                    v.co = co

        # every part a join unit had must still have vertices
        lost = []
        for u in join_u:
            ob = by_unit[u["unit"]]
            for p in u["parts"]:
                if p not in group_names:
                    continue
                gi = group_names.index(p)
                if not any(v[rdl].get(gi, 0.0) >= 0.5 for v in rbm.verts):
                    lost.append(p)
        if lost:
            return {"ok": False, "error": f"parts lost in the union: {lost}; the scene is unchanged",
                    "units": unit_names, "warnings": warnings,
                    "hint": "a part that sits completely inside another unit disappears: move it out or mark it rigid"}

        rigid_parts = []
        if game:  # rigid units become separate islands of the same mesh
            for u in rigid_u:
                ob = by_unit[u["unit"]]
                bm = _world_bm(ob, dg)
                dl = bm.verts.layers.deform.active
                names = {g.index: g.name for g in ob.vertex_groups}
                vmap = {}
                for v in bm.verts:
                    nv = vmap[v] = rbm.verts.new(v.co)
                    for k, x in _weights(v, dl, names).items():
                        nv[rdl][gidx(k)] = x
                for f in bm.faces:
                    try:
                        rbm.faces.new([vmap[v] for v in f.verts])
                    except ValueError:
                        pass
                bm.free()
                rigid_parts += u["parts"]
        for layer in (sl, ul):
            rbm.faces.layers.int.remove(layer)
        rbm.normal_update()
        seam_n, band_n = len(seam), len(band)

        # commit: from here on the scene changes
        coll = (by_unit[join_u[0]["unit"]].users_collection or [bpy.context.scene.collection])[0]
        me = bpy.data.meshes.new(asset)
        rbm.to_mesh(me)
        aob = bpy.data.objects.new(asset, me)
        coll.objects.link(aob)
        if aob.name != asset:
            warnings.append(f"an object named {asset} already exists: the assembled asset is {aob.name}")
        for g in group_names:
            aob.vertex_groups.new(name=g)
    finally:
        if rbm is not None:
            rbm.free()
        for t in temps:
            _remove_object(t)

    consumed = [by_unit[u["unit"]] for u in join_u] + ([by_unit[u["unit"]] for u in rigid_u] if game else [])
    for ob in consumed:
        _remove_object(ob)
    rigid_objs = []
    if game:
        if rigid_parts:
            aob["bf_rigid_parts"] = rigid_parts
    else:
        bpy.context.view_layer.update()
        for u in rigid_u:
            ob = by_unit[u["unit"]]
            ob.parent = aob
            ob.matrix_parent_inverse = aob.matrix_world.inverted()
            ob["bf_rigid"] = True
            ob["bf_part"] = ",".join(u["parts"])
            for k in (UNIT_TAG, ASSET_TAG, "bf_assembly"):
                if k in ob:
                    del ob[k]
            rigid_objs.append(ob)
    bpy.context.view_layer.update()

    presence = {}
    for p in plan["parts"]:
        n = 0
        for ob in [aob] + rigid_objs:
            vg = ob.vertex_groups.get(p["name"])
            if vg is not None:
                n += sum(1 for v in ob.data.vertices for g in v.groups if g.group == vg.index and g.weight >= 0.5)
        presence[p["name"]] = n
    st = _stats(aob)
    names = [aob.name] + [o.name for o in rigid_objs]
    conn = _bf().connectivity_report(names, allow_floating=[p["name"] for p in plan["parts"] if p.get("floating")])
    floating = [f for f in conn.get("floating", []) if not f["allowed"]]
    out = {"ok": True, "asset": aob.name, "objects": names, "game": game,
           "joined_units": [u["unit"] for u in join_u],
           "rigid_units": [u["unit"] for u in rigid_u], "part_presence": presence,
           "manifold": st["non_manifold_edges"] == 0, "non_manifold_edges": st["non_manifold_edges"],
           "faces": st["faces"], "floating": floating, "pieces": conn.get("pieces"),
           "seam_verts": seam_n, "seam_band_verts": band_n, "seam_width_m": _r(width), "warnings": warnings}
    missing = [p for p, n in presence.items() if n == 0]
    if missing:
        out["warnings"].append(f"parts without vertices: {missing}")
    _write_journal(f"- assemble({aob.name}, game={game}): units {out['joined_units']} joined, rigid "
                   f"{out['rigid_units']}, faces {st['faces']}, non-manifold {st['non_manifold_edges']}, "
                   f"seam verts {seam_n}" + (f" | why: {why}" if why else ""))
    return out


# --------------------------------------------------------------------------
# scene mode: environments with several elements and a camera
# --------------------------------------------------------------------------

ELEMENT_KINDS = ("terrain", "structure", "prop", "vegetation", "scatter", "water", "rock", "other")


def _save_scene_plan(run_id, plan):
    """Validate a scene plan (kind "scene").

    plan = {
      "kind": "scene", "subject": "evil castle on a crag", "style": "dark fantasy", "mood": "...",
      "dimensions_m": {"width": x, "depth": y, "height": z},   # whole scene extent
      "bbox_m": [[xmin, ymin, zmin], [xmax, ymax, zmax]] (optional; default: centred, ground at z = 0),
      "camera": {"location": [x, y, z], "look_at": [x, y, z], "lens_mm": 35, "resolution": [1920, 1080]},
      "elements": [
        {"name": "terrain", "kind": "terrain", "bbox_m": [[...], [...]], "technique": "geometry_nodes"},
        {"name": "castle", "kind": "structure", "hero": true, "bbox_m": [...], "technique": "box",
         "parts": [{"name": "keep", "bbox_m": [...]}, {"name": "tower", "bbox_m": [...], "count": 4}]},
        {"name": "trees", "kind": "scatter", "bbox_m": [...], "count": 200, "grounded": true}],
      "identity_traits": {"jagged towers": ["tower"], "sits on a crag": ["castle", "terrain"]},
      "reference_notes": "..."}
    Every element and part needs a bbox_m. Name objects after the element (castle, castle_keep)
    or put them in a collection with the element's name. Elements stand on the terrain unless
    "grounded": false (sky, a floating island).
    """
    errors, warnings = [], []
    for k in ("subject", "dimensions_m", "camera", "elements", "identity_traits", "mood"):
        if k not in plan:
            errors.append(f"missing '{k}'")
    d = plan.get("dimensions_m", {})
    for k in ("width", "depth", "height"):
        if not isinstance(d.get(k), (int, float)) or d.get(k, 0) <= 0:
            errors.append(f"dimensions_m.{k} must be a positive number")
    cam = plan.get("camera", {})
    for k in ("location", "look_at"):
        if len(cam.get(k, [])) != 3:
            errors.append(f"camera.{k} needs [x, y, z]")
    flat, names, heroes = [], set(), 0
    for e in plan.get("elements", []):
        if "name" not in e:
            errors.append("every element needs a name")
            continue
        if e.get("kind") not in ELEMENT_KINDS:
            errors.append(f"element {e['name']}: kind must be one of {ELEMENT_KINDS}")
        heroes += bool(e.get("hero"))
        items = [dict(e)] + [dict(pp, element=e["name"]) for pp in e.get("parts", [])]
        for it in items:
            bb = it.get("bbox_m")
            if (not isinstance(bb, list) or len(bb) != 2 or any(len(c) != 3 for c in bb)
                    or any(bb[0][k] >= bb[1][k] for k in range(3))):
                errors.append(f"{it.get('name')}: needs bbox_m [[min x,y,z],[max x,y,z]] with min < max")
            names.add(it.get("name"))
            flat.append({"name": it.get("name"), "technique": it.get("technique", "other"), "bbox_m": bb,
                         "count": it.get("count", 1), "floating": not it.get("grounded", True),
                         "element": it.get("element", it.get("name")), "kind": e.get("kind"),
                         "count_check": not (it is items[0] and e.get("parts"))})
    if heroes != 1:
        errors.append(f"mark exactly one element as hero (found {heroes})")
    if not any(e.get("kind") == "terrain" for e in plan.get("elements", [])):
        warnings.append("no terrain element: grounding checks will measure against z = 0")
    for trait, owners in plan.get("identity_traits", {}).items():
        for o in owners:
            if o not in names:
                errors.append(f"identity trait '{trait}' names unknown element or part '{o}'")
    if errors:
        return {"ok": False, "errors": errors}
    plan = dict(plan, parts=flat)
    path = _plan_path(run_id)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=2)
    cam_name = plan_camera(run_id)["camera"]
    _write_journal(f"- save_plan (scene): {len(plan['elements'])} elements, hero "
                   f"{next(e['name'] for e in plan['elements'] if e.get('hero'))}")
    return {"ok": True, "plan": _p(path), "kind": "scene", "plan_camera": cam_name, "warnings": warnings,
            "next": "build blocks for every element, then layout_sheet + scene_checks"}


def plan_camera(run_id, name="BF_PlanCamera", guide=True):
    """Create or update a camera from the plan's camera spec.

    The guide camera (default) is removed with the other guides. The lighter calls
    plan_camera(run_id, name="Shot_Camera", guide=False) to start the real shot from it.
    """
    plan = _load_plan(run_id)
    cs = plan["camera"]
    ob = bpy.data.objects.get(name)
    if ob is None or ob.type != 'CAMERA':
        data = bpy.data.cameras.new(name)
        ob = bpy.data.objects.new(name, data)
        (_guides() if guide else bpy.context.scene.collection).objects.link(ob)
    ob.data.lens = cs.get("lens_mm", 35)
    ob.data.clip_end = max(1000.0, 4 * max(plan["dimensions_m"].values()))
    loc, at = Vector(cs["location"]), Vector(cs["look_at"])
    ob.location = loc
    ob.rotation_euler = (at - loc).to_track_quat('-Z', 'Y').to_euler()
    if guide:
        ob[GUIDE_TAG] = True
    bpy.context.view_layer.update()
    return {"camera": ob.name, "location": _vec(loc), "look_at": _vec(at), "lens_mm": ob.data.lens}


def _hero(plan):
    return next(e for e in plan["elements"] if e.get("hero"))


def camera_check(run_id, camera=None):
    """Where does the hero sit in the plan camera's frame? (fraction of frame, centre, cropped)."""
    from bpy_extras.object_utils import world_to_camera_view
    plan = _load_plan(run_id)
    cam = bpy.data.objects.get(camera or "BF_PlanCamera") or bpy.data.objects.get(plan_camera(run_id)["camera"])
    sc = bpy.context.scene
    res = plan["camera"].get("resolution", [1920, 1080])
    saved = (sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage)
    try:
        sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = res[0], res[1], 100
        hero = _hero(plan)
        objs = [o for o in sc.objects if o.type == 'MESH' and _belongs(o, hero["name"])]
        pts = []
        if objs:
            dg = bpy.context.evaluated_depsgraph_get()
            for o in objs:
                ev = o.evaluated_get(dg)
                pts += [ev.matrix_world @ Vector(c) for c in ev.bound_box]
            src = "geometry"
        else:
            bb = hero["bbox_m"]
            pts = [Vector((x, y, z)) for x in (bb[0][0], bb[1][0]) for y in (bb[0][1], bb[1][1])
                   for z in (bb[0][2], bb[1][2])]
            src = "planned box"
        uv = [world_to_camera_view(sc, cam, p) for p in pts]
        behind = all(c.z <= 0 for c in uv)
        xs = [c.x for c in uv if c.z > 0]
        ys = [c.y for c in uv if c.z > 0]
        if behind or not xs:
            return {"hero": hero["name"], "visible": False, "source": src}
        x0, x1, y0, y1 = max(0, min(xs)), min(1, max(xs)), max(0, min(ys)), min(1, max(ys))
        return {"hero": hero["name"], "source": src, "visible": x1 > x0 and y1 > y0,
                "frame_fraction": round(max(0.0, (x1 - x0)) * max(0.0, (y1 - y0)), 3),
                "center": [round((x0 + x1) / 2, 3), round((y0 + y1) / 2, 3)],
                "cropped": min(xs) < 0 or max(xs) > 1 or min(ys) < 0 or max(ys) > 1,
                "height_fraction": round(y1 - y0, 3)}
    finally:
        sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = saved


def _belongs(ob, element):
    coll = bpy.data.collections.get(element)
    return (ob.name == element or ob.name.startswith(element + "_") or ob.name.endswith("_" + element)
            or (coll is not None and ob.name in coll.all_objects) or ob.vertex_groups.get(element) is not None)


def scene_checks(run_id, label="scene", tol=None):
    """Scene-mode checks: every element and part present and sized (part_match), elements standing
    on the terrain, scatter instance counts, and the hero's place in the camera frame."""
    from mathutils.bvhtree import BVHTree
    plan = _load_plan(run_id)
    sc = bpy.context.scene
    meshes = [o for o in sc.objects if o.type == 'MESH' and not o.get(GUIDE_TAG) and not o.get("bf_review_temp")]
    pm = part_match(run_id, [o.name for o in meshes], label=f"{label}_elements")
    dg = bpy.context.evaluated_depsgraph_get()
    terr = [o for o in meshes if any(_belongs(o, e["name"]) for e in plan["elements"] if e["kind"] == "terrain")]
    bvhs = []
    for o in terr:
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            bm = bmesh.new()
            bm.from_mesh(me)
            bm.transform(ev.matrix_world)
            bvhs.append(BVHTree.FromBMesh(bm))
            bm.free()
        finally:
            ev.to_mesh_clear()
    span = max(plan["dimensions_m"].values())
    tol = tol or max(0.02, span * 0.0015)
    grounding = []
    for e in plan["elements"]:
        if e["kind"] in ("terrain", "water") or not e.get("grounded", True):
            continue
        objs = [o for o in meshes if _belongs(o, e["name"])]
        for o in objs:
          ev = o.evaluated_get(dg)
          me = ev.to_mesh()
          try:
              pts = [ev.matrix_world @ v.co for v in me.vertices]
          finally:
              ev.to_mesh_clear()
          if not pts:
              continue
          pts.sort(key=lambda v: v.z)
          low = pts[:max(8, len(pts) // 50)][:200]
          gaps, off = [], 0
          for v in low:
              best = None
              if bvhs:
                  for b in bvhs:
                      hit = b.ray_cast(v + Vector((0, 0, tol)), Vector((0, 0, -1)), span)
                      if hit[0] is not None:
                          g = hit[3] - tol
                          best = g if best is None else min(best, g)
                  if best is None:  # maybe below the surface: look up
                      for b in bvhs:
                          hit = b.ray_cast(v, Vector((0, 0, 1)), span)
                          if hit[0] is not None:
                              best = -hit[3]
              else:
                  best = v.z
              if best is None:
                  off += 1
              else:
                  gaps.append(best)
          g = min(gaps) if gaps else None
          status = "off_terrain" if g is None else ("floating" if g > tol else ("sunk" if g < -0.25 * span else "ok"))
          grounding.append({"element": e["name"], "object": o.name, "gap_m": None if g is None else round(g, 3),
                            "status": status, "samples_off_terrain": off})
    instances = {}
    for inst in dg.object_instances:
        if inst.is_instance and inst.parent is not None:
            for e in plan["elements"]:
                if _belongs(inst.parent.original, e["name"]):
                    instances[e["name"]] = instances.get(e["name"], 0) + 1
    cam = camera_check(run_id)
    bad = [r for r in pm["parts"] if r["status"] != "ok"]
    out = {"element_issues": [{k: r[k] for k in r if k in ("part", "status", "size_ratio_xyz", "center_offset_m",
                                                           "count_found", "count_planned")} for r in bad],
           "grounding": [gr for gr in grounding if gr["status"] != "ok"], "grounded_ok": sum(gr["status"] == "ok" for gr in grounding),
           "instances": instances, "camera": cam, "elements_json": pm["json"], "tolerance_m": round(tol, 3)}
    _write_journal(f"- scene_checks({label}): {len(bad)} element issue(s), "
                   f"{len(out['grounding'])} grounding issue(s), hero frame {cam.get('frame_fraction')}")
    return out


def layout_sheet(run_id, label, res=512):
    """Two panels: the plan camera's view (Workbench) and a top-down map with the planned
    element boxes (blue, hero red) and the camera position and direction (green)."""
    bf = _bf()
    plan = _load_plan(run_id)
    sc = bpy.context.scene
    sdir = bf.run_dir(run_id, "steps")
    cam = bpy.data.objects.get("BF_PlanCamera") or bpy.data.objects.get(plan_camera(run_id)["camera"])
    rx, ry = plan["camera"].get("resolution", [1920, 1080])
    saved = (sc.camera, sc.render.engine, sc.render.resolution_x, sc.render.resolution_y,
             sc.render.resolution_percentage, sc.render.filepath, sc.render.image_settings.file_format,
             sc.display.shading.light, sc.display.shading.color_type)
    cam_path = os.path.join(sdir, f"_{label}_camera.png")
    try:
        sc.camera = cam
        sc.render.engine = 'BLENDER_WORKBENCH'
        sc.display.shading.light, sc.display.shading.color_type = 'STUDIO', 'MATERIAL'
        sc.render.resolution_x, sc.render.resolution_y = res, max(1, int(res * ry / rx))
        sc.render.resolution_percentage = 100
        sc.render.image_settings.file_format = 'PNG'
        sc.render.filepath = cam_path
        bpy.ops.render.render(write_still=True)
    finally:
        (sc.camera, sc.render.engine, sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage,
         sc.render.filepath, sc.render.image_settings.file_format, sc.display.shading.light,
         sc.display.shading.color_type) = saved
    mn, mx = _plan_bbox(plan)
    cpos = Vector(plan["camera"]["location"])
    lo = Vector((min(mn.x, cpos.x), min(mn.y, cpos.y), mn.z))
    hi = Vector((max(mx.x, cpos.x), max(mx.y, cpos.y), mx.z))
    center = (lo + hi) / 2
    radius = max((hi - lo).length / 2, 1e-3)
    top_path = os.path.join(sdir, f"_{label}_top.png")
    rv = bf.render_view(top_path, None, "TOP", engine="BLENDER_WORKBENCH", res=res, samples=4,
                        center=tuple(center), radius=radius)
    top, _, _ = _load_rgba(top_path)
    a = top[:, :, 3:4]
    top[:, :, :3] = top[:, :, :3] * a + (1 - a)
    top[:, :, 3] = 1
    scale = radius * 2.3
    px = scale / res
    h0, v0 = center.x - scale / 2, center.y - scale / 2

    def to_px(x, y):
        return int((y - v0) / px), int((x - h0) / px)

    def box(bb, col, wid=1):
        r0, c0 = to_px(bb[0][0], bb[0][1])
        r1, c1 = to_px(bb[1][0], bb[1][1])
        r0, r1 = sorted((max(0, min(res - 1, r0)), max(0, min(res - 1, r1))))
        c0, c1 = sorted((max(0, min(res - 1, c0)), max(0, min(res - 1, c1))))
        for w in range(wid):
            top[min(res - 1, r0 + w), c0:c1 + 1, :3] = col
            top[max(0, r1 - w), c0:c1 + 1, :3] = col
            top[r0:r1 + 1, min(res - 1, c0 + w), :3] = col
            top[r0:r1 + 1, max(0, c1 - w), :3] = col

    for e in plan["elements"]:
        box(e["bbox_m"], (0.9, 0.1, 0.1) if e.get("hero") else (0.2, 0.4, 0.95), 2 if e.get("hero") else 1)
    at = Vector(plan["camera"]["look_at"])
    for t in np.linspace(0, 1, 200):
        q = cpos.lerp(at, t)
        r, c = to_px(q.x, q.y)
        if 0 <= r < res and 0 <= c < res:
            top[max(0, r - 1):r + 2, max(0, c - 1):c + 2, :3] = (0.1, 0.7, 0.2)
    r, c = to_px(cpos.x, cpos.y)
    top[max(0, r - 5):r + 6, max(0, c - 5):c + 6, :3] = (0.1, 0.7, 0.2)
    camimg, _, _ = _load_rgba(cam_path)
    os.remove(cam_path)
    os.remove(top_path)
    hgt = max(camimg.shape[0], top.shape[0])

    def pad(im):
        o = np.ones((hgt, im.shape[1], 4), dtype=np.float32)
        o[hgt - im.shape[0]:] = im
        return o

    sheet = np.concatenate([pad(camimg), np.ones((hgt, 10, 4), np.float32), pad(top)], axis=1)
    out = os.path.join(sdir, f"{label}.png")
    _save_rgba(out, sheet)
    return {"path": _p(out), "layout": "left: plan camera view; right: top-down map (up = +Y), blue = element "
            "boxes, red = hero, green = camera and its line of sight",
            "caption": f"left: perspective through the plan camera, lens {cam.data.lens:.0f} mm; right: "
                       + bf.caption([{"label": "top", "camera": rv.get("camera")}])}


# --------------------------------------------------------------------------
# step sheets: what the modeler looks at after every phase
# --------------------------------------------------------------------------

def step_sheet(run_id, label, names, res=380):
    """Four Workbench views (front, side, top, 3/4) in one image.

    Front and side carry the target outline (reference or blueprint) in red,
    so drift from the plan is visible at a glance. Saved under run_dir/steps/.
    """
    bf = _bf()
    plan = None
    try:
        plan = _load_plan(run_id)
    except RuntimeError:
        pass
    objs = bf._objects(names)
    center, radius, mn, mx = bf._world_bbox(objs)
    if plan:
        pmn, pmx = _plan_bbox(plan)
        mn2 = Vector((min(mn.x, pmn.x), min(mn.y, pmn.y), min(mn.z, pmn.z)))
        mx2 = Vector((max(mx.x, pmx.x), max(mx.y, pmx.y), max(mx.z, pmx.z)))
        center, radius = (mn2 + mx2) / 2, max((mx2 - mn2).length / 2, 1e-3)
    sdir = bf.run_dir(run_id, "steps")
    panels, cams = [], []
    for v, key in (("FRONT", "front"), ("LEFT", "side"), ("TOP", "top"), ("PERSP", None)):
        path = os.path.join(sdir, f"_{label}_{v.lower()}.png")
        rv = bf.render_view(path, names, v, engine="BLENDER_WORKBENCH", res=res, samples=8,
                            center=tuple(center), radius=radius)
        cams.append({"label": key or "3/4", "camera": rv.get("camera")})
        px, _, _ = _load_rgba(path)
        os.remove(path)
        a = px[:, :, 3:4]
        px[:, :, :3] = px[:, :, :3] * a + (1.0 - a)  # flatten onto white: a transparent film would hide the outline
        px[:, :, 3] = 1.0
        if plan and key in ("front", "side"):
            right, up, _ = _view_axes(key)
            scale = radius * 2.3
            ch, cv = center.dot(right), center.dot(up)
            g = _Grid(ch - scale / 2, ch + scale / 2, cv - scale / 2, cv + scale / 2, res=res, margin=0.0)
            g.w = g.h = res
            g.px = scale / res
            g.h0, g.v0 = ch - scale / 2, cv - scale / 2
            for p in plan.get("parts", []):  # planned part boxes, thin blue
                bb = p.get("bbox_m")
                if not bb:
                    continue
                h0, h1, v0, v1 = _project_extent(key, Vector(bb[0]), Vector(bb[1]))
                c0 = int((h0 - g.h0) / g.px); c1 = int((h1 - g.h0) / g.px)
                r0 = int((v0 - g.v0) / g.px); r1 = int((v1 - g.v0) / g.px)
                c0, c1 = max(0, min(res - 1, c0)), max(0, min(res - 1, c1))
                r0, r1 = max(0, min(res - 1, r0)), max(0, min(res - 1, r1))
                for rr in (r0, r1):
                    px[rr, c0:c1 + 1, :3] = (0.2, 0.4, 0.95)
                for cc in (c0, c1):
                    px[r0:r1 + 1, cc, :3] = (0.2, 0.4, 0.95)
            target, _ = _target_mask(run_id, plan, key, g)
            if target is not None and target.shape == px.shape[:2]:
                edge = target & ~_erode(target)
                edge = _dilate(edge)
                px[edge, 0], px[edge, 1], px[edge, 2] = 0.9, 0.1, 0.1
        panels.append(px)
    top = np.concatenate([panels[0], panels[1]], axis=1)
    bottom = np.concatenate([panels[2], panels[3]], axis=1)
    sheet = np.concatenate([bottom, top], axis=0)  # Blender images are stored bottom-up
    out = os.path.join(sdir, f"{label}.png")
    _save_rgba(out, sheet)
    _write_journal(f"- step_sheet({label}) -> {_p(out)}")
    return {"path": _p(out), "layout": "top-left front, top-right side, bottom-left top, bottom-right 3/4; "
                                       "red = target outline, blue = planned part boxes",
            "caption": bf.caption(cams)}
