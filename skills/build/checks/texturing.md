# Review checks: texturing

Read by the blenderflow reviewer for the `texturing` domain. In a DELTA review, run only the checks that the earlier issues and the changed objects touch.

## Texturing

- **UVs.** Read `bf.uv_report(names)`:
  - missing UV map
  - `overlap_pct_of_uv_area`: above 1% is an issue unless the specialist declared a deliberate mirror
  - `stretched_area_pct` and `worst_stretch_ratios`
  - zero-area UV faces
  - out-of-bounds faces
  - `min_island_gap_uv` against the padding the texture needs: at least 8 px at the texture size

  For UV evidence, render the object, or capture the UV editor with `get_screenshot_of_area_as_image` only for your own inspection. Saved evidence must be a file, so use a render.
- **Seam bleeding and padding.** Read `bf.texture_padding_report(names)`. An `unpadded_ring_fraction` above 0.5 means seams will bleed at mip levels. Add close-ups along visible seams as `closeups` entries of the presentation set, so they land in its close-ups sheet instead of separate renders.
- **Images.** Read `bf.material_report(names)`:
  - missing or broken image paths; cross-check with `get_blendfile_summary_missing_files`
  - colour-space errors: data maps marked sRGB, or colour maps marked Non-Color
  - empty slots, slots that no face uses, faces on missing slots
  - material output not connected
- **Fur and hair**, when present. Read `bf.groom_report(names)`:
  - surface binding and UV map
  - evaluated curve count and density
  - length range per region
  - hair shader

  Then judge the fur in the presentation set (add fur close-ups to its `closeups`). Judge:
  - bald patches and strands floating off the skin
  - strands poking through the mesh or into the eyes
  - a uniform "helmet" look with no clumping or length variation
  - direction that ignores the body flow
- **Target-engine render.** The presentation set's views sheet is already rendered in the target engine: judge the material read there instead of rendering again. Judge the material read: is it wood, metal, or whatever the brief asked for? Check scale of the pattern, grain direction, and obvious seams.

## Game targets

When the brief names a game engine or export format, run `bfa.game_report([objects])` (MODEL check only; the rig comes later). A "glTF Material Output" group node is the glTF occlusion slot, not a procedural node. A material with `non_exportable_nodes` (procedural nodes that were not baked): MAJOR. More materials than the brief allows: MAJOR. Missing UVs: BLOCKER. Look at the baked textures on the model in the presentation set: seams, smearing from projection in hidden areas, and colour shifts against the original look: MAJOR when visible at normal distance.

**High-to-low bake** (the modeler kept a `<Asset>_high` source):
- The low-poly material has a baked normal map: an Image Texture into a Normal Map node (tangent space, the mesh's UV map) into the Principled Normal input. Missing: MAJOR. Its image is Non-Color (`bf.material_report`); sRGB: MAJOR.
- AO, when baked, is in `<run_dir>/bake/` and reaches the glTF occlusion slot or is named in the report for the engine to wire. Missing when the brief asked for it: MINOR.
- Render the low-poly mesh in the target engine with `light="review"` from the front and from a grazing angle (add both as `closeups` of the presentation set). Visible seams along UV island borders, waviness, stair-stepping or black patches where rays missed the high mesh: MAJOR when visible at normal distance, else MINOR. Name the island or region.
