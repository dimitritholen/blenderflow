# Review checks: modeling

Read by the blenderflow reviewer for the `modeling` domain. In a DELTA review, run only the checks that the earlier issues and the changed objects touch.

## Geometry (modeling)

- **Views.** Run `bf.render_views(RUN_ID, "s<S>_iter<N>_geo", names)`. It renders front, back, left, right, top, bottom and perspective in Workbench and returns one sheet. `Read` the sheet with its `caption` (direction, projection and scale of every panel): silhouette, proportions, gaps, floating parts, parts that should touch.
- **Wireframe.** Do a viewport capture with `shading="WIREFRAME"`, from the perspective view and the most informative ortho view. Judge edge flow, density versus poly budget, and stray edges.
- **Face orientation.** Do viewport captures with `face_orientation=True` from PERSP and PERSP_BACK, plus BOTTOM. Any red = flipped normals.
- **Topology.** Read `bf.slim(RUN_ID, "s<S>_iter<N>_mesh", bf.mesh_report(names))`:
  - non-manifold edges, boundary edges on objects that should be closed, wire edges
  - loose verts, duplicate verts, degenerate faces
  - `inconsistent_normal_edges` and `inside_out`
  - ngons and poles where they matter: deforming or subdivided areas
- **Deformation topology.** Run `bf.topology_report(names, joints=...)` and save the JSON.
  - Report: quad %, valence histogram, skinny faces, non-planar and concave quads, density spread, and self-intersections.
  - For a mesh that will be rigged, such as a character or creature, pass `joints` built from the specialist's joint positions:
    - `{"name", "head": pivot, "axis": direction of the limb segment the rings cross, "reach": half-width of the bend zone (about 0.35 x the shorter bone), "radius": limb radius x 1.5}`.
    - Each joint needs at least 2 edge rings, and no poles in the bend-zone core.
  - After rigging, pass `armature=` instead and the bend zones come from the bones.
  - Severity:
    - Missing rings, or poles in the core of a joint the brief makes bend hard (knees, elbows): MAJOR.
    - Poles at standard branch points (crotch, armpit, thumb base): MINOR at most.
    - Non-planar quads above about 30° on a deforming mesh: MAJOR.
    - Skinny faces and self-intersecting shells on rigid props are usually fine, and are not issues when the specialist declared them.
  - Render a close-up of every flagged zone.
- **Face/deformation topology** (plan parts with `deforms`, from the plan's `motion` section). Run `bfm.deform_check(RUN_ID, names, label="s<S>_iter<N>_deform")` and cite its JSON. Severities apply only when it reports `animation_ready: true`; for a still-only brief it is not checked (its `notes` are context, not issues).
  - Fewer than 2 concentric loops around an opening (mouth, eyelid) the brief animates, or fewer rings than `rings_needed` on a bend or stretch part: MAJOR.
  - Poles in a mouth or eyelid loop zone (`poles_in_zone`), or in the core of a bend: MAJOR.
  - A voxel-remeshed or decimated deforming part (hundreds of poles, alignment near 0.5, no loops): MAJOR.
  - A move in `motion` without the parts it needs (a blink with no eyelids): MAJOR.
  - A seam warning (an assembly seam inside a deform zone): MINOR, MAJOR when the zone also fails.
  - Render a wireframe close-up (`bf.part_view`) of every failing zone.
- **Silhouette against the plan.** If `<run_dir>/plan.json` exists, load the modeling helper (`MODEL_HELPER` in your prompt) next to bf:
  ```python
  spec = importlib.util.spec_from_file_location("bf_model", r"MODEL_HELPER")
  bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
  bpy.app.driver_namespace["bfm"] = bfm
  ```
  Do not call `bfm.begin`: the journal belongs to the modeler. Run `bfm.silhouette_match(RUN_ID, names, label="s<S>_iter<N>_match")`. It only reads geometry and writes images. Cite the diff images. Per view:
  - `shape_iou` below 0.6: BLOCKER, the shape does not follow the target.
  - `shape_iou` below 0.75, or `iou` below 0.65: MAJOR.
  - A `warning` that the mirrored target matches better: MAJOR for the orchestrator (the reference faces the wrong way), not for the modeler.
  The target is a reference image when one was imported, else the modeler's blueprint. Read the plan too: every part and identity trait in it must exist on the model. A planned trait with no geometry is MAJOR.
- **Likeness** (the brief has a likeness reference: an image of the subject the user wants matched). Run `bf.camera_match(RUN_ID, names, "<user image>", label="s<S>_iter<N>_cam")`, then `bf.likeness_sheet(RUN_ID, "s<S>_iter<N>", names, "<user image>")`. The camera is the guide `BF_LikenessCam`; it is removed with the other guides, so leave it. Put the sheet with its layout and caption in PRESENTATION, marked "after the blind read: its left panel is the user's image". Cite the camera JSON and the IoU.
  - Read the overlay: red is only the model, blue only the reference. A visible deviation in silhouette, gesture (a straight body where the reference curves) or the proportions of an identity part (eyes, shell, head against the whole): MAJOR, even when the part exists and passes the plan checks.
  - The IoU is evidence, not a verdict. `ambiguous: true` or a camera `shape_iou` below 0.6 means a poor camera fit: say so, and judge from the model panel.
  - A view whose `silhouette_match` `source` is `blueprint` while a likeness reference exists: report it as a warning (that view is judged against our own plan, not the user's image); the likeness sheet is then the only check of that view.
- **Journal.** Read `<run_dir>/modeling_journal.md`. It shows how the model was built. Use it to make your suggested fixes concrete (which part, which operation). It is context, not evidence: judge the geometry, not the claims.
- **Parts and contact.** When a plan exists, run `bfm.geometry_checks(RUN_ID, names, "s<S>_iter<N>_geo")` and cite its `parts_json`. Without a plan, run `bf.connectivity_report(names)` alone.
  - A planned part that is missing: BLOCKER if it carries an identity trait, else MAJOR.
  - Wrong `count` (3 legs instead of 4): MAJOR.
  - `size` or `offset` off by more than 25%: MAJOR; 15 to 25%: MINOR.
  - A floating piece that the plan does not allow: MAJOR (BLOCKER when it is a large part such as a leg, wheel or head). Render a close-up of the gap.
  - `grounded: false` for a subject that should stand on the floor: MAJOR.
  - Unplanned parts are not issues by themselves; check that they make sense.
- **Seams** (a model assembled from units; plan parts with `assembly`).
  - No visible crease or step where two units meet: render `bf.part_view(RUN_ID, <part>)` close-ups of each seam region (head and neck, limb roots). A crease or step: MAJOR. An open gap: as a floating piece (BLOCKER when it separates a large part such as the head or a leg).
  - No visible shrink of a small part (ears, eyes, fingers) from the union and smoothing: compare its size with the plan's `bbox_m`. More than 25% under: MAJOR.
  - Manifold at the seams: `non_manifold_edges` must be 0 on the join object; any seam hole is MAJOR.
  - Part vertex groups survive assembly: `bf.part_view` works for every planned part. A part that cannot be rendered because its group is missing or empty: MAJOR.
- **Rigid parts** (plan `assembly: "rigid"`).
  - Separate objects parented to the asset, each with `bf_rigid`; for a game target, islands of the one mesh with `bf_rigid_parts` (joined with `game=True`). Anything else: MAJOR.
  - A rigid part touches or sits on the body (check the gap in `connectivity_report`, with a close-up). Floating without the plan allowing it: MAJOR (BLOCKER for a large part).
- **Transforms.** Unapplied scale or rotation, and negative scale.
- **Origin.** `origin_offset_from_bottom_center`; a floor prop should sit at 0,0,0 offset with the bottom at Z = 0.
- **Real-world scale.** `dimensions_m` against the brief, or against real objects of that type. A dining chair seat is about 0.42 to 0.48 m high, and the whole chair is about 0.8 to 1.0 m tall.
- **Budget.** When the plan has `budget_tris`, run `bfm.tri_budget(RUN_ID, names, label="s<S>_iter<N>_tris")` and cite its JSON. It counts triangles as an engine does, on the evaluated mesh, per part (vertex groups) against `parts[].tris`, and the total against `budget_tris`. Leave a `<Asset>_high` bake source out of `names`: it is not exported.
  - Game target: total over `budget_tris`, or a part more than 10% over its `tris`: MAJOR. A voxel-remeshed or decimated budgeted part (even triangle density, no edge flow): MAJOR.
  - `unassigned` triangles (faces in no planned part): MINOR.
  - Not a game target: informational (report the counts; a total far above the brief's poly budget is MINOR).
  - Without `budget_tris`, compare `tris` from `mesh_report` with the brief's poly budget, under the same severities.

## Scenes (plan kind "scene")

Replace silhouette_match and geometry_checks with:
- `bfm.scene_checks(RUN_ID, "s<S>_iter<N>_scene")`. Severity: a missing hero element or a missing hero part that carries an identity trait is a BLOCKER; another missing element MAJOR. A structure or prop `floating` above the terrain: MAJOR (cite the gap). `off_terrain`: MAJOR unless the plan says so. Size or offset of an element more than 25% off: MAJOR. Scatter instance counts far below the plan (under half): MINOR.
- Camera: the hero must be `visible`, not `cropped` unless planned, with a `frame_fraction` that fits the plan (a hero castle usually 0.1 to 0.4 of the frame). Otherwise MAJOR.
- `bfm.layout_sheet(RUN_ID, "s<S>_iter<N>_layout")`: read it with its caption, and pass it to the critic as part of PRESENTATION.
