# Review checks: lighting

Read by the blenderflow reviewer for the `lighting` domain. In a DELTA review, run only the checks that the earlier issues and the changed objects touch.

## Shot (lighting and render)

- **Image.** Read the specialist's final image with `Read`. Run `bf.shot_report(image, [subject], focus_target=<point that must be sharp, e.g. between the eyes>)` and save the JSON.
- **Exposure.**
  - `clipped_pct` above about 0.5 on the subject or sky is an issue, unless a light source is deliberately in frame.
  - `crushed_pct` must fit the mood.
  - Mean luminance must fit the mood.
- **Noise.** `noise_sigma` above about 0.01, or visible noise or fireflies in fur or volumes, is an issue.
- **Focus.** With depth of field on, `focus_error_m` should be within about 2 cm for a close-up. The subject's face or eyes must be sharp in the image.
- **Composition.**
  - The subject must not be cropped unintentionally (check `cropped` and `subject_bbox_frame`).
  - It should sit at a deliberate placement (`distance_to_nearest_third`).
  - It should have a readable silhouette against the background.
- **Light and atmosphere.**
  - The key light is readable.
  - Fur gets a rim or back light where the brief wants atmosphere.
  - The atmosphere (`world_volume` or volume objects) is visibly present but does not wash out the subject.
  - The light colours fit the brief's mood.
- **Reproducibility.**
  - The scene camera and the render settings are left in place.
  - The final image path exists.
  - To confirm the shot, re-render a small preview with `bf.render_shot(review_path, res_pct=25, samples=32, time_limit=20)`. Never re-render the final at full resolution.

## Scenes and atmosphere

- Review renders are short, bounded previews: noise in fog or volumes at review resolution is expected and not an issue on its own. Judge noise only on the final image.
- When a concept image exists, compare the shot's composition and mood with it (hero placement, sky, light direction, fog density). A clear mismatch in mood or composition: MAJOR.
