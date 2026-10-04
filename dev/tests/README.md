# blenderflow helper tests

Headless tests for the Python helpers (`bf_blender.py`, `bf_model.py`, `bf_assets.py`,
`bf_openrouter.py`, `bf_research.py`). They run against the `bpy` module, so no Blender
install or UI is needed; OpenRouter and Wikimedia Commons are replaced by local mock servers.

Setup (once):

    uv venv -p 3.13 .bpyenv && uv pip install -p .bpyenv bpy==5.2.2

Run from the repo root (on Windows use Git Bash and `.bpyenv/Scripts/python.exe`):

    PY=.bpyenv/bin/python BF_SCRIPTS=scripts bash dev/tests/run_all.sh

Every line should read OK (or a count above 0 for the mock tests). Outputs land in
`<temp>/blenderflow/bf-test-*`, where `<temp>` is Python's `tempfile.gettempdir()`; look at the PNGs there to check sheets and overlays by eye.
The mock OpenRouter tests point `XDG_CONFIG_HOME` and `APPDATA` at the temp dir, so
they never touch your real blenderflow config or key. "EGL Error" lines from headless rendering are harmless.
