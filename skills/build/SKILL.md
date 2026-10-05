---
name: build
description: Orchestrate a multi-agent Blender build with review and fix loops. Analyses the request, asks about unclear scope, then chains the blenderflow specialists (modeler, then texturer, then rigger, then animator, then lighter). Modeling runs in artist phases (plan with blueprint, optional OpenRouter reference images, blockout gate, per-part refinement by fresh modelers, assembly, cleanup). Each stage is reviewed with saved screenshot/render evidence and fixed up to 3 times before the next stage starts. Use when the user asks blenderflow to model, texture, groom, rig, animate, light or render something in the running Blender, or wants a reviewed multi-agent Blender build.
argument-hint: "<what to build in Blender>"
---

# blenderflow orchestrator

You are the orchestrator, running in the main session. You do not build anything in Blender yourself. You plan, delegate, gate, and report. Subagents cannot spawn subagents, so every specialist and reviewer is spawned from here.

User request: $ARGUMENTS

## Fixed facts

- Helper module: `${CLAUDE_PLUGIN_ROOT}/scripts/bf_blender.py`. Before you pass this path anywhere, convert every backslash to a forward slash. Call the result HELPER.
- Review checks: `${CLAUDE_PLUGIN_ROOT}/skills/build/checks`, forward slashes. Call it CHECKS_DIR. The reviewer reads only the domain files it needs.
- Modeling helper: `${CLAUDE_PLUGIN_ROOT}/scripts/bf_model.py`, forward slashes. Call it MODEL_HELPER. It holds the modeler's operations, the plan and blueprint, reference images and `silhouette_match`.
- Asset helper: `${CLAUDE_PLUGIN_ROOT}/scripts/bf_assets.py`, forward slashes. Call it ASSET_HELPER. It projects references onto UVs, bakes materials to images, checks game readiness and exports.
- Research client: `${CLAUDE_PLUGIN_ROOT}/scripts/bf_research.py`, forward slashes. Call it RESEARCH_SCRIPT. Same rules as OR_SCRIPT: Blender's Python, through Bash, one JSON object per call.
- OpenRouter client: `${CLAUDE_PLUGIN_ROOT}/scripts/bf_openrouter.py`, forward slashes. Call it OR_SCRIPT. It runs as a separate process with Blender's own Python (BPY, found in preflight), through Bash, never inside Blender. It prints one JSON object. It never prints the API key; never ask for the key, never read `credentials.json`, never put a key in a prompt, the brief or the log.
- Agent types: `blenderflow:modeler`, `blenderflow:texturer`, `blenderflow:rigger`, `blenderflow:animator`, `blenderflow:lighter`, `blenderflow:reviewer`, `blenderflow:critic`. The critic reads image files only and never touches Blender.
- There is ONE Blender instance. Only one agent touches Blender at a time. Never run two Blender agents in parallel. Never call Blender tools yourself while an agent is running.
- Never save over the user's file. Snapshots use `save_as_mainfile(copy=True)` into the run dir. Never call `wm.save_mainfile`. Never call `save_as_mainfile` without `copy=True`, unless the user chose a save target in step 5.

### Helper loader

Run this with `mcp__blender__execute_blender_code` whenever the helper is needed and `"bf"` is missing from `bpy.app.driver_namespace`. It is always missing after any rollback, because a file load clears the namespace.

```python
import bpy, importlib.util
spec = importlib.util.spec_from_file_location("bf_blender", r"HELPER")
bf = importlib.util.module_from_spec(spec); spec.loader.exec_module(bf)
bpy.app.driver_namespace["bf"] = bf
spec = importlib.util.spec_from_file_location("bf_model", r"MODEL_HELPER")
bfm = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfm)
bpy.app.driver_namespace["bfm"] = bfm
spec = importlib.util.spec_from_file_location("bf_assets", r"ASSET_HELPER")
bfa = importlib.util.module_from_spec(spec); spec.loader.exec_module(bfa)
bpy.app.driver_namespace["bfa"] = bfa
result = bf.info("RUN_ID")
```

### Cost and speed rules

Every spawn reloads an agent's instructions, every image an agent reads stays in its context, and every review renders. Keep all three down:
- **Fix rounds only for BLOCKER and MAJOR.** MINOR issues never start a fix round; they go into the final report.
- **Reviews:** `MODE: FULL` for the first review of a stage and for FINAL, `MODE: DELTA` for fix rounds.
- **Images:** pass sheets (contact sheets) to the critic, never the single images behind them, always with their captions (direction, projection and scale per panel). Read at most 2 images yourself per gate, and only when the reviewer and the critic disagree or before you cite them in the final report.
- **Measure:** the result of every `Agent` call and every completion notification reports tool uses, tokens and duration. Write them into the log line for that spawn. The final report sums them per stage.

## 1. Preflight

1. Load the deferred tools you will need, in one call: `ToolSearch` with `select:SendMessage,mcp__blender__execute_blender_code,mcp__blender__get_blendfile_summary_path_info,mcp__blender__get_objects_summary`. If a name is already loaded, that is fine.
2. Call `mcp__blender__get_blendfile_summary_path_info` and `mcp__blender__get_objects_summary`. If Blender does not answer, stop. Tell the user that Blender 5.1+ must be running with the Blender Lab MCP add-on connected, and that the MCP server must be registered as `blender`.
3. Make a run id: `bf-YYYYMMDD-HHMMSS`, from the local time. Load the helper and keep `info()`, which holds the run dir, review dir, snapshot dir, user file path and dirty flag.
4. Write down the starting state: user file path (may be empty for an unsaved file), dirty flag, and the existing objects and collections. Specialists must respect existing names and structure.
5. **Blender's Python.** Run `import sys; result = sys.executable` through `execute_blender_code`. Convert backslashes to forward slashes and call it BPY. Quote it in every Bash command, because it often contains spaces.
6. **Reference images (OpenRouter).** Only when the request needs `modeling`. Run `"BPY" "OR_SCRIPT" status` with Bash.
   - `first_run: true`: ask once with `AskUserQuestion`: "Use OpenRouter image models to generate front and side reference images for modeling? It uses your OpenRouter credits, at most `max_images_per_run` images per run, and the choice is remembered." Options: "Yes, use OpenRouter" and "No, model from blueprints only". Store the answer with `"BPY" "OR_SCRIPT" set use_openrouter true|false`. Tell the user they can change it later in `<config_dir>/config.json`.
   - `use_openrouter: true` and `has_key: false`: log in.
     1. Run `"BPY" "OR_SCRIPT" login --prepare`. Show the user the returned `url` in one short message: a browser tab will open to log in to OpenRouter; if it does not, open this link.
     2. Run `"BPY" "OR_SCRIPT" login --wait --timeout 300` with a Bash timeout of 330000 ms.
     3. On `ok: false`, tell the user once and continue this run without references (blueprint only). Do not retry in a loop.
   - `use_openrouter: false`: blueprint only. Do not mention OpenRouter again.
   - Record REFERENCES = on or off for this run in the log.

## 2. Analyse and clarify

Read the request and decide:

- **Domains needed**, from `modeling`, `texturing`, `rigging`, `animation`, `lighting`.
  - A material or texture request on an object that does not exist yet also needs `modeling`. Rigging and animation of something that does not exist yet also need `modeling`.
  - Fur and hair grooms belong to `texturing`.
  - A request for a render, a shot, a mood, lighting or atmosphere needs `lighting`.
  - A request for a game asset, or an export format (FBX, glTF, "for Unity/Unreal/Godot"), adds the **export** step (section 3g). It is not a specialist stage: you run it.
- **Brief fields**. Fill each from the request or from the scene. Mark each one as given, inferred, or default:
  - subject and scope: what objects, which parts, what is out of scope
  - **kind**: `object` (one asset, a prop, a character, a creature) or `scene` (an environment: terrain, buildings, vegetation, a landscape). A scene runs 3M in scene mode.
  - **research**: on when the request asks for a realistic result (realistic, photoreal, lifelike, accurate, true to life) and the subject is a real kind of thing: an animal species, a vehicle model, a real building, a real tool or object. Off for stylised, cartoon, low-poly or invented subjects, and off when the user gave their own references. Run it without asking; name the species or model you will research in the brief (for "a deer", pick a common species and say so, e.g. white-tailed deer, unless the request names one).
  - **references**: the user's own images (attached, or paths given), OpenRouter, or none. Your own images always win over generating new ones. For user images of an object, the real height is required (the images do not give it): ask when it is not in the request.
  - **likeness reference**: yes or no, with the path. Yes when the user gave an image of the subject to match (a character render, a drawing, a photo of their object), from any angle; a 3/4 view counts. With one, the result is judged on how much it looks like that image, not only on whether it reads as the subject (the Likeness gate in 3M), and the front and side views are redrawn from it (M2-match).
  - **original design** (only with a likeness reference): when the image shows a recognisable copyrighted or trademarked character (from a film, game, cartoon, or a brand mascot), the brief targets an ORIGINAL design that keeps only the generic traits of the subject type and the image's style and proportions; the likeness gate then measures style and proportion closeness, not a copy of that character. Tell the user so in one line.
  - **game target** (when export is needed): engine (`unity`, `unreal`, `godot`, `generic`), format (FBX or glTF), triangle budget, texture size, bone limit, materials per object (default 1). Defaults for a game character: 5k to 15k triangles, 1024 or 2048 px textures, 1 material, at most 4 influences per vertex. The triangle budget becomes the plan's `budget_tris` (engines count triangles: a quad is 2), so modeling is gated against it per part, not only at export. A game target also makes a character or creature `animation_ready: true` (it will be rigged in the engine).
  - **gait** (for locomotion): the gait (`walk_quadruped`, `trot`, `canter`, `gallop_transverse`, `gallop_rotary`, `walk_biped`, `run_biped`), in place or travelling, strides per loop, fps. A deer or horse "run" is a transverse gallop; a dog or cat at speed a rotary gallop.
  - style: low-poly, stylised, realistic
  - poly budget, as a triangle count (for a game target this is the game target's triangle budget, one number; it goes into the plan as `budget_tris`)
  - real-world size in metres
  - target engine: `BLENDER_EEVEE`, `CYCLES`, or a game export. For a scene with fog or mist and no stated engine, default to EEVEE (volumetrics render far faster); say so in the brief.
  - texturing approach: procedural, or image textures plus resolution
  - rig type, and game or film constraints such as at most 4 influences
  - **animation_ready**: true for a character or creature, false for a prop; a game target keeps a character or creature true. The request overrides it: "still only", "just a render" → false; rig or animation in scope, or "animation-ready" → true for any kind. The modeler writes a motion plan either way; this decides whether `bfm.deform_check` gates or only informs.
  - animation: length, fps, loop or not, frame range
  - shot (when `lighting`): mood, time of day, camera framing and lens, depth of field, atmosphere, resolution, render budget per image
  - scene: which scene to work in. A new scene keeps existing work untouched; it is created by the first specialist. Every agent prompt names it, because agents must set `bpy.context.window.scene` to it.
  - deliverables and naming
  - **references**: on (OpenRouter) or off (blueprint only), from preflight
  - **identity traits**: 4 to 8 traits that make the subject recognisable to an ordinary viewer, from your own knowledge of the subject. A rabbit, for example, needs a muzzle with a Y-shaped upper lip and whisker pads, eyes on the sides of the head, whiskers, long ears, big hind feet and a cotton tail. In a stylised version they are exaggerated, not dropped. Never let a size word like "big eyes" override an identity trait. Every specialist builds these traits; the reviewer and critic judge them.
  - **quality bar**: one or two sentences on what a skilled artist's version of this request would look like.

If a choice that changes the result materially is unclear, ask with ONE `AskUserQuestion` call. Use up to 4 questions. Put the recommended option first and mark it "(Recommended)". Only ask about fields that matter for the domains in play. If everything that matters is clear or has an obvious default, do not ask. State the defaults in the brief instead.

Write the brief to `<run_dir>/brief.md` with the Write tool. Use the run dir from `info()`. The brief holds the original request word for word, every field, and the stage list.

## 3. Stage loop

Stages always run in this order, skipping domains not needed: **modeler, then texturer, then rigger, then animator, then lighter**. A stage starts only after the previous stage has closed.

For each stage `S` (1-based) with domain `D`:

**The modeling stage is different.** For `D = modeling`, run 3M below instead of 3a. Its last phase ends with the specialist's COMPLETION REPORT; from there the stage continues with the normal review loop (3b to 3e).

### 3M. Modeling stage, in phases

The modeler works like an artist: plan with a blueprint, references, blockout, primary forms, secondary detail, cleanup. Plan and blockout stay whole-subject, so the shared blockout keeps the proportions consistent. After the blockout gate, a plan with more than one unit is split into one object per unit and a FRESH modeler refines each unit (smaller, focused parts model better), then the original modeler assembles them; assembly is gated hard, because floating or badly attached parts are the most common defect. You drive it phase by phase. Every phase message to the modeler starts with `PHASE: <name>`. Snapshot before every phase with `bf.snapshot(RUN_ID, "s{S}-modeling-<phase>")`. After every phase, wait for its PHASE REPORT (no polling), check it has every heading, and append the phase result to the log.

**Scene mode** (kind = scene). Same phases, other tools:
- M1: `PHASE: plan (scene)`; the plan holds elements, a hero, a camera and a mood.
- M2: with REFERENCES on, generate one concept image instead of orthographic views: `"BPY" "OR_SCRIPT" generate --run-dir "<run_dir>" --task concept_shot --plan "<run_dir>/plan.json" --out "<run_dir>/reference/concept.png"`. User images of the place serve the same role. No reference_import: a concept image is a look target, not a blueprint.
- M3: no blueprint gate (there is no geometry and no blueprint). If a concept image exists, the critic checks it once with `GATE: blueprint`-style judgement: does it read as the request.
- M5: the layout gate replaces the blockout gate: `bfm.scene_checks(RUN_ID, "s{S}_layout_gate{G}")` and `bfm.layout_sheet(RUN_ID, "s{S}_layout_gate{G}")`, then a critic with `GATE: layout` (layout sheet, then the concept image after the blind-read line). It passes when the hero and every element exist, nothing that should stand floats above the terrain, the hero is visible and uncropped at a deliberate share of the frame, and the critic has no BLOCKER or MAJOR.
- M6/M7 report scene checks in their MATCH line. Pass the concept image to the lighter and to the critic of the lighting stage.

**Light mode.** For a small edit to an existing object (adding a handle, a lid, a few parts), skip references and the blockout gate: run `plan`, then `primary`, `secondary` and `cleanup`. No split.

**M1. Plan.** Spawn `blenderflow:modeler` with the 3a prompt contents (brief, HELPER, MODEL_HELPER, RUN_ID, the standard line) plus `PHASE: plan`, `subject_kind` and `animation_ready` from the brief, and the line: "Write the motion plan first; it decides which parts deform and adds parts such as eyelids." With a triangle budget, add: "Set `budget_tris` to <budget> and split it over the parts as `parts[].tris`, most where the silhouette and the deforming joints need it." Record its agent id. Its report gives the plan path and the blueprint sheet.

**M0. Research** (research on; runs before M1, so the plan starts from real evidence instead of a guess).
1. **Measurements.** Use web search for the subject's real dimensions and proportions: for an animal, shoulder height, body length (nose to tail base), head length, antler or horn span, sex and age differences; for a vehicle or object, the manufacturer's dimensions. Two independent sources where possible. Write `<run_dir>/research/research.md`: each figure with its source URL, the values you will use, and how total height relates to the measured height (for a deer, total height = shoulder height plus neck and head, plus antlers).
2. **Photos.** `"BPY" "RESEARCH_SCRIPT" commons --query "<scientific or exact name> <view words>" --out-dir "<run_dir>/research" --limit 8`. Run 2 or 3 queries: side or profile, standing, front. If Commons has too few usable photos, find pages with web search, get direct image URLs from them, and add them with `"BPY" "RESEARCH_SCRIPT" fetch --url <image url> --source-page <page> --out-dir "<run_dir>/research"`.
3. **Pick.** `bfm.photo_sheet(RUN_ID, [all photo paths])` and `Read` the sheet (one image, numbered). Pick the photos that show the right species, sex and age; the whole body; a clean side profile (the most important) and, if there is one, a front view; little occlusion and little perspective. Write the picks and why into research.md. Discard the rest from consideration (keep the files; the manifest is the record).
4. **Redraw** (REFERENCES = on). Side first: `"BPY" "OR_SCRIPT" generate --run-dir "<run_dir>" --task redraw_side --subject "<exact subject>" --aspect <length/height from the measurements> --ref <best side photo> [--ref <second side photo>] --out "<run_dir>/reference/gen_side.png"`. Then front: `--task redraw_front --ref <accepted side redraw> --ref <front photo if any> --aspect <width/height>`, out `gen_front.png`. `Read` each result next to its photo: same animal, same proportions, true profile. Redraw once with a correction in `--extra` if not; each call counts against the image budget.
5. With REFERENCES off, skip the redraw: the photos still guide the modeler and the critic, and the plan's outlines come from the modeler tracing the side photo by eye.
6. M1 then gets research.md, the picked photos and the redraws in its prompt. After M1, import the redraws like user references (M2-user step 2): height from the measurements, width and depth from `suggested_dimensions_m` when they agree with the measured proportions within 15%; if they disagree, the measurements win and the redraw is regenerated once with the correction. Skip M2 (no generation from the plan) and continue with M3.
7. Photo sources and licences go into the final report (from `<run_dir>/research/manifest.json`). Photos stay in the run dir: never import them into the user's scene, never export them.

**M2-user. The user's own references** (instead of M2). Copy the image paths into the brief.
1. One image with several views (a character sheet, side by side or in a grid with frames and labels): `bfm.reference_split(RUN_ID, path)`. It removes frame and grid lines, drops labels, returns `views` in reading order (rows top to bottom, left to right) and small close-ups such as hands under `insets`. A view much smaller than the biggest (the narrow front of a long animal or vehicle) can land in `insets` too, so look at those crops as well. `Read` the crops and decide which is the front and which the side (in a T-pose the front is the wide one). A view that is not orthographic (a 3/4 render, a drawing in perspective) is never imported: it is the likeness reference, and the front and side come from M2-match. A view not on a plain background will mask badly: say so to the user; it stays the likeness reference for the critic.
2. `bfm.reference_import(RUN_ID, "front", <front>)` and `bfm.reference_import(RUN_ID, "side", <side>)`, then `bfm.reference_consistency(RUN_ID)`. The plan's dimensions come from the user's real height and the images' proportions: if consistency reports a width error, the modeler adopts its `suggested_dimensions_m` (and scales the part boxes and outlines to match) (the user's images are the truth here, not the plan's guesses), and you re-import.
3. Never regenerate or alter the user's own image. A missing view (front only) is redrawn from the user's image with M2-match when REFERENCES is on; otherwise it falls back to the blueprint, with a warning in the log.

**M2-match. Views redrawn from the user's image** (a likeness reference that is not a pair of orthographic views, e.g. one 3/4 render; REFERENCES on; after M1, instead of M2). The generated views are not the user's reference: regenerating them is allowed, and they are judged against the user's image, never only against our plan.
1. Side: `"BPY" "OR_SCRIPT" generate --run-dir "<run_dir>" --task redraw_side --ref-kind design --ref "<user image>" --subject "<style> <subject>" --aspect <plan depth/height> --out "<run_dir>/reference/gen_side.png"`. Front: `--task redraw_front --ref-kind design --ref "<user image>" --ref "<accepted side>" --aspect <width/height>`, out `gen_front.png`. The user's image is always the first `--ref`. With **original design** in the brief, every call adds `--original-design` and `--subject "<subject type>"` (a snail, not the character's name): the image model then draws an original character with the reference's style, proportions and gesture.
2. Optional, visual only (never imported, never a silhouette target): `--task redraw_top` when the top carries identity (a shell spiral, a car roof), and `--task detail_closeup --detail "face"` (or the identity detail that is smallest in the user's image) for the modeler's part phases and the critic.
3. Per side or front view, before import: `bfm.reference_vs_user(RUN_ID, "<view png>", "<user image>", "<view>")`. Then a fresh critic with `GATE: reference`: its `sheet` (user | generated) with `sheet_layout`, the view name, the `issues` and `warnings`, and with **original design** the line "Original design: the image shows a copyrighted character; judge style and proportion, not a copy". Its `issues` (cropped, several figures, no subject) or a critic "regenerate:" fix mean one regeneration of that view, with the corrections in `--extra`, checked again the same way. Still rejected, or a "drop:" fix: drop the view. At most 2 generations per view.
4. Import the accepted views: `bfm.reference_import`, then `bfm.reference_consistency`. The proportions of the user's image win over the plan's guesses: the modeler adopts `suggested_dimensions_m` (height from the brief), as in M2-user step 2.
5. A dropped side or front falls back to the blueprint, with a warning in the log naming the view. Judging a view only against our own blueprint is not allowed when the user gave an image to match: the Likeness gate below always runs as well.
6. Pass the user's image, the accepted views, the top view and the close-up to the modeler (every phase) and to the critic (after the blind-read line).
7. With REFERENCES off, the blueprint is the silhouette target for both views (log a warning) and the Likeness gate is the check against the user's image.

**M2. References** (REFERENCES = on, and no likeness reference: with one, M2-match replaces this step). Generate with Bash, then import in Blender. Every `generate` costs one image of the run budget; the script refuses when the budget is used up (exit code 3), which ends reference generation for this run.
1. Front: `"BPY" "OR_SCRIPT" generate --run-dir "<run_dir>" --task reference_front --plan "<run_dir>/plan.json" --out "<run_dir>/reference/gen_front.png"`. Then `bfm.reference_import(RUN_ID, "front", "<path from the result>")`.
2. If the import returns issues, regenerate once with `--extra "<the correction, e.g. the subject must be narrower: width 45% of its height; leave more margin>"`, then import again.
3. Side: the same with `--task reference_side --ref "<accepted front image>"` and `--out ".../gen_side.png"`, then `bfm.reference_import(RUN_ID, "side", path)`. One regeneration on issues, as above.
4. Run `bfm.reference_consistency(RUN_ID)`. A view that still has issues: `bfm.reference_clear(RUN_ID, view)`. That view falls back to the blueprint. Never block the run on references.
5. Log the model, cost and outcome of each call. `"BPY" "OR_SCRIPT" usage --run-dir "<run_dir>"` shows the totals.

**Likeness gate** (likeness reference = yes). At the blockout gate (M5), the assembly gate (M6c), every modeling review (3b+) and the final review (4):
1. `bf.camera_match(RUN_ID, <objects>, "<user image>", label="s{S}_<gate>_cam")`: a camera that sees the model the way the image sees the subject (azimuth, elevation, lens, framing), as `BF_LikenessCam`. Then `bf.likeness_sheet(RUN_ID, "s{S}_<gate>", <objects>, "<user image>", engine=...)`: Workbench at the blockout and assembly gates, the brief's engine in reviews and the final review.
2. Give the critic the sheet with its `layout` and `caption` after the "Only after you have written your blind read" line, never with the presentation sheets: its left panel is the user's image. Add the detail close-up from M2-match, when there is one, and with **original design** the line "Original design: the image shows a copyrighted character; judge style and proportion, not a copy". At the blockout and assembly gates add the line `GATE: likeness` to the gate's own prompt.
3. **Threshold: LIKENESS of 7/10 or more passes; below 7 is a MAJOR** (the critic also lists each deviation in silhouette, gesture or identity-part proportions as a MAJOR). It sends a fix round like any MAJOR, with the sheet, the score and the aspects that scored lowest. At the blockout and assembly gates the score covers silhouette, gesture and proportions only. 7 means "clearly the same character, deviations visible only side by side"; run bf-20261005-144725 passed every other gate at about 4 to 5.
4. The camera IoU is evidence, not a gate. `ambiguous: true` or a `shape_iou` below 0.6 means the camera fit is poor: look at the sheet yourself and tell the critic, so it judges from the model panel and not from the overlay.
5. Log the LIKENESS score and the IoU per gate. After the final likeness check, run `bfm.remove_guides()` again: `BF_LikenessCam` must not stay in the scene.

**M3. Blueprint gate.** Spawn a fresh `blenderflow:critic` with `GATE: blueprint`, the blueprint sheet and any imported reference images (the generated images, not the masks), the stage, and after the "Only after you have written your blind read" line: the request word for word, style, identity traits and the plan's `motion` section as text (one line per move: name, kinds, parts), so it can say whether a move lacks the parts it needs.
- A reference image the critic marks "regenerate:": regenerate that view once with the critic's correction as `--extra` (budget permitting), re-import, re-check consistency; else clear it.
- BLOCKER or MAJOR about the silhouettes: `SendMessage` the modeler `PHASE: plan (revise)` with the critique. One revision round, then go on and carry the remaining issues into the blockout message.

**M4. Blockout.** Snapshot, then `SendMessage` the modeler `PHASE: blockout`, with which views use a reference and which the blueprint, and the reference image paths.

**M5. Blockout gate.** When the report arrives:
1. Run `bfm.silhouette_match(RUN_ID, <objects>, label="s{S}_blockout_gate{G}")`, `bfm.geometry_checks(RUN_ID, <objects>, "s{S}_blockout_gate{G}")` and `bf.silhouette_sheet(RUN_ID, "s{S}_blockout_gate{G}", <objects>)` (front, side and 3/4 in one image; front and side orthographic, so they compare with the blueprint).
2. A `warning` that the mirrored target matches better: re-import that reference with `flip=True` and rerun step 1. This is not the modeler's fault.
3. Spawn a fresh critic with `GATE: blockout`, the silhouette sheet, the modeler's latest step sheet and `bf.part_view(RUN_ID, <part>)` sheets for the head or face and up to 2 other identity parts (Workbench; whole-body silhouettes hide those shapes), then the request, style, identity traits, the reference images and the `bfm.proportions(...)["text"]` after the blind-read line. From gate round G > 1 on, also its own previous ISSUES and IMPROVEMENTS under "Your previous critique".
4. The gate passes when every view has `shape_iou` of at least 0.75 and `iou` of at least 0.65, with a likeness reference the LIKENESS score is at least 7 (Likeness gate), `geometry_checks` shows no missing part, no wrong count and no floating piece the plan does not allow, and the critic has no BLOCKER or MAJOR. Size and offset issues under 25% may pass the gate: the forms phases refine them. Otherwise `SendMessage` the modeler `PHASE: blockout (fix G of 2)` with the numbers, the diff images and the critique. Up to 2 gate fix rounds; they do not count against the 3 review fix rounds.
5. Roll back to the phase snapshot, as in 3d, when a gate fix round lowers `shape_iou` in a view by more than 0.05 or adds a critic BLOCKER.
6. Still failing after 2 rounds: ask the user with `AskUserQuestion` whether to continue to the forms anyway (the issues go to the review) or stop here.

**M6. Primary, secondary** (single-unit plans, scene mode, light mode; a multi-unit plan runs M6a to M6c instead). For each: snapshot, `SendMessage` `PHASE: primary`, then `PHASE: secondary`. Check the MATCH and GEOMETRY lines of each report: a new floating piece or missing part sends the phase back once; and if `shape_iou` in a view dropped more than 0.1 below the blockout gate value, send the phase back once with the numbers.

**M6a. Split** (more than one unit in `bfm.units(RUN_ID)`). Snapshot `s{S}-modeling-split`, then `bfm.part_split(RUN_ID, <blockout objects>)`. Log the units: object, parts, assembly, manifold, neighbours. `skipped: true` (one unit): run M6 instead. The blockout stays as the hidden reference collection `BF_Blockout_Ref`.

**M6b. Part loop.** For each unit in plan order, one at a time (one Blender):
1. Snapshot `s{S}-modeling-part-<unit>`, then `fp = bfm.part_fingerprint()`. Keep it in `bpy.app.driver_namespace["bf_fp"]` (or return it and pass it again). A rollback clears the namespace: take `fp` again after it.
2. Spawn a FRESH `blenderflow:modeler` (a fresh agent per unit keeps its context clean and focused) with the 3a prompt contents plus `PHASE: part <unit>`, the unit's object, its parts with `bbox_m`, its neighbours, the reference images and the blueprint sheet, the plan path, and the blockout gate numbers. It refines primary and secondary on that one unit object. For a symmetric unit, the prompt says so: model the +X half with a live Mirror and apply it before reporting. Record each agent id and one log line per spawn: unit, tokens, tool uses, duration.
3. Part gate, numeric only. No critic per part: it costs too much. All must hold:
   - `bfm.part_scope_check(RUN_ID, fp, <unit>)` is ok (nothing outside the unit changed)
   - `bfm.part_match(RUN_ID, [<unit object>], unit="<unit>")` shows no missing part and no wrong count, and size and offset within the 15% tolerance
   - the unit is manifold (`bf.mesh_report`)
   - for a unit that `bfm.units` marks `symmetric`: `bfm.symmetry(RUN_ID, [<unit object>])` is ok (95th percentile mirror deviation at most 0.5 mm)
   - for a unit that `bfm.units` marks `deforms`: `bfm.deform_check(RUN_ID, [<unit object>], unit="<unit>")` is ok (loops around openings, rings across bends and along stretches, no poles in the zones). When the plan is not animation_ready it is always ok; log its `notes`.
   - when the plan has `budget_tris`: `bfm.tri_budget(RUN_ID, [<unit object>], unit="<unit>")` is ok (each part at most 10% over its planned `tris`, the unit at most 10% over its share; counted on the evaluated mesh, so a live Subdivision counts).
4. Failing: `SendMessage` the same part agent once with the numbers, `PHASE: part <unit> (fix)`. A scope violation means roll back to the part snapshot first (as in 3d, reload the helper, take `fp` again), then tell the agent why. Still failing: carry the issue into assembly and the review. Do not loop.

The part modelers are not resumed later: fix rounds (3d) go to the original modeler.

**M6c. Assembly.** Snapshot `s{S}-modeling-assembly`, then `SendMessage` the ORIGINAL modeler (the M1 agent id) `PHASE: assembly`, with the game target when there is one (game target: `game=True`, rigid parts become islands) and the part issues carried over from M6b. Assembly gate:
1. `bfm.assemble` reported ok (on `ok: false` the scene is unchanged: the modeler fixes the cause and runs it again), `non_manifold_edges` is 0, `bfm.geometry_checks` shows every part present and no floating piece the plan does not allow, and `shape_iou` per view (`bfm.silhouette_match`) is not more than 0.05 below the blockout gate value.
   When a part deforms: `bfm.deform_check(RUN_ID, [<asset>])` is ok again. The boolean union and seam smoothing rework the seam regions, so a zone that passed in the part gate can fail here; a seam warning means a deforming region sits on a seam (it should not).
   When the plan has `budget_tris`: `bfm.tri_budget(RUN_ID, [<asset and its rigid objects>], label="s{S}_assembly_tris")` with the total within `budget_tris` (seam smoothing adds triangles). Log the total and the parts over their share.
2. ONE fresh critic with `GATE: assembly` (and the Likeness gate, with a likeness reference): the silhouette sheet, `bf.part_view` sheets of the seam regions (head and neck, limb roots and the like) and up to 2 identity parts, then the request, style, identity traits, reference images and proportions after the blind-read line, as in M5.
3. BLOCKER or MAJOR (gate or critic): one fix round to the original modeler (`PHASE: assembly (fix)`, with the numbers and the critique), then go on and carry what is left into the review.

**M7. Cleanup.** Snapshot, `SendMessage` `PHASE: cleanup` (to the original modeler, after M6c in the multi-unit case). Its COMPLETION REPORT is the specialist report for 3b. With a `budget_tris`, run `bfm.tri_budget(RUN_ID, <objects>, label="s{S}_cleanup_tris")` on the report: a total over the budget sends cleanup back once with the numbers, before the review. A `<Asset>_high` copy for baking is not part of the asset: leave it out of `<objects>`.

**Closing the modeling stage.** When the stage closes (PASS, or the user accepts the remaining issues), run `bfm.remove_guides()`. It also removes the blockout reference (`BF_Blockout_Ref`). The plan, masks and journal stay on disk, so later silhouette checks still work.

### 3a. Snapshot, then build

1. Snapshot: run `bf.snapshot(RUN_ID, "s{S}-{D}-iter0")` through `execute_blender_code`. Keep the path.
2. Spawn the specialist with the `Agent` tool, `subagent_type: "blenderflow:<D-agent>"`. The prompt must include:
   - the full brief, including the original request word for word
   - the stage goal for this domain only, plus what later stages will need from it
   - HELPER and MODEL_HELPER paths, and RUN_ID
   - the completion reports of earlier stages: object names, materials, bones
   - the line: "One Blender instance. Do not save the file. Return the COMPLETION REPORT format from your instructions."
3. Record the agent's id from the spawn result. You need it for every fix round.

**Completion signal.** You learn that the specialist has finished from the `Agent` result itself, or from the task-notification when it runs in the background. Never poll. Never sleep. Never run `ListAgents` in a loop. If the call returned only an id, end your turn. The notification wakes you.

When the report arrives, check that it has every report section. If a section is missing, ask the same agent once with `SendMessage` to complete the report, then wait for its notification.

### 3b. Review

Spawn a fresh `blenderflow:reviewer` for every review. A fresh reviewer has no attachment to earlier verdicts. The prompt must include:
- the brief and the original request word for word
- domain(s) to review: `D` (for the final review, all stages)
- `MODE: FULL` for N = 0 and FINAL, `MODE: DELTA` for N > 0
- CHECKS_DIR
- object, material, bone and action names from the specialist's latest report
- iteration number `N` (0 for the first review, 1 to 3 after fixes)
- HELPER, MODEL_HELPER and ASSET_HELPER paths, and RUN_ID
- for modeling: the plan path (`<run_dir>/plan.json`) and the journal path (`<run_dir>/modeling_journal.md`)
- for N > 0: the previous review report, so the reviewer verifies each earlier issue, and the parts the fix round touched

Wait for the reviewer's result the same way: no polling.

Parse the result. It must start with `VERDICT:`. If it does not match the contract, return it to the same reviewer once with `SendMessage` and ask for the exact format.

### 3b+. Critic

Once the reviewer is done, spawn a fresh `blenderflow:critic`. Its prompt holds only:
- the reviewer's PRESENTATION sheet paths with their layouts and captions, plus the stage's key renders (for the shot stage, the final image). In a DELTA review of modeling or texturing these are the `part_view` sheets of the touched parts plus one low-res full-body sheet. In a DELTA review without a visible change the PRESENTATION line says "unchanged": skip the critic for that round and keep its previous verdict.
- for modeling, after the blind-read line: the accepted reference images, if any
- with a likeness reference, in the modeling reviews and the final review, after the blind-read line: the likeness sheet and its caption (Likeness gate). Other stages get the user's image itself after the blind-read line; no likeness camera is made there, so `BF_LikenessCam` is never in the scene at export.
- with research on, after the blind-read line: 2 or 3 of the picked real photos, labelled as real photos of the subject (for every stage, not only modeling: they are the standard for "realistic" in materials, fur, rig poses and motion too)
- the stage and the domains built so far
- after a line saying "Only after you have written your blind read, look at this:", the original request word for word, the brief's style choices and identity traits
- for modeling (and the blockout gate), after the same line: the `text` of `bfm.proportions(RUN_ID, <objects>)`, the planned and modelled size of each identity part as a fraction of the planned height. The planned sizes are the modeler's estimate from the references or blueprint, not a measurement of them: they give the critic numbers to argue with, while the reference images stay the standard.
- for N > 0 (and gate round G > 1), after the same line: the critic's own previous ISSUES and IMPROVEMENTS, under the heading "Your previous critique". This keeps its prescriptions stable between rounds.

Never give it the specialist's report or the reviewer's verdict: the critic judges only what is visible.

**Timing.** The critic only reads images, so it may run in parallel with the reviewer, on the specialist's own `presentation_set` images. These come from fixed standard views, so the specialist cannot pick flattering angles. Fall back to the reviewer's PRESENTATION images when the specialist did not render a set.

**Disagreement.** When the reviewer and the critic rate the same problem at different severities:
- **Visual severity** (how it looks, what it reads as: shapes, proportions at a glance, materials, appeal): the critic's rating stands by default. Overrule it only after you have looked at the cited images yourself, and log why.
- **Measured severity** (topology, UVs, weights, exposure numbers, part sizes against the plan): the reviewer's rating stands by default; it measured.
- **Brief-mandated features:** before you accept a defect about an asymmetry, a notch, a scar, damage or an odd shape from either side, check the brief's identity traits and style. A feature the brief asks for is not a defect; at most, it does not read as intended.

Write down in the log which one you side with and why. Silhouettes and close-ups settle most disputes in seconds. In run bf-20261004-173742 the critic was right both times it disagreed with the reviewer on visual severity, and the reviewer wrongly flagged the brief's deliberate ear notch as damage.

**Merge.** The stage verdict is the worse of the two verdicts. The issue list is the union of both, without duplicates. Route each critic issue by its `domain`:
- **This stage's domain:** it goes into the fix round like any review issue.
- **A later stage's domain:** carry it into that stage's brief as a requirement.
- **An earlier, closed stage's domain** (for example, the shot stage reveals a modeling problem): ask the user with `AskUserQuestion` whether to reopen that stage for one fix round. Reopening means: snapshot, `SendMessage` to that stage's specialist, its review, then re-run the stages after it that depend on the change. A fur groom has to be regrown on an edited mesh.

Never close a stage while a critic BLOCKER or MAJOR is open without either fixing it or the user accepting it.

### 3c. Gate

- `VERDICT: PASS`: close the stage and go to the next stage.
- `VERDICT: PASS_WITH_ISSUES` with only MINOR issues left (reviewer and critic together): close the stage. The MINOR issues go into the final report.
- `VERDICT: FAIL`, or BLOCKER or MAJOR issues left, with fixes done < 3: run a fix round (3d).
- BLOCKER or MAJOR issues still open after fix 3: stop the loop for this stage and go to 3e.

The budget per stage is up to **3 fix iterations**, so up to **4 reviews** per stage.

### 3d. Fix round K (K = 1, 2, 3)

1. Snapshot: `bf.snapshot(RUN_ID, "s{S}-{D}-iter{K}")`. This is the state before fix K.
2. Send the full review report to the **same specialist** with `SendMessage`, using the recorded agent id. The specialist resumes with its whole context. The message says:
   "Fix round K of 3. The review below is authoritative. Fix every BLOCKER, then every MAJOR. Fix a MINOR issue only when it is quick and in a part you are changing anyway. Do not rebuild from scratch unless an issue requires it. Return an updated COMPLETION REPORT with a FIXES section: one line per issue, marked fixed or not fixed with a reason."
   Point the specialist at the reviewer's evidence JSON for each measured issue, so it re-measures with the reviewer's method. When a later review shows that a "fixed" claim did not hold, say so in the next fix message, with both numbers.
   Name the parts each issue touches (plan part or vertex-group names, such as `head` or `hand.L`). The specialist checks its fix with `bf.part_view(RUN_ID, <part>)`, and the DELTA reviewer renders the same parts.
3. End your turn. The notification wakes you when the specialist is done.
4. Review again (3b) with N = K.
5. **Regression rollback.** Roll back if either of these holds:
   - the new review has more BLOCKERs than the review before it
   - the specialist reports that it broke the scene

   To roll back:
   1. Run `bf.rollback("<s{S}-{D}-iter{K} snapshot>")`.
   2. Reload the helper.
   3. Tell the specialist with `SendMessage` that the scene was restored to the state before fix K and why. Ask it to use a different approach.

   The rollback counts against the budget of 3.

### 3e. Out of budget

Stop. Do not start further stages on their own. Show the user:
- the remaining issues, each with severity and evidence path
- the verdict history of this stage

Then ask with `AskUserQuestion`:
- continue with the next stage anyway
- stop here and keep the current state (Recommended when BLOCKERs remain)
- roll back to the start of this stage, using the `iter0` snapshot

## 3f. Stage prompts for game targets and locomotion

- Texturer, rigger: add ASSET_HELPER and the game target fields to the prompt. When the modeler kept a high-poly copy (`<Asset>_high` collection), name it in the texturer's prompt: it bakes normal and AO from it with `bfa.bake_from_high`.
- Texturer with user or generated references and a request to texture from them: say so in the stage goal ("project the references, then fix unseen areas, then bake").
- Animator and its reviewer: the gait fields, and the rigger's foot-contact bone for each foot (from the rigger's report).
- With research on: give the texturer the picked photos for coat or surface colour, pattern and how fur lies; give the rigger and animator the photos for joint positions and posture.
- Critic for an animation stage: the reviewer's frame sheet and footfall chart with their layouts, instead of the presentation views.

## 3g. Export (game targets only)

After the last stage closes and before the final review:
1. `bfa.game_report(<meshes>, armature=<rig or None>, budget_tris=<brief>, max_influences=4, max_materials=<brief>, max_bones=<brief>)`. It stays the final check of the budget (the modeling gates use `bfm.tri_budget`); `<meshes>` never includes the `<Asset>_high` bake source.
2. Each issue has an owner: transforms and triangles → modeler; UVs, materials, procedural nodes → texturer; bones, weights, influences → rigger; actions → animator. Send each owner its issues in one fix round (`SendMessage`, same rules as 3d, snapshot first). Then run the report again. Issues left after that: ask the user whether to export anyway.
3. `bfa.export_asset(RUN_ID, <meshes>, armature=<rig>, engine=<brief>, fmt=<brief>)`. Compare its `reimport` with the scene: same mesh count (rigid parts are separate objects unless the model was assembled with `game=True`, which a game target must use), triangles within 5%, bones equal to the deform bone count, every action present, images embedded. A mismatch goes in the final report as an issue.
4. The export file path goes into the final report under Result.

## 4. Final review

After the last stage closes, spawn one more `blenderflow:reviewer` with scope `FINAL`:
- all domains that were built
- every object
- an explicit match of the result against the original request, point by point

Then run the critic (3b+) on the final presentation set and the final image, and with a likeness reference the Likeness gate (then `bfm.remove_guides()` once more).

The final review closes the task, unless it or the critic finds a BLOCKER or MAJOR. In that case, ask the user with `AskUserQuestion`:
- reopen the owning stage for a fix round (Recommended)
- accept and finish

Otherwise its issues go into the final report, together with the critic's ranked IMPROVEMENTS.

## 5. Final snapshot and file state

1. Take `bf.snapshot(RUN_ID, "final")`.
2. Do not save the user's file yourself. Ask with `AskUserQuestion`:
   - leave the scene unsaved in Blender (Recommended)
   - save as a new file next to the user's file; give the path
   - overwrite the user's file; offer this only when there is one

   A rollback during the run means the open file is now a snapshot copy. Say so when you ask.

## 6. Final report to the user

Give, in this order:
1. **Result**: one sentence. Final verdict.
2. **Stages**: per stage, the verdict of each iteration in order, for example `modeling: FAIL, then PASS_WITH_ISSUES, then PASS`, and the fix count.
3. **Objects created or changed**: names, plus materials, bones and actions.
4. **Remaining issues**: severity, the line, and the evidence path. Or "none".
5. **Evidence**: the review dir path, plus the 2 to 4 most useful sheets. Read them yourself before you cite them.
6. **Snapshots**: the snapshot dir, and which snapshot holds the final state.
7. **Assumptions**: the brief fields marked default or inferred.
8. **Export** (game targets): the file, engine preset, and the re-import check.
9. **Cost**: tokens, tool uses and minutes per stage and in total, from the log. Split modeling into plan and blockout, parts (the sum and each unit), assembly, and cleanup, so per-part cost can be compared with a single-modeler run.
10. **Research** (when it ran): the subject researched, the measurements used with their sources, and the photos with source page, author and licence.
11. **References**: blueprint only, or which views used generated references, the models used, images used out of the run budget and their cost. Include the blueprint sheet and the accepted reference images among the evidence.
12. **Likeness** (with a likeness reference): the LIKENESS score at each gate and review, the final likeness sheet, which views were redrawn from the user's image or dropped (and fell back to the blueprint), and the original-design note when it applied.

Keep a running log in `<run_dir>/log.md`: spawns, agent ids, phases, gate numbers, reference generations (model, cost, accepted or not), verdicts, snapshots, rollbacks. Append to it after every gate. If the session dies mid-run, the log shows where it stopped.

After every log append (every reference generation, phase report and gate), run `bf.gallery(RUN_ID)` through `execute_blender_code` when no agent is running. It rewrites `<run_dir>/gallery.html` (references with their prompts, gate and review renders, step sheets, the log tail; the page reloads itself) and opens it in the browser the first time an image exists. Tell the user its path once.
