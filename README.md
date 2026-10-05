# blenderflow

A Claude Code plugin that runs a multi-agent **build → review → fix** loop against a running Blender.

You describe what you want ("Model a low-poly wooden chair and give it a wood material"). The orchestrator works out which specialists the job needs and runs them as a chain: modeler, then texturer, then rigger, then animator, then lighter. After each stage, a separate reviewer inspects the result. It saves a render or viewport capture for every finding and returns a strict verdict. When BLOCKER or MAJOR issues are open, the same specialist gets the report and fixes its work, up to three times per stage. MINOR issues go into the final report. A final review closes the task.

## How it works

| Piece | What it does |
| --- | --- |
| `skills/build` (`/blenderflow:build`) | The orchestrator. It runs in your main session because subagents cannot spawn subagents. It asks about unclear scope (style, poly budget, engine, animation length) in one `AskUserQuestion` round. Then it writes a brief, snapshots the scene, spawns specialists and reviewers one at a time, gates on the verdict, and reports. |
| `agents/modeler.md` | Geometry, built like an artist would: a plan with a blueprint, then blockout, primary forms, secondary detail and cleanup, each phase against the blueprint or reference images. Real-world scale, applied transforms, origins, clean manifold topology, poly budget. |
| `agents/texturer.md` | UVs, materials and fur/hair grooms: margins, no overlap, low stretch, correct colour spaces, slot assignment, hair curves bound to the surface, a look-check in the target engine. |
| `agents/rigger.md` | Armature, weights, IK/FK, deformation at extreme poses. |
| `agents/animator.md` | Keyframes: frame range and fps, clean F-curves, planted feet, loops. |
| `agents/lighter.md` | The shot: camera, lights, world and volumetric atmosphere, colour management, render settings, and the final render, with exposure, noise, focus and composition targets. |
| `agents/critic.md` | Judges whether the result looks like what you asked for. It works from images and the original request only, never from the specialist's report: a blind read ("what is this?"), identity traits of the subject, a word-by-word request match, and ranked improvements for each domain. It never touches Blender. |
| `agents/reviewer.md` | Read-only inspection. It returns the verdict contract below, with an evidence path on every issue. |
| `scripts/bf_model.py` | The modeler's toolkit, loaded into Blender next to `bf_blender.py`. Artist-level operations (select by part, normal and region; extrude, inset, bevel, loop cut at a height, pull with falloff, smooth, mirror; skin, revolve and tube builders), each returning what it touched. Parts as vertex groups. The modeling plan and blueprint (with a target box and count per part), reference-image import at real scale, `silhouette_match` (exact projected silhouette against the target, as IoU with a diff image), `part_match` and `geometry_checks` (every planned part present, counted, placed and sized; floating pieces found), step sheets with the target outline and part boxes drawn in, and the modeling journal. |
| `scripts/bf_assets.py` | Textures that survive export, and the export itself. `project_reference` bakes the front and side references onto an object's UVs. `bake_material` bakes procedural or multi-slot materials into image textures and swaps in an image-only game material. `game_report` checks transforms, triangle budget, materials, UVs, a deform-only bone hierarchy and influences per vertex. `export_asset` writes FBX or glTF with engine presets (Unity, Unreal, Godot) and re-imports the file to verify it. |
| `scripts/bf_openrouter.py` | Optional OpenRouter client for reference images. Standard library only; runs as a separate process with Blender's own Python. OAuth PKCE login, model ranking per task, budgeted generation. Never prints the API key. |
| `scripts/bf_blender.py` | A helper that agents load into Blender through `execute_blender_code`. It handles snapshots and rollback, deterministic renders from temporary cameras, viewport captures (wireframe, face orientation), and numeric checks for meshes, UVs, materials, rigs and animation. `topology_report` checks deformation topology: edge rings and poles per joint (from the rig, or from given joint positions before rigging), quad ratio, valence, non-planar and skinny faces, density spread and self-intersection. It also provides a scene fingerprint, so the reviewer can prove it changed nothing, and cleanup of temporary review objects. |

### The loop, per stage

1. The orchestrator saves a snapshot, `s<stage>-<domain>-iter0.blend`, to the run directory with `save_as_mainfile(copy=True)`. Your own file is never touched.
2. The specialist builds and returns a completion report: what it built, object names, assumptions, and known limitations.
3. A fresh reviewer inspects the result, renders a standard presentation set (beauty, front, side, silhouettes, identity close-ups) and returns a verdict. A fresh critic then judges those images against your request, without seeing any reports. The stage verdict is the worse of the two.
4. While BLOCKER or MAJOR issues are open, the orchestrator snapshots again and sends the report to the same specialist with `SendMessage`, so the specialist keeps its context. Then it reviews again, as a DELTA review: the earlier issues plus the checks the change touched. A stage with only MINOR issues left closes; those issues go into the final report. A fix round that adds BLOCKERs is rolled back to its snapshot.
5. The loop allows up to 3 fix rounds, so up to 4 reviews per stage. If issues remain after that, the orchestrator stops and shows them with evidence. It does not loop further.

The orchestrator hears that an agent finished through the Agent result or its completion notification. It never polls. There is one Blender instance, so agents never run in parallel.

### The modeling stage

Modeling runs one of two flows. A plan with more than one unit uses the hybrid per-part flow. Single-unit plans, scenes and light mode use the classical whole-subject flow.

**Classical flow (plan with one unit, scenes, light mode):**

1. **Plan.** The modeler writes `plan.json`: real dimensions, the parts with a technique, a target box and a count each (box, revolve, tube, skin, boolean, geometry nodes), which part carries which identity trait, and front and side outlines in metres. `save_plan` validates it and draws a blueprint sheet.
2. **References** (optional, OpenRouter). The orchestrator generates a front view, then a side view with the front as reference image, imports both at the plan's scale as image guides behind the model, and checks that their proportions agree with the plan and with each other. A view that fails falls back to the blueprint.
3. **Blueprint gate.** The critic judges the blueprint silhouettes (and the references) before any geometry exists: would a stranger name the subject from these outlines?
4. **Blockout.** Rough volumes at real size. Then a gate: `silhouette_match` (shape IoU at least 0.75, metric IoU at least 0.65 for front and side), `geometry_checks` (no missing parts, right counts, nothing floating) and a critic pass on the silhouettes. Up to 2 fix rounds.
5. **Primary forms, secondary detail, cleanup.** Each phase keeps the silhouette numbers up and ends with a step sheet. Cleanup ends with the completion report, and the normal review loop takes over.

**Hybrid per-part flow (multi-unit subjects):**

1. **Plan** (whole subject). Identical to above: `plan.json` with dimensions, parts, techniques, identity traits, and outlines. Each part now includes a `unit` field (e.g. a mirrored pair, or independent limbs) and an `assembly` mode (`join` for boolean union, `rigid` for separate parented objects). Proportions are locked here.
2. **References and blueprint gate** (whole subject). Same as above.
3. **Blockout** (whole subject). Same proportions lock as the classical flow: `silhouette_match`, `geometry_checks`, and critic gate. Up to 2 fix rounds.
4. **Part split.** After the blockout gate is locked, `bfm.part_split` cuts the subject into one closed object per unit. Neighbouring units overlap by one ring, so assembly has material to join; the blockout stays as a hidden reference.
5. **Per-unit refinement.** A fresh modeler agent refines each unit in its own focused context, working through primary forms and secondary detail. Each unit gets a numeric gate: `part_match` (part box and count) plus `part_scope_check` (proof the modeler touched no other object). No per-part critic; the critic judges the assembly only, to keep cost down.
6. **Assembly.** `PHASE: assembly` runs `bfm.assemble`: an exact boolean union of `join` units with seams smoothed and part vertex groups preserved. `rigid` parts stay as separate parented objects tagged `bf_rigid`, each weighted 100% to one bone in the rig. For game targets, rigid parts become islands listed in `bf_rigid_parts`.
7. **Cleanup and final critic.** One critic gate follows assembly, then cleanup. The normal review loop then takes over.

**Why.** A modeler working on one small, focused part in a short context is expected to do better than one modelling the whole subject in one go; the shared blockout keeps the parts' proportions consistent. The idea follows the per-part workflow in "Creating 3D Character with AI in 1 Min vs 1 H vs 10 H" (Stefan 3D AI, https://www.youtube.com/watch?v=VeOU0FnTjjc).

**Your own references.** Attach or point to front and side images (or one character sheet with both): `reference_split` cuts a sheet into views, and they are imported at the real height you give. Your images are never regenerated.

**Scene mode.** For environments (a landscape with a castle), the plan lists elements (terrain, structures, vegetation, scatter) with boxes, one hero, a planned camera and a mood. References are one perspective concept image from that camera. `layout_sheet` shows the camera view next to a top-down map, and `scene_checks` checks that elements exist, stand on the terrain, and that the hero sits well in the frame. The lighter starts from the planned camera.

The modeler works in small steps with `bf_model.py` operations and writes every step, with its reason, to `modeling_journal.md`. The reviewer reruns `silhouette_match` and reads the journal.

### Why these checks

The modeling checks follow recent benchmarks of frontier models building Blender geometry through code and the Blender MCP (3DHarnessBench, 3DCodeBench, Thinking in Blender, 2026):

- **Part-level measurements** (a target box and count per part) gave the clearest gains in geometry and topology, more than whole-object measurements alone.
- **Camera information with every image** helped more than grid overlays, so every sheet carries a caption with each panel's direction, projection and scale, and no grid.
- **Floating and disconnected parts** were the most common defect in models that otherwise rendered fine, so `connectivity_report` looks for them in every geometry review.
- **A fixed correction order** (missing parts, overall proportions, part placement, attachment, silhouette, local shape, detail) is used in fix rounds and in the critic's ranking.
- **Staged building with checks between stages** improved results, while errors in early stages carried through; hence the blueprint and blockout gates.

### Research for realistic subjects

When a request asks for a realistic result and the subject is a real kind of thing (a deer, a car model, a real building), the plugin researches before it plans, instead of modeling from memory:

1. **Measurements** from the web (shoulder height, body length, head size), with sources, in `research/research.md`.
2. **Real photos** from Wikimedia Commons (`bf_research.py`), with each file's source page, author and licence in `research/manifest.json`; other web images can be added by direct URL (recorded with licence "unknown").
3. **Picking**: a numbered contact sheet of the candidates (`photo_sheet`), and the clearest side and front views chosen.
4. **Redrawing** the chosen photos into clean orthographic side and front views with an OpenRouter image model (`redraw_side`, `redraw_front`), so the blueprint is anchored to a real animal rather than to the modeler's guess.
5. The modeler plans from the measurements, photos and redraws; the critic judges "realistic" against the real photos in every stage.

Photos are private modeling references: they stay in the run directory and are never imported into your scene or exported. The final report lists their sources and licences. This is not legal advice; check the licences yourself for commercial work.

### Game assets and locomotion

- **Export** (when the request names a game engine or format): the orchestrator runs `game_report`, sends each issue to the stage that owns it for one fix round, exports, and checks the re-imported file against the scene.
- **Locomotion** (walk, trot, run, canter, gallop): `gait_spec` gives the footfall timing per gait (quadruped walk, trot, canter, transverse and rotary gallop; biped walk and run) as touchdown and lift-off frames per foot. `footfall_chart` measures the animation against it and draws a chart; `frame_sheet` shows every frame side-on, so the critic judges motion and not just poses. The gait values are typical starting points from locomotion studies, not exact for any one animal.
- **Quadruped rigs**: the rigger has a bone layout for four-legged animals (backward-bending carpus and hock, spine, neck, tail) and matching pose tests.

### Reviewer verdict contract

```
VERDICT: PASS | PASS_WITH_ISSUES | FAIL
SCOPE: <domain(s) reviewed, objects, frame range>
ISSUES:
- [BLOCKER|MAJOR|MINOR] <one-line problem> — object/bone/material: <name> — evidence: <path> — suggested fix: <one line>
CHECKS RUN: <list, each marked ok / issue / n.a.>
CLEANUP: <temp objects removed, scene state restored: yes/no>
```

`FAIL` means at least one BLOCKER. `PASS_WITH_ISSUES` means only MAJOR or MINOR issues.

## Prerequisites

- **Claude Code** with plugin dependency support. Tested on 2.1.289.
- **Blender 5.1 or later**, running, with the official Blender Lab MCP Server add-on enabled and connected. Tested on Blender 5.2.2 LTS.
- **The MCP server registered under the name `blender`**, so its tools appear as `mcp__blender__*`. The agents' tool allowlists use those names. The agents deliberately leave out the `*_for_cli` tools, because those start a second, background Blender.
- **The `blender-skills` plugin** from [ra100/blender-claude-plugin](https://github.com/ra100/blender-claude-plugin). blenderflow declares it as a dependency (`blender-skills@blender-claude-marketplace`). Claude Code installs it automatically once its marketplace is added. Add that marketplace first:

  ```
  claude plugin marketplace add ra100/blender-claude-plugin
  ```

- **git**, with read access to this private repository (see below).
- **No other runtime.** blenderflow ships no hooks and no executables. The helpers are Python that runs inside Blender's own interpreter, and the OpenRouter client runs as a separate process with that same interpreter, so it works the same on Windows, macOS and Linux.
- **Optional: an OpenRouter account with credits**, for reference images.

## Install (private marketplace)

This repository is private. Claude Code clones it with your machine's existing git credentials and never prompts, so set up access first.

**HTTPS, recommended for GitHub:**

```
gh auth login
gh auth setup-git
```

If you have no GitHub SSH key, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` so Claude Code skips the SSH probe. A `GITHUB_TOKEN` in the environment alone does not authenticate the clone. It works only through a credential helper, such as the one `gh auth setup-git` installs.

**SSH:** the key must load without a passphrase prompt, for example through `ssh-agent`, and `github.com` must already be in `known_hosts`.

Then add the marketplace and install:

```
claude plugin marketplace add ra100/blender-claude-plugin
claude plugin marketplace add dimitritholen/blenderflow
claude plugin install blenderflow@blenderflow-marketplace
```

Restart Claude Code, or run `/reload-plugins` in an open session.

To update later:

```
claude plugin marketplace update blenderflow-marketplace
claude plugin update blenderflow@blenderflow-marketplace
```

Background auto-update for a private marketplace needs a credential helper that answers without prompting. `gh auth setup-git` covers this.

### Permissions

Plugin agents cannot set their own permission mode. Unless you run in a permissive mode, allow the Blender MCP tools once, in `~/.claude/settings.json` or the project's `.claude/settings.json`:

```json
{
  "permissions": {
    "allow": ["mcp__blender"]
  }
}
```

Without this, background specialists may stall on permission prompts.

With references on, the orchestrator runs `bf_openrouter.py` through Bash with Blender's Python. Claude Code asks for permission the first time; allow it for the session or add a matching `Bash(...)` rule.

## Reference images with OpenRouter (optional)

On the first run that involves modeling, the orchestrator asks once whether to use OpenRouter image models for reference images, and remembers the answer. If yes, it opens the OpenRouter login in your browser (OAuth PKCE, a localhost callback). The key that OpenRouter issues is stored on your machine and never shown to any agent.

| What | Where |
| --- | --- |
| Settings and model preferences | `config.json` in the config dir: Windows `%APPDATA%\blenderflow`, macOS `~/Library/Application Support/blenderflow`, Linux `~/.config/blenderflow` |
| The key | `credentials.json` in the same dir, owner-only permissions. `OPENROUTER_API_KEY` in the environment overrides it. |
| Images and cost per run | `<run dir>/openrouter_usage.json` |

`config.json`:

```json
{
  "use_openrouter": true,
  "max_images_per_run": 10,
  "model_preferences": {
    "reference_front": ["google/gemini-3-pro-image", "openai/gpt-image-2", "..."],
    "reference_side":  ["google/gemini-3-pro-image", "bytedance-seed/seedream-5-0-pro", "..."]
  }
}
```

**Model choice.** The client reads OpenRouter's image model list and keeps the models that can do the task: raster output, and for the side view a model that accepts a reference image. It takes the first one from your preference list. If none of those is available, it takes the cheapest capable model. The default lists are a starting point, not a benchmark result: edit them freely. Check the ranking with:

```
"<blender python>" scripts/bf_openrouter.py models --task reference_front --costs
```

**Budget.** At most `max_images_per_run` images per run (default 10), counting regenerations. Failed generations are not billed and do not count. When the budget is used up, the run continues on blueprints.

**Commands.** `status [--check]`, `set use_openrouter true|false`, `set max_images_per_run N`, `login --prepare` / `login --wait`, `logout`, `models --task ...`, `generate ...`, `usage --run-dir ...`. Each prints one JSON object. `logout` deletes the stored key; revoke it in your OpenRouter account as well.

## Usage

Start Blender, connect the MCP add-on, and in Claude Code run:

```
/blenderflow:build Model a low-poly wooden chair and give it a wood material
```

Other examples:

```
/blenderflow:build Model a stylised treasure chest, texture it with painted wood and iron bands, rig the lid and animate it opening over 2 seconds
/blenderflow:build Rig the existing "Robot" mesh with IK legs
/blenderflow:build Model a fluffy rabbit with fur, then render an atmospheric shot
```

Everything a run writes goes under `<os temp dir>/blenderflow/<run id>/`:

- `brief.md`: the brief, with the original request word for word
- `log.md`: spawns, verdicts, snapshots, rollbacks
- `snapshots/*.blend`: the scene before every specialist run, plus `final.blend`
- `review/*.png` and `review/*.json`: the reviewer's evidence
- `plan.json` and `modeling_journal.md`: the modeling plan and every modeling step with its reason
- `reference/`: the blueprint sheet, generated reference images with their prompts, and the extracted masks
- `steps/*.png`: the modeler's step sheets (front, side, top, 3/4, with the target outline in red)
- `openrouter_usage.json`: reference images generated in this run, models and cost

At the end, the orchestrator asks whether to leave the scene unsaved, save it as a new file, or overwrite your file. It never overwrites a saved file without asking. After a rollback, the open file is a snapshot copy, and the orchestrator says so.

### Changing models

| Agent | Model | Why |
| --- | --- | --- |
| orchestrator | your session's model | it runs in the main session |
| modeler | `opus` | shape judgement and planning decide the whole result |
| critic | `opus` | visual judgement of the images is the quality gate |
| reviewer | `sonnet` | mostly runs helper checks and reads their numbers |
| texturer, rigger, animator, lighter | `sonnet` | work from the brief with helper checks |

Change the `model:` line in `agents/*.md` (`opus`, `sonnet`, `haiku` or `inherit`).

### Speed and token use

Most of a run's cost comes from three things: how many reviews run, how many images agents read (each stays in context and is re-sent with every later call), and slow renders. blenderflow keeps them down:

- **Fix rounds only for BLOCKER and MAJOR.** MINOR issues are reported, not looped on.
- **DELTA reviews in fix rounds.** Only the earlier issues and the checks a change touched; the critic is skipped when nothing visible changed.
- **Cheap renders.** Workbench for geometry, rigging and animation reviews; the target engine only for texturing, lighting and the final review, at 512 px, 16 samples, denoised, with a 20 s limit per Cycles render.
- **Contact sheets.** Views, silhouettes, close-ups, poses and frames are stitched into one image each. One 2×2 sheet of 512 px views costs about as many tokens as 1.3 single 900 px renders did.
- **Render cache.** A render of an identical scene state with identical parameters is reused (`"cached": true`). The key covers the scene fingerprint plus lights, world, cameras, colour management, modifier settings and hair curves.
- **Lean agents.** The reviewer reads only the check files for its domains (`skills/build/checks/`). Specialists preload one blender-skills skill and load others only when needed. `bf.slim` saves full reports as JSON and returns only what needs attention.
- **Measured.** The log records tokens, tool uses and time per spawn, and the final report sums them per stage.

## Limits

- **Single Blender instance.** All Blender work is sequential.
- **Viewport captures need a visible 3D viewport.** Renders do not; they use temporary cameras.
- **References are guides, not truth.** Image models rarely draw a true orthographic view. The consistency check catches large proportion errors, not small ones, and the plan's dimensions always win.
- **Image guides are viewport-only.** Reference empties show only in their orthographic view and never render. They are removed when the modeling stage closes.
- **Heuristic numeric checks.** UV overlap, island gap, seam padding and joint volume are measured on a raster and with geometric proxies. The reviewer pairs every number with an image.
- **Rollback replaces the open file** with the snapshot copy, so the open file's path changes to the snapshot.

## License

MIT
