# Review checks: animation

Read by the blenderflow reviewer for the `animation` domain. In a DELTA review, run only the checks that the earlier issues and the changed objects touch.

## Animation

- **Timing.** Read `bf.anim_report(names, loop=<brief>)` for frame range, fps and duration against the brief.
- **Curves.** From the same report: F-curve spikes, pops between keys, loop seam mismatches.
  - Spikes and pops are candidates, ranked by acceleration relative to the curve's own range. Check every candidate in the frames. A tight but smooth ease on a small-range curve, such as a hip bob, is not a defect.
  - The loop seam compares `frame_end + 1` with `frame_start`: a 24-frame loop has frame 25 equal to frame 1.
- **Sampled frames.** Pick frames with `bf.sample_frames(6)`; it always includes the first and last frame. Render each with `bf.render_view(path, names, "PERSP", engine="BLENDER_WORKBENCH", frame=f, res=384)`, then stitch them with `bf.contact_sheet(paths, <review_dir>/s<S>_iter<N>_frames.png, cols=3)` and `Read` the sheet: poses, popping, readability.
- **Feet.** With a rig, read `bf.foot_slide(armature)`.
  - For a cycle that travels, or a static pose, a planted-foot slide above 0.005 m per frame is foot sliding.
  - For an in-place (treadmill) cycle, the planted foot should move at the belt speed. Judge `contact_speed_spread` and the flat-phase speed against that belt speed. Heel-rock and toe-roll frames may be slower on the ankle bone while the contact point keeps belt speed.
- **Interpenetration.** Read `bf.interpenetration(frames=...)`: mesh overlaps and parts below ground.

## Locomotion cycles

When the brief names a gait (walk, trot, run, canter, gallop):
- `bf.footfall_chart(RUN_ID, <rig>, {foot: bone}, "s<S>_iter<N>_footfall", gait=<gait>)`. A foot more than 0.1 stride off its planned touchdown: MAJOR (more than 0.25: BLOCKER, the gait reads as a different gait). Duty factor out of range: MAJOR. No suspension in a gait that has one: MAJOR. Cite the chart and read it with its layout.
- `bf.frame_sheet(RUN_ID, "s<S>_iter<N>_frames", [meshes])`: every frame side-on. Judge the body: spine flex and extension where the gait has it, head and neck counter-motion, weight shift, hooves or paws that pop or skate. Pass the sheet and the chart to the critic as PRESENTATION for this stage.
