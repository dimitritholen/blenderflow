"""blenderflow asset helper: textures that survive export, and the export itself.

Load it next to bf_blender (the build skill's loader does this):

    spec = importlib.util.spec_from_file_location("bf_assets", r"<path to this file>")
    bfa = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfa)
    bpy.app.driver_namespace["bfa"] = bfa

What it does:

* project_reference: paint the imported front/side reference images onto an
  object's UVs (camera-style projection, blended by surface direction), baked
  into one image texture.
* bake_material: bake whatever a material does (procedural nodes, several slots)
  into image textures (base colour, roughness, metallic, normal) and optionally
  swap in a simple game material that uses only those images.
* bake_from_high: bake the geometric detail of a high-poly source onto a
  low-poly mesh's UVs (tangent-space normal map, ambient occlusion), and wire
  the maps into the low-poly material.
* game_report: is this ready for a game engine? Transforms, triangle budget,
  material slots, image-only materials, UVs, a deform-only bone hierarchy,
  influences per vertex, root bone.
* export_asset: FBX or glTF with engine presets, then re-imports the file into
  a scratch scene and reports what actually arrived.

Every function returns plain JSON-serialisable data. Nothing here saves the
.blend file. Images are written to <run_dir>/textures, <run_dir>/bake and
<run_dir>/export.
"""

import bpy
import bmesh
import importlib.util
import json
import math
import os
import time

from mathutils import Vector
from mathutils.bvhtree import BVHTree

_HERE = os.path.dirname(os.path.abspath(__file__))
TEMP_TAG = "bf_review_temp"


def _bf():
    bf = bpy.app.driver_namespace.get("bf")
    if bf is None:
        spec = importlib.util.spec_from_file_location("bf_blender", os.path.join(_HERE, "bf_blender.py"))
        bf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bf)
        bpy.app.driver_namespace["bf"] = bf
    return bf


def _p(path):
    return path.replace("\\", "/")


def _mesh(name):
    ob = bpy.data.objects.get(name)
    if ob is None or ob.type != 'MESH':
        raise ValueError(f"mesh object not found: {name}")
    return ob


def _need_uv(ob):
    if not ob.data.uv_layers:
        raise RuntimeError(f"{ob.name} has no UV map: unwrap it first (the texturer owns UVs)")
    return ob.data.uv_layers.active.name


# --------------------------------------------------------------------------
# baking plumbing
# --------------------------------------------------------------------------

class _BakeSetup:
    """Switch to Cycles for a bake and restore everything afterwards."""

    def __enter__(self):
        sc = bpy.context.scene
        self.saved = (sc.render.engine, sc.cycles.samples, sc.cycles.device,
                      sc.render.bake.margin, sc.render.bake.use_selected_to_active,
                      sc.render.bake.use_pass_direct, sc.render.bake.use_pass_indirect,
                      sc.render.bake.use_pass_color, sc.cycles.use_denoising)
        sc.render.engine = 'CYCLES'
        sc.cycles.samples = 1
        sc.cycles.use_denoising = False
        sc.render.bake.margin = 16
        sc.render.bake.use_selected_to_active = False
        return self

    def __exit__(self, *exc):
        sc = bpy.context.scene
        (sc.render.engine, sc.cycles.samples, sc.cycles.device, sc.render.bake.margin,
         sc.render.bake.use_selected_to_active, sc.render.bake.use_pass_direct,
         sc.render.bake.use_pass_indirect, sc.render.bake.use_pass_color, sc.cycles.use_denoising) = self.saved
        return False


def _bake(ob, bake_type, image, samples=1):
    sc = bpy.context.scene
    sc.cycles.samples = samples
    if bake_type == 'DIFFUSE':
        sc.render.bake.use_pass_direct = False
        sc.render.bake.use_pass_indirect = False
        sc.render.bake.use_pass_color = True
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    if ob.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    with bpy.context.temp_override(object=ob, active_object=ob, selected_objects=[ob]):
        bpy.ops.object.bake(type=bake_type, margin=16, use_clear=True)


def _new_image(name, size, non_color=False, alpha=False):
    old = bpy.data.images.get(name)
    if old is not None:
        bpy.data.images.remove(old)
    img = bpy.data.images.new(name, size, size, alpha=alpha, float_buffer=False)
    if non_color:
        img.colorspace_settings.name = 'Non-Color'
    return img


def _save_image(img, path):
    img.filepath_raw = path
    img.file_format = 'PNG'
    img.save()
    return _p(path)


def _target_nodes(ob, img):
    """Put an active Image Texture node holding img into every material slot (bake target)."""
    added = []
    for slot in ob.material_slots:
        mat = slot.material
        if mat is None or mat.node_tree is None:
            continue
        nt = mat.node_tree
        n = nt.nodes.new('ShaderNodeTexImage')
        n.image = img
        n.name = n.label = "bf_bake_target"
        for x in nt.nodes:
            x.select = False
        n.select = True
        nt.nodes.active = n
        added.append((mat, n))
    if not added:
        raise RuntimeError(f"{ob.name} has no node material to bake")
    return added


def _remove_nodes(added):
    for mat, n in added:
        mat.node_tree.nodes.remove(n)


# --------------------------------------------------------------------------
# projection of reference images onto UVs
# --------------------------------------------------------------------------

def _ref_meta(run_id, view):
    path = os.path.join(_bf().run_dir(run_id, "reference"), f"{view}.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _view_axes(view):
    rot = _bf().VIEWS[{"front": "FRONT", "side": "LEFT"}[view]].to_matrix()
    return rot @ Vector((1, 0, 0)), rot @ Vector((0, 1, 0)), rot @ Vector((0, 0, -1))


def _projection_branch(nt, pos, meta, view):
    """Nodes that sample a reference image at the world position, as an orthographic projector."""
    right, up, look = _view_axes(view)
    img = bpy.data.images.load(meta["image"], check_existing=True)
    w, h = meta["mask_size_px"]
    sgn = -1.0 if meta.get("flip") else 1.0

    def dot(axis):
        n = nt.nodes.new('ShaderNodeVectorMath')
        n.operation = 'DOT_PRODUCT'
        nt.links.new(pos, n.inputs[0])
        n.inputs[1].default_value = tuple(axis)
        return n.outputs['Value']

    def affine(x, mul, add):
        m = nt.nodes.new('ShaderNodeMath')
        m.operation = 'MULTIPLY_ADD'
        nt.links.new(x, m.inputs[0])
        m.inputs[1].default_value = mul
        m.inputs[2].default_value = add
        return m.outputs[0]

    # u = (cx + sgn*(h - hc)/mpp) / w ; v = (bottom + (v - vmin)/mpp) / h
    u = affine(dot(right), sgn / (meta["m_per_px"] * w), (meta["cx_px"] - sgn * meta["h_center_m"] / meta["m_per_px"]) / w)
    v = affine(dot(up), 1.0 / (meta["m_per_px"] * h), (meta["bottom_px"] - meta["v_min_m"] / meta["m_per_px"]) / h)
    comb = nt.nodes.new('ShaderNodeCombineXYZ')
    nt.links.new(u, comb.inputs[0])
    nt.links.new(v, comb.inputs[1])
    tex = nt.nodes.new('ShaderNodeTexImage')
    tex.image = img
    tex.extension = 'EXTEND'
    nt.links.new(comb.outputs[0], tex.inputs['Vector'])
    return tex.outputs['Color'], look


def project_reference(run_id, name, size=1024, views=("front", "side"), sharpness=4.0):
    """Bake the imported reference images onto the object's UVs as one colour texture.

    Each surface point takes its colour from the view it faces most: front for
    surfaces facing the front camera (and, mirrored, the back), side for the
    flanks. sharpness controls how quickly the views cross-fade. Areas that no
    view sees well (undersides, deep crevices) come out smeared: paint or fill
    them in the material afterwards. Needs UVs and imported references
    (bfm.reference_import). Returns the image path.
    """
    ob = _mesh(name)
    _need_uv(ob)
    metas = {v: _ref_meta(run_id, v) for v in views}
    metas = {v: m for v, m in metas.items() if m}
    if not metas:
        raise RuntimeError("no imported references: run bfm.reference_import first")
    mat = bpy.data.materials.new("bf_projection_tmp")
    mat[TEMP_TAG] = True
    nt = mat.node_tree
    nt.nodes.clear()
    geo = nt.nodes.new('ShaderNodeNewGeometry')
    pos, nrm = geo.outputs['Position'], geo.outputs['Normal']
    weighted, wsum = None, None
    for v, meta in metas.items():
        col, look = _projection_branch(nt, pos, meta, v)
        d = nt.nodes.new('ShaderNodeVectorMath')
        d.operation = 'DOT_PRODUCT'
        nt.links.new(nrm, d.inputs[0])
        d.inputs[1].default_value = tuple(look)
        a = nt.nodes.new('ShaderNodeMath')
        a.operation = 'ABSOLUTE'
        nt.links.new(d.outputs['Value'], a.inputs[0])
        pw = nt.nodes.new('ShaderNodeMath')
        pw.operation = 'POWER'
        nt.links.new(a.outputs[0], pw.inputs[0])
        pw.inputs[1].default_value = sharpness
        sc = nt.nodes.new('ShaderNodeVectorMath')
        sc.operation = 'SCALE'
        nt.links.new(col, sc.inputs[0])
        nt.links.new(pw.outputs[0], sc.inputs['Scale'])
        if weighted is None:
            weighted, wsum = sc.outputs[0], pw.outputs[0]
        else:
            add = nt.nodes.new('ShaderNodeVectorMath')
            add.operation = 'ADD'
            nt.links.new(weighted, add.inputs[0])
            nt.links.new(sc.outputs[0], add.inputs[1])
            ws = nt.nodes.new('ShaderNodeMath')
            ws.operation = 'ADD'
            nt.links.new(wsum, ws.inputs[0])
            nt.links.new(pw.outputs[0], ws.inputs[1])
            weighted, wsum = add.outputs[0], ws.outputs[0]
    eps = nt.nodes.new('ShaderNodeMath')
    eps.operation = 'MAXIMUM'
    nt.links.new(wsum, eps.inputs[0])
    eps.inputs[1].default_value = 1e-4
    inv = nt.nodes.new('ShaderNodeMath')
    inv.operation = 'DIVIDE'
    inv.inputs[0].default_value = 1.0
    nt.links.new(eps.outputs[0], inv.inputs[1])
    norm = nt.nodes.new('ShaderNodeVectorMath')
    norm.operation = 'SCALE'
    nt.links.new(weighted, norm.inputs[0])
    nt.links.new(inv.outputs[0], norm.inputs['Scale'])
    emit = nt.nodes.new('ShaderNodeEmission')
    nt.links.new(norm.outputs[0], emit.inputs['Color'])
    outn = nt.nodes.new('ShaderNodeOutputMaterial')
    nt.links.new(emit.outputs[0], outn.inputs['Surface'])
    img = _new_image(f"{ob.name}_projected", size)
    tgt = nt.nodes.new('ShaderNodeTexImage')
    tgt.image = img
    nt.nodes.active = tgt

    saved = [s.material for s in ob.material_slots]
    if not ob.material_slots:
        ob.data.materials.append(None)
    try:
        for s in ob.material_slots:
            s.material = mat
        with _BakeSetup():
            _bake(ob, 'EMIT', img)
        path = _save_image(img, os.path.join(_bf().run_dir(run_id, "textures"), f"{ob.name}_projected.png"))
    finally:
        if saved:
            for s, m in zip(ob.material_slots, saved):
                s.material = m
        else:
            ob.data.materials.clear()
        bpy.data.materials.remove(mat)
    return {"image": path, "image_name": img.name, "views": list(metas), "size": size,
            "next": "use it as Base Color in the object's material; fix unseen areas (undersides, crevices)"}


# --------------------------------------------------------------------------
# baking procedural / multi-slot materials to images
# --------------------------------------------------------------------------

_MAPS = {
    "base_color": ('DIFFUSE', False),
    "roughness": ('ROUGHNESS', True),
    "normal": ('NORMAL', True),
    "emission": ('EMIT', False),
}


def bake_material(run_id, name, maps=("base_color", "roughness", "normal"), size=1024, make_game_material=True,
                  samples=4):
    """Bake an object's materials (all slots) into image textures, for export to a game engine.

    maps: base_color, roughness, normal, emission, metallic. metallic is baked by
    routing the Metallic input to emission for the bake. With make_game_material
    the object gets one new material "<name>_baked" that uses only the baked
    images (the old slots are kept on the mesh data as unused materials so you
    can compare; remove them before export). Needs UVs without overlap.
    """
    ob = _mesh(name)
    uv = _need_uv(ob)
    tdir = _bf().run_dir(run_id, "textures")
    out = {}
    with _BakeSetup():
        for m in maps:
            img = _new_image(f"{ob.name}_{m}", size, non_color=(m != "base_color" and m != "emission"))
            added = _target_nodes(ob, img)
            try:
                if m == "metallic":
                    rewired = _route_input_to_emission(ob, "Metallic")
                    try:
                        _bake(ob, 'EMIT', img, samples)
                    finally:
                        _undo_reroute(rewired)
                else:
                    _bake(ob, _MAPS[m][0], img, samples)
            finally:
                _remove_nodes(added)
            out[m] = _save_image(img, os.path.join(tdir, f"{ob.name}_{m}.png"))
    result = {"object": ob.name, "uv_map": uv, "maps": out, "size": size}
    if make_game_material:
        result["material"] = game_material(ob.name, out)
    return result


def _route_input_to_emission(ob, input_name):
    """Temporarily feed a Principled input into the material output as emission (to bake it)."""
    saved = []
    for slot in ob.material_slots:
        mat = slot.material
        if not mat or not mat.node_tree:
            continue
        nt = mat.node_tree
        outn = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
        bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if not outn or not bsdf:
            continue
        old = [l.from_socket for l in nt.links if l.to_socket == outn.inputs['Surface']]
        emit = nt.nodes.new('ShaderNodeEmission')
        src = bsdf.inputs[input_name]
        if src.is_linked:
            nt.links.new(src.links[0].from_socket, emit.inputs['Color'])
        else:
            v = src.default_value
            emit.inputs['Color'].default_value = (v, v, v, 1.0)
        nt.links.new(emit.outputs[0], outn.inputs['Surface'])
        saved.append((nt, outn, emit, old))
    return saved


def _undo_reroute(saved):
    for nt, outn, emit, old in saved:
        nt.nodes.remove(emit)
        if old:
            nt.links.new(old[0], outn.inputs['Surface'])


def game_material(name, maps):
    """Replace the object's materials with one Principled material that only uses image textures."""
    ob = _mesh(name)
    mat = bpy.data.materials.new(f"{ob.name}_baked")
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')

    def tex(path, non_color):
        n = nt.nodes.new('ShaderNodeTexImage')
        n.image = bpy.data.images.load(path, check_existing=True)
        if non_color:
            n.image.colorspace_settings.name = 'Non-Color'
        return n

    if "base_color" in maps:
        nt.links.new(tex(maps["base_color"], False).outputs['Color'], bsdf.inputs['Base Color'])
    if "roughness" in maps:
        nt.links.new(tex(maps["roughness"], True).outputs['Color'], bsdf.inputs['Roughness'])
    if "metallic" in maps:
        nt.links.new(tex(maps["metallic"], True).outputs['Color'], bsdf.inputs['Metallic'])
    if "normal" in maps:
        nm = nt.nodes.new('ShaderNodeNormalMap')
        nt.links.new(tex(maps["normal"], True).outputs['Color'], nm.inputs['Color'])
        nt.links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
    if "emission" in maps:
        nt.links.new(tex(maps["emission"], False).outputs['Color'], bsdf.inputs['Emission Color'])
        bsdf.inputs['Emission Strength'].default_value = 1.0
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    return mat.name


# --------------------------------------------------------------------------
# high-to-low baking: geometric detail of a high-poly copy onto the low-poly mesh
# --------------------------------------------------------------------------

HIGH_TAG = "bf_bake_high"  # name prefix of the nodes bake_from_high wires into a material
GLTF_GROUP = "glTF Material Output"  # the node group the glTF exporter reads occlusion from
UV_OVERLAP_MAX_PCT = 1.0  # bake_from_high refuses a low mesh with more UV overlap than this
_HIGH_MAPS = {"normal": 'NORMAL', "ao": 'AO'}


def _world_bm(ob, dg):
    bm = bmesh.new()
    bm.from_object(ob, dg)
    bm.transform(ob.matrix_world)
    bm.normal_update()
    return bm


def _auto_extrusion(highs, low, dg, max_samples=20000):
    """(extrusion, max_ray_distance, stats) from how far the high surface lies off the low one.

    Samples up to max_samples vertices of the evaluated high meshes (world space) and finds
    the nearest point on the evaluated low mesh; the sign of the offset along that face's
    normal says whether the high vertex lies outside (+) or inside (-) the low surface.
    extrusion = 1.1 x the 99th percentile of the outside distances + 0.2% of the low's bbox
    diagonal (the cage clears the bumps; a few stray vertices do not inflate it);
    max_ray_distance = extrusion + 1.1 x the 99th percentile of the inside distances + the
    same margin (rays start on the cage and must reach detail carved into the low surface).
    """
    lbm = _world_bm(low, dg)
    try:
        tree = BVHTree.FromBMesh(lbm)
        cos = [v.co for v in lbm.verts]
        mn = Vector([min(c[k] for c in cos) for k in range(3)])
        mx = Vector([max(c[k] for c in cos) for k in range(3)])
    finally:
        lbm.free()
    diag = (mx - mn).length or 1.0
    out_d, in_d = [], []
    for h in highs:
        hbm = _world_bm(h, dg)
        try:
            hbm.verts.ensure_lookup_table()
            n = len(hbm.verts)
            step = max(1, n // max(1, max_samples // len(highs)))
            for i in range(0, n, step):
                p = hbm.verts[i].co
                loc, nrm, _, dist = tree.find_nearest(p)
                if loc is None:
                    continue
                (out_d if (p - loc).dot(nrm) >= 0 else in_d).append(dist)
        finally:
            hbm.free()

    def p99(xs):
        xs = sorted(xs)
        return xs[int(0.99 * (len(xs) - 1))] if xs else 0.0

    margin = 0.002 * diag
    extrusion = 1.1 * p99(out_d) + margin
    ray = extrusion + 1.1 * p99(in_d) + margin
    stats = {"samples": len(out_d) + len(in_d), "outside_p99_m": round(p99(out_d), 5),
             "inside_p99_m": round(p99(in_d), 5), "low_diag_m": round(diag, 4)}
    return extrusion, ray, stats


def _layer_collection(lc, coll):
    if lc.collection == coll:
        return lc
    for c in lc.children:
        hit = _layer_collection(c, coll)
        if hit is not None:
            return hit
    return None


class _Bakeable:
    """Make objects (a high copy hidden from render in an <Asset>_high collection, the low
    object) visible and selectable for a selected-to-active bake; restore all of it after,
    with the selection and the active object."""

    def __init__(self, objs):
        self.objs = objs

    def __enter__(self):
        vl = bpy.context.view_layer
        self.sel = [o for o in vl.objects if o.select_get()]
        self.active = vl.objects.active
        self.coll_state = []
        for c in {c for o in self.objs for c in o.users_collection}:
            lc = _layer_collection(vl.layer_collection, c)
            self.coll_state.append((c, c.hide_render, c.hide_viewport, lc,
                                    (lc.exclude, lc.hide_viewport) if lc else None))
            c.hide_render = c.hide_viewport = False
            if lc is not None:
                lc.exclude = False
                lc.hide_viewport = False
        self.obj_state = [(o, o.hide_render, o.hide_viewport, o.hide_select, o.hide_get()) for o in self.objs]
        for o in self.objs:
            o.hide_render = o.hide_viewport = o.hide_select = False
            o.hide_set(False)
        return self

    def __exit__(self, *exc):
        for o, hr, hv, hs, hidden in self.obj_state:
            o.hide_render, o.hide_viewport, o.hide_select = hr, hv, hs
            try:
                o.hide_set(hidden)
            except RuntimeError:
                pass
        for c, hr, hv, lc, ls in self.coll_state:
            c.hide_render, c.hide_viewport = hr, hv
            if lc is not None:
                lc.exclude, lc.hide_viewport = ls
        vl = bpy.context.view_layer
        for o in vl.objects:
            o.select_set(o in self.sel)
        vl.objects.active = self.active
        return False


def _gltf_group():
    """The glTF exporter's settings group with an Occlusion input (created when missing)."""
    ng = bpy.data.node_groups.get(GLTF_GROUP)
    if ng is None:
        ng = bpy.data.node_groups.new(GLTF_GROUP, 'ShaderNodeTree')
    if not any(i.item_type == 'SOCKET' and i.name == "Occlusion" for i in ng.interface.items_tree):
        ng.interface.new_socket("Occlusion", in_out='INPUT', socket_type='NodeSocketFloat')
    return ng


def _drop_high_nodes(nt, maps):
    """Remove the nodes an earlier bake_from_high wired for these maps (named HIGH_TAG_<map>_*)."""
    for n in [n for n in nt.nodes if any(n.name.startswith(f"{HIGH_TAG}_{m}_") for m in maps)]:
        nt.nodes.remove(n)


def _wire_high_maps(ob, maps, uv):
    """Wire baked maps into every material of ob; returns (material names, warnings).

    Nodes are named HIGH_TAG_<map>_* and a rerun replaces those of the maps it bakes. normal: Image (Non-Color) -> Normal
    Map (tangent space, the bake's UV map) -> the Principled Normal input. ao: Image
    (Non-Color) -> Separate Color R -> the Occlusion input of a "glTF Material Output" group
    node, which the glTF exporter writes as occlusionTexture and Blender's render ignores. AO
    is not multiplied into base colour: that would bake shadow into the albedo and darken it
    twice in an engine with its own AO. FBX has no AO slot: wire the PNG in the engine.
    """
    warnings, done = [], []
    for slot in ob.material_slots:
        mat = slot.material
        if mat is None or mat.node_tree is None or mat.name in done:
            continue
        done.append(mat.name)
        nt = mat.node_tree
        _drop_high_nodes(nt, maps)
        bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if bsdf is None:
            warnings.append(f"{mat.name}: no Principled BSDF, maps not wired")
            continue

        def node(kind, tag, x, y):
            n = nt.nodes.new(kind)
            n.name = n.label = f"{HIGH_TAG}_{tag}"
            n.location = (bsdf.location.x + x, bsdf.location.y + y)
            return n

        def tex(path, tag, y):
            n = node('ShaderNodeTexImage', tag, -700, y)
            n.image = bpy.data.images.load(path, check_existing=True)
            n.image.colorspace_settings.name = 'Non-Color'
            return n

        if "normal" in maps:
            if bsdf.inputs['Normal'].is_linked:
                warnings.append(f"{mat.name}: replaced the link into Normal with the baked normal map")
            nm = node('ShaderNodeNormalMap', "normal_map", -300, -500)
            nm.space = 'TANGENT'
            nm.uv_map = uv
            nt.links.new(tex(maps["normal"], "normal_image", -500).outputs['Color'], nm.inputs['Color'])
            nt.links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
        if "ao" in maps:
            sep = node('ShaderNodeSeparateColor', "ao_split", -300, -800)
            nt.links.new(tex(maps["ao"], "ao_image", -800).outputs['Color'], sep.inputs['Color'])
            grp = node('ShaderNodeGroup', "ao_gltf", 0, -800)
            grp.node_tree = _gltf_group()
            nt.links.new(sep.outputs[0], grp.inputs['Occlusion'])
    return done, warnings


def bake_from_high(run_id, high, low, maps=("normal", "ao"), size=2048, extrusion=None, max_ray_distance=None,
                   cage=None, margin=16, make_game_material=True, label=None, samples=16):
    """Bake the geometric detail of a high-poly source onto a low-poly mesh's UVs (Cycles,
    selected to active), for a game target.

    high: the high-poly object, or a list of them. Convention: ``<Asset>_high`` or
    ``<Asset>_<part>_high`` in an ``<Asset>_high`` collection, hidden from render; the bake
    makes it visible and hides it again. low: the low-poly object; it bakes into its active
    UV map. maps: "normal" (tangent space, OpenGL convention with +Y green, as glTF, Unity and
    Godot read it; Unreal wants green flipped; Non-Color) and "ao" (ambient occlusion of the
    high geometry, Non-Color). samples: Cycles samples per pixel (AO is noisy below ~16).

    extrusion and max_ray_distance (metres): None derives them from the meshes (see
    _auto_extrusion: the 99th percentile of how far the high surface lies outside, and
    inside, the low surface, plus 10% and a small margin). A given extrusion without a
    max_ray_distance keeps the derived inward reach on top of it. cage: an optional cage object
    (Cycles then ignores extrusion). Extrusion works in the low object's space, so the low
    should have applied scale (warning otherwise).

    Refuses (ok false, nothing baked) when the low mesh has no UV map, its UV islands overlap
    more than UV_OVERLAP_MAX_PCT % of the UV area (bf.uv_report), it has no faces, or it is
    also a high object. A low without a material gets "<low>_baked".
    PNGs go to <run_dir>/bake/<label or low>_<map>.png (images "<label or low>_<map>_from_high",
    so they never replace bake_material's "<low>_<map>"). make_game_material wires them into
    the low's material(s) (see _wire_high_maps: a Normal Map node; AO into the glTF occlusion
    slot, which game_report accepts). Run it after bake_material, which replaces the
    materials; leave "normal" out of bake_material's maps then, or this normal map replaces
    its link. A rerun replaces its own nodes for the maps it bakes. Render engine, samples and the bake settings
    are restored afterwards, and so are the selection and the visibility of every object and
    collection it touched.
    Returns {ok, maps: {name: path}, size, extrusion, max_ray_distance, seconds, warnings,
    materials, extrusion_stats}; with ok false also ``error``.
    """
    t0 = time.time()
    lo = _mesh(low)
    highs = [_mesh(n) for n in ([high] if isinstance(high, str) else high)]
    cage_ob = _mesh(cage) if cage else None
    bad = [m for m in maps if m not in _HIGH_MAPS]
    if bad:
        raise ValueError(f"unknown maps {bad}: use {sorted(_HIGH_MAPS)}")
    warnings = []

    def refuse(why):
        return {"ok": False, "error": why, "maps": {}, "size": size, "extrusion": None,
                "seconds": round(time.time() - t0, 2), "warnings": warnings}

    if lo in highs:
        return refuse(f"{lo.name} is both the high and the low object")
    if not len(lo.data.polygons):
        return refuse(f"{lo.name} has no faces")
    if not lo.data.uv_layers:
        return refuse(f"{lo.name} has no UV map: unwrap it first (the texturer owns UVs)")
    uvr = _bf().uv_report([lo.name])[0]
    if uvr.get("overlap_pct_of_uv_area", 0) > UV_OVERLAP_MAX_PCT:
        return refuse(f"{lo.name}: UV islands overlap {uvr['overlap_pct_of_uv_area']}% of the UV area "
                      f"(at most {UV_OVERLAP_MAX_PCT}%): a bake writes overlapping islands twice")
    if uvr.get("out_of_bounds_faces"):
        warnings.append(f"{lo.name}: {uvr['out_of_bounds_faces']} faces outside UV 0..1 bake nowhere")
    if any(abs(s - 1) > 1e-4 for s in lo.scale):
        warnings.append(f"{lo.name}: unapplied scale {[round(s, 4) for s in lo.scale]}: extrusion is in its "
                        "local space, apply scale first")
    uv = lo.data.uv_layers.active.name
    stats = None
    if extrusion is None or max_ray_distance is None:
        auto_e, auto_r, stats = _auto_extrusion(highs, lo, bpy.context.evaluated_depsgraph_get())
        if max_ray_distance is None:  # rays start on the (given or derived) cage: keep the inward reach
            max_ray_distance = (auto_e if extrusion is None else extrusion) + (auto_r - auto_e)
        if extrusion is None:
            extrusion = auto_e
    if not any(s.material for s in lo.material_slots):
        mat = bpy.data.materials.get(f"{lo.name}_baked") or bpy.data.materials.new(f"{lo.name}_baked")
        lo.data.materials.clear()
        lo.data.materials.append(mat)
        warnings.append(f"{lo.name} had no material: added {mat.name}")
    # An earlier bake's image node must not read the image this bake writes.
    for slot in lo.material_slots:
        if slot.material and slot.material.node_tree:
            _drop_high_nodes(slot.material.node_tree, maps)
    bdir = _bf().run_dir(run_id, "bake")
    base = label or lo.name
    sc = bpy.context.scene
    bk = sc.render.bake
    saved = {k: getattr(bk, k) for k in ("cage_extrusion", "max_ray_distance", "use_cage", "cage_object",
                                         "normal_space", "normal_r", "normal_g", "normal_b", "use_clear",
                                         "target")}
    sel = highs + [lo]
    out = {}
    try:
        with _BakeSetup(), _Bakeable(sel + ([cage_ob] if cage_ob else [])):
            sc.cycles.samples = samples
            bk.margin = margin
            vl = bpy.context.view_layer
            for o in vl.objects:
                o.select_set(o in sel)
            vl.objects.active = lo
            for m in maps:
                img = _new_image(f"{base}_{m}_from_high", size, non_color=True)  # not bake_material's
                added = _target_nodes(lo, img)
                try:
                    with bpy.context.temp_override(object=lo, active_object=lo, selected_objects=sel,
                                                   selected_editable_objects=sel):
                        bpy.ops.object.bake(type=_HIGH_MAPS[m], use_selected_to_active=True,
                                            cage_extrusion=extrusion, max_ray_distance=max_ray_distance,
                                            use_cage=cage_ob is not None,
                                            cage_object=cage_ob.name if cage_ob else "",
                                            normal_space='TANGENT', normal_r='POS_X', normal_g='POS_Y',
                                            normal_b='POS_Z', margin=margin, use_clear=True,
                                            target='IMAGE_TEXTURES')
                finally:
                    _remove_nodes(added)
                out[m] = _save_image(img, os.path.join(bdir, f"{base}_{m}.png"))
    finally:
        for k, v in saved.items():
            setattr(bk, k, v)
    result = {"ok": True, "object": lo.name, "high": [h.name for h in highs], "uv_map": uv, "maps": out,
              "size": size, "extrusion": round(extrusion, 5), "max_ray_distance": round(max_ray_distance, 5),
              "extrusion_stats": stats, "warnings": warnings}
    if make_game_material:
        result["materials"], w = _wire_high_maps(lo, out, uv)
        warnings += w
    result["seconds"] = round(time.time() - t0, 2)
    return result


# --------------------------------------------------------------------------
# game readiness
# --------------------------------------------------------------------------

_IMAGE_SAFE = {'TEX_IMAGE', 'BSDF_PRINCIPLED', 'OUTPUT_MATERIAL', 'NORMAL_MAP', 'UVMAP', 'MAPPING', 'TEX_COORD',
               'SEPARATE_COLOR', 'SEPARATE_RGB', 'FRAME', 'REROUTE'}


def _gltf_settings(nd):
    """The glTF exporter's settings group node (the occlusion slot): it exports, it is not procedural."""
    return (nd.type == 'GROUP' and nd.node_tree is not None
            and nd.node_tree.name.startswith((GLTF_GROUP, "glTF Settings")))


def game_report(names, armature=None, budget_tris=None, max_influences=4, max_materials=2, max_bones=None):
    """Check that meshes and a rig will survive export to a game engine.

    Reports per mesh: triangles, applied transforms, UVs, material count, and
    nodes that do not export (procedural textures). For the armature: deform
    bones, a single root, deform bones that hang under non-deform bones (they
    lose their parent when only deform bones export), influences per vertex,
    and unweighted vertices. issues lists what blocks a clean export.
    """
    bf = _bf()
    issues, meshes = [], []
    total_tris = 0
    dg = bpy.context.evaluated_depsgraph_get()
    for n in names:
        ob = _mesh(n)
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            tris = sum(len(p.vertices) - 2 for p in me.polygons)
        finally:
            ev.to_mesh_clear()
        total_tris += tris
        row = {"object": ob.name, "tris": tris, "uv_maps": [u.name for u in ob.data.uv_layers],
               "materials": [s.material.name if s.material else None for s in ob.material_slots],
               "scale": [round(s, 4) for s in ob.scale], "rotation_deg": [round(math.degrees(r), 2) for r in ob.rotation_euler]}
        if not ob.data.uv_layers:
            issues.append(f"{ob.name}: no UV map")
        if any(abs(s - 1) > 1e-4 for s in ob.scale) or any(abs(r) > 1e-4 for r in ob.rotation_euler):
            issues.append(f"{ob.name}: unapplied scale or rotation")
        if len([m for m in row["materials"] if m]) > max_materials:
            issues.append(f"{ob.name}: {len(row['materials'])} materials (game target allows {max_materials}): bake to one")
        bad_nodes = set()
        for s in ob.material_slots:
            if s.material and s.material.node_tree:
                for nd in s.material.node_tree.nodes:
                    if nd.type not in _IMAGE_SAFE and not _gltf_settings(nd):
                        bad_nodes.add(f"{s.material.name}:{nd.type}")
        if bad_nodes:
            row["non_exportable_nodes"] = sorted(bad_nodes)[:12]
            issues.append(f"{ob.name}: material uses nodes engines ignore ({len(bad_nodes)}): bake_material first")
        if not any(s.material for s in ob.material_slots):
            issues.append(f"{ob.name}: no material")
        mods = [m.type for m in ob.modifiers if m.type not in ('ARMATURE',)]
        if mods:
            row["modifiers_applied_on_export"] = mods
        meshes.append(row)
    if budget_tris and total_tris > budget_tris:
        issues.append(f"{total_tris} triangles over the budget of {budget_tris}")
    rig = None
    if armature:
        arm = bpy.data.objects.get(armature)
        if arm is None or arm.type != 'ARMATURE':
            raise ValueError(f"armature not found: {armature}")
        bones = arm.data.bones
        deform = [b for b in bones if b.use_deform]
        roots = [b.name for b in deform if b.parent is None]
        orphaned = [b.name for b in deform if b.parent is not None and not b.parent.use_deform]
        rig = {"armature": arm.name, "bones": len(bones), "deform_bones": len(deform), "deform_roots": roots,
               "deform_under_non_deform": orphaned[:20]}
        if len(roots) != 1:
            issues.append(f"{arm.name}: {len(roots)} deform roots {roots[:5]}: game rigs need one root bone")
        if orphaned:
            issues.append(f"{arm.name}: {len(orphaned)} deform bones hang under control bones and lose their parent "
                          f"when only deform bones export (e.g. {orphaned[:3]})")
        if max_bones and len(deform) > max_bones:
            issues.append(f"{arm.name}: {len(deform)} deform bones over the limit of {max_bones}")
        if any(abs(s - 1) > 1e-4 for s in arm.scale):
            issues.append(f"{arm.name}: unapplied armature scale")
        names_deform = {b.name for b in deform}
        over, unweighted = 0, 0
        for n in names:
            ob = _mesh(n)
            if not any(m.type == 'ARMATURE' and m.object == arm for m in ob.modifiers):
                issues.append(f"{ob.name}: not bound to {arm.name} (no Armature modifier)")
                continue
            gi = {g.index: g.name for g in ob.vertex_groups if g.name in names_deform}
            for v in ob.data.vertices:
                ws = [g.weight for g in v.groups if g.group in gi and g.weight > 1e-4]
                if not ws:
                    unweighted += 1
                elif len(ws) > max_influences:
                    over += 1
        rig.update({"verts_over_influence_limit": over, "unweighted_verts": unweighted})
        if over:
            issues.append(f"{over} vertices have more than {max_influences} bone influences: limit and normalize")
        if unweighted:
            issues.append(f"{unweighted} vertices have no deform weight")
        ad = arm.animation_data
        rig["actions"] = sorted(a.name for a in bpy.data.actions)
    return {"ready": not issues, "issues": issues, "total_tris": total_tris, "meshes": meshes, "rig": rig}


# --------------------------------------------------------------------------
# export, with a re-import check
# --------------------------------------------------------------------------

PRESETS = {
    "unity": {"format": "fbx", "axis_forward": "-Z", "axis_up": "Y", "apply_scale_options": "FBX_SCALE_UNITS"},
    "unreal": {"format": "fbx", "axis_forward": "-Y", "axis_up": "Z", "apply_scale_options": "FBX_SCALE_NONE"},
    "godot": {"format": "glb"},
    "generic": {"format": "glb"},
}


def export_asset(run_id, names, armature=None, engine="generic", fmt=None, animations=True):
    """Export meshes (and their armature and actions) for a game engine, then verify by re-importing.

    engine: unity | unreal | godot | generic. FBX exports deform bones only and
    no leaf bones; glTF exports deform bones only. The file goes to
    <run_dir>/export/. The check imports it into a scratch scene and reports
    meshes, triangles, bones, materials, images and animations that arrived,
    then removes the scratch data again.
    """
    preset = dict(PRESETS.get(engine, PRESETS["generic"]))
    fmt = fmt or preset.pop("format")
    preset.pop("format", None)
    objs = [_mesh(n) for n in names]
    if armature:
        objs.append(bpy.data.objects[armature])
    base = objs[0].name if objs else "asset"
    path = os.path.join(_bf().run_dir(run_id, "export"), f"{base}.{ 'fbx' if fmt == 'fbx' else 'glb'}")
    sel_before = [o for o in bpy.context.view_layer.objects if o.select_get()]
    active_before = bpy.context.view_layer.objects.active
    try:
        for o in bpy.context.view_layer.objects:
            o.select_set(False)
        for o in objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = objs[0]
        if fmt == "fbx":
            bpy.ops.export_scene.fbx(filepath=path, use_selection=True, object_types={'MESH', 'ARMATURE'},
                                     use_armature_deform_only=True, add_leaf_bones=False, bake_anim=animations,
                                     bake_anim_use_all_actions=animations, bake_anim_use_nla_strips=False,
                                     mesh_smooth_type='FACE', path_mode='COPY', embed_textures=True,
                                     use_mesh_modifiers=True, **preset)
        else:
            bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', use_selection=True,
                                      export_def_bones=True, export_animations=animations, export_apply=True)
    finally:
        for o in bpy.context.view_layer.objects:
            o.select_set(o in sel_before)
        bpy.context.view_layer.objects.active = active_before
    check = verify_export(path)
    return {"file": _p(path), "format": fmt, "engine": engine, "bytes": os.path.getsize(path), "reimport": check}


def verify_export(path):
    """Import a file into a scratch scene, count what arrived, and remove it again."""
    before = {k: set(getattr(bpy.data, k)) for k in ("objects", "meshes", "armatures", "materials", "images",
                                                     "actions", "collections")}
    scene = bpy.context.scene
    tmp = bpy.data.collections.new("bf_import_check")
    scene.collection.children.link(tmp)
    lc = bpy.context.view_layer.layer_collection.children[tmp.name]
    prev = bpy.context.view_layer.active_layer_collection
    bpy.context.view_layer.active_layer_collection = lc
    try:
        if path.lower().endswith(".fbx"):
            bpy.ops.import_scene.fbx(filepath=path)
        else:
            bpy.ops.import_scene.gltf(filepath=path)
        new = {k: [x for x in getattr(bpy.data, k) if x not in before[k]] for k in before}
        arms = [o for o in new["objects"] if o.type == 'ARMATURE']
        shapes = {pb.custom_shape for a in arms for pb in a.pose.bones if pb.custom_shape}
        meshes = [o for o in new["objects"] if o.type == 'MESH' and o not in shapes]  # not importer bone shapes
        res = {"meshes": len(meshes), "tris": sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in meshes),
               "armatures": len(arms), "bones": sum(len(a.data.bones) for a in arms),
               "materials": len(new["materials"]), "images": len(new["images"]),
               "actions": [a.name for a in new["actions"]],
               "dimensions_m": [[round(d, 3) for d in o.dimensions] for o in meshes][:6]}
    finally:
        bpy.context.view_layer.active_layer_collection = prev
        for k in ("objects", "meshes", "armatures", "materials", "images", "actions"):
            coll = getattr(bpy.data, k)
            for x in [x for x in coll if x not in before[k]]:
                try:
                    coll.remove(x)
                except (ReferenceError, RuntimeError):
                    pass
        for c in [c for c in bpy.data.collections if c not in before["collections"]]:
            bpy.data.collections.remove(c)
    return res
