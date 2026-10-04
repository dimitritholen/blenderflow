# blenderflow

A Claude Code plugin that runs a multi-agent **build → review → fix** loop against a running Blender.

You describe what you want ("Model a low-poly wooden chair and give it a wood material"). The orchestrator works out which specialists the job needs and runs them as a chain: modeler, then texturer, then rigger, then animator, then lighter. After each stage, a separate reviewer inspects the result. It saves a render or viewport capture for every finding and returns a strict verdict. On `FAIL` or `PASS_WITH_ISSUES`, the same specialist gets the report and fixes its work, up to three times per stage. A final review closes the task.

## How it works

| Piece | What it does |
| --- | --- |
| `skills/build` (`/blenderflow:build`) | The orchestrator. It runs in your main session because subagents cannot spawn subagents. It asks about unclear scope (style, poly budget, engine, animation length) in one `AskUserQuestion` round. Then it writes a brief, snapshots the scene, spawns specialists and reviewers one at a time, gates on the verdict, and reports. |
| `agents/modeler.md` | Geometry: real-world scale, applied transforms, origins, clean manifold topology, poly budget. |
| `agents/texturer.md` | UVs, materials and fur/hair grooms: margins, no overlap, low stretch, correct colour spaces, slot assignment, hair curves bound to the surface, a look-check in the target engine. |
| `agents/rigger.md` | Armature, weights, IK/FK, deformation at extreme poses. |
| `agents/animator.md` | Keyframes: frame range and fps, clean F-curves, planted feet, loops. |
| `agents/lighter.md` | The shot: camera, lights, world and volumetric atmosphere, colour management, render settings, and the final render, with exposure, noise, focus and composition targets. |
| `agents/critic.md` | Judges whether the result looks like what you asked for. It works from images and the original request only, never from the specialist's report: a blind read ("what is this?"), identity traits of the subject, a word-by-word request match, and ranked improvements for each domain. It never touches Blender. |
| `agents/reviewer.md` | Read-only inspection. It returns the verdict contract below, with an evidence path on every issue. |
| `scripts/bf_blender.py` | A helper that agents load into Blender through `execute_blender_code`. It handles snapshots and rollback, deterministic renders from temporary cameras, viewport captures (wireframe, face orientation), and numeric checks for meshes, UVs, materials, rigs and animation. `topology_report` checks deformation topology: edge rings and poles per joint (from the rig, or from given joint positions before rigging), quad ratio, valence, non-planar and skinny faces, density spread and self-intersection. It also provides a scene fingerprint, so the reviewer can prove it changed nothing, and cleanup of temporary review objects. |

### The loop, per stage

1. The orchestrator saves a snapshot, `s<stage>-<domain>-iter0.blend`, to the run directory with `save_as_mainfile(copy=True)`. Your own file is never touched.
2. The specialist builds and returns a completion report: what it built, object names, assumptions, and known limitations.
3. A fresh reviewer inspects the result, renders a standard presentation set (beauty, front, side, silhouettes, identity close-ups) and returns a verdict. A fresh critic then judges those images against your request, without seeing any reports. The stage verdict is the worse of the two.
4. On `FAIL` or `PASS_WITH_ISSUES`, the orchestrator snapshots again and sends the report to the same specialist with `SendMessage`, so the specialist keeps its context. Then it reviews again. A fix round that adds BLOCKERs is rolled back to its snapshot.
5. The loop allows up to 3 fix rounds, so up to 4 reviews per stage. If issues remain after that, the orchestrator stops and shows them with evidence. It does not loop further.

The orchestrator hears that an agent finished through the Agent result or its completion notification. It never polls. There is one Blender instance, so agents never run in parallel.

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
- **No other runtime.** blenderflow ships no hooks and no executables. The helper is Python that runs inside Blender's own interpreter, so it works the same on Windows, macOS and Linux.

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

At the end, the orchestrator asks whether to leave the scene unsaved, save it as a new file, or overwrite your file. It never overwrites a saved file without asking. After a rollback, the open file is a snapshot copy, and the orchestrator says so.

### Changing models

All agents use `model: inherit`. To pin one, for example a cheaper model for the specialists, edit the `model:` line in `agents/*.md`.

## Limits

- **Single Blender instance.** All Blender work is sequential.
- **Viewport captures need a visible 3D viewport.** Renders do not; they use temporary cameras.
- **Heuristic numeric checks.** UV overlap, island gap, seam padding and joint volume are measured on a raster and with geometric proxies. The reviewer pairs every number with an image.
- **Rollback replaces the open file** with the snapshot copy, so the open file's path changes to the snapshot.

## License

MIT
