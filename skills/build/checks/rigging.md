# Review checks: rigging

Read by the blenderflow reviewer for the `rigging` domain. In a DELTA review, run only the checks that the earlier issues and the changed objects touch.

## Rigging

- **Structure.** Read `bf.rig_report(armature)`:
  - naming convention, unmatched sides, default names
  - single root, hierarchy
  - deform versus control bones
  - unweighted verts, non-normalised weights, influence count
  - groups without bones, deform bones without groups
- **Extreme poses.** Run `bf.pose_test(RUN_ID, armature, poses, prefix="s<S>_iter<N>_pose")`. Use poses for elbows and knees at about 120° bend, shoulders at about 90° raise, and spine and forearm twist at about 90°. Use the rig's real bone names. `thickness_ratio` below 0.85 means volume loss; collapse under twist means candy-wrapper. `Read` the returned `sheet` (all poses in one image); open a single pose render only to look closer.
  - On an IK rig, the IK overrides FK rotations of the leg bones. Pass the rig's IK/FK switch through `props`, for example `props={"foot_ik.L": {"ik_fk": 0}, "foot_ik.R": {"ik_fk": 0}}`. `pose_test` restores it afterwards and refreshes the drivers.
  - `pose_test` detaches the armature's action while it runs, so renders show the test pose even on an animated rig, and it reattaches the action afterwards.
  - Never change the IK/FK switch, the action or `action_influence` by hand.
- **IK/FK.** Read `bf.ik_test(armature)`. A tip-to-target distance above 0.01 m for a reachable target means broken IK. FK must work through the pose_test rotations.
- **Rigid parts.** In `bf.rig_report()` or by inspection, rigid parts (identified by `bf_rigid` object property or `bf_rigid_parts` mesh property) must carry exactly one bone at 100% weight, or use bone parenting. In pose_test renders, rigid parts must stay attached to their parent bone (no gap opening or separation) and never deform at extreme poses. For game targets, rigid islands in a joined mesh must have no vertex exceeding the influence limit.
- **Joint topology.** Run `bf.topology_report([mesh], armature=armature)`. It lists, per joint, the edge rings and the poles in the bend zone. Weigh it with the pose renders: a joint that flags here and also creases in a render is a real issue.
- **Rest pose.** The helper restores it. Confirm with a fingerprint match and a rest render. The fingerprint covers pose, constraint influences, custom properties, the action and drivers.

## Game rigs and quadrupeds

- Game target: `bfa.game_report([meshes], armature=<rig>, max_influences=4, max_bones=<brief>)`. Deform bones under control bones, more than one deform root, vertices over the influence limit, or unweighted vertices: MAJOR each (they break or distort on import).
- Quadrupeds: the carpus (fore) and hock (hind) must bend backward and the stifle and elbow the right way in the pose tests; a joint bending the wrong way is a BLOCKER. Check spine flexion and extension and the neck down to grazing for volume loss.
