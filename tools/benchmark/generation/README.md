# Generation benchmark runner

Measures a real Deforum generation through the headless REST API of a **running** Forge Neo and reads the
machine-readable Generation Report (`<timestring>_report.json`, schema 1, engine 1.015+). It does not start or stop
Forge, switch models or touch Forge Core. Standard library only (Pillow is used for PNG checks when installed).

## 1. Start Forge (launcher)

`launch_forge.ps1` reproduces the verified portable-Windows procedure (`environment.bat passive` -> `webui` ->
`COMMANDLINE_ARGS` -> stock `webui.bat`, via a generated CRLF BAT and `Start-Process` with redirected output). It never
edits `config.json`, models or Forge Core.

```powershell
.\launch_forge.ps1 -ForgeRoot "<path to portable Forge root>" -Port 7869            # start, waits for READY
.\launch_forge.ps1 -Action Status -Port 7869
.\launch_forge.ps1 -Action Stop   -Port 7869                                        # stop only the owned process tree
```

- Flags used: `--cuda-malloc --cuda-stream --fast-fp16 --api --deforum-api --api-server-stop --nowebui --server-name 127.0.0.1 --port <Port> --skip-install`
  (the Deforum API needs `--deforum-api`; `--api` alone is not enough).
- READY = HTTP 200 from both `GET /deforum_api/jobs` and `GET /sdapi/v1/sd-models` (`-TimeoutSec`, default 180).
  Prints `READY`, base URL, PID and log paths. On timeout or early exit it keeps the logs, kills only its own tree, exit 1.
- Preflight: ForgeRoot, `environment.bat`, `webui\webui.bat`, `system\python\python.exe` exist; port free; no foreign python
  of this installation running (exit 2, nothing is killed). A second start while the owned instance runs exits 3.
- Ownership record (PID, start time, ForgeRoot, port, logs), generated BAT and logs live in
  `%LOCALAPPDATA%\deforum-neo-classic-forge-launcher\` (override with `-StateDir`), outside the repository.
  Stop re-checks PID + start time, runs `taskkill /PID <pid> /T /F`, then confirms descendants are gone and the port is free.
  This is a forced kill, **not** graceful cancellation.
- Select the model beforehand (`baseline_3d.json` is meant for a Z-Image Turbo checkpoint with its VAE and text encoder; Forge
  preset `zit`, `sd_model_checkpoint` in Forge settings). The launcher uses the current Forge configuration as-is; the runner
  never changes the model but records the active `sd_model_checkpoint`/`forge_preset` from `/sdapi/v1/options` (best effort).
## 2. Run

```text
python run.py --url http://127.0.0.1:7869 --settings baseline_3d.json --warmup 1 --runs 2 --output <results_dir>
```

- Jobs are sent strictly one at a time; each gets a unique `batch_name`; frames go to `<results_dir>/<batch_name>/`
  (via `shifter_output_root`), so earlier files are never mistaken for new ones.
- `--async-png on|off|keep` (default `on`) sets the Forge option `deforum_async_png_writer_enabled` through
  `options_overrides` and requires the report to confirm it.
- Success = `status=SUCCEEDED`, `phase=DONE`, report `Completed`, expected PNG count (all decodable), no `.part`
  leftovers, an MP4 with a valid header, and `timings.total/render_loop/model_call` present.
- A failed POST is never retried (the job may already exist). Exit code 0 = all verified, 1 = failure, 2 = API not ready.
- Output: table on stdout plus `results_<time>.json` / `.csv` in `<results_dir>`; mean/median/min/max exclude warm-up runs.
- `--cond-cache on|off|keep` (default `keep`) sets the Forge option `deforum_conditioning_cache_enabled` for the jobs (A/B switch of the
  job-scoped text-encoder cache, see `scripts/deforum_helpers/conditioning_cache.py`; default ON for missing preference; Overview control, not a generation JSON field).
- Metrics: `total` (primary), `render_loop`, `model_call`, `render_loop - model_call`. Overlapping intervals are not summed.

## baseline_3d.json

Z-Image Turbo, 3D, Keyframe Distribution Off, 1024x576, cadence 4, 6 steps (Euler/Beta, CFG 1), 24 FPS, fixed seed,
non-zero 3D camera motion, Depth-Anything-V2-Small, PNG + MP4, no init image / audio / interpolation / upscale,
Store Frames in RAM off. No local paths or personal prompts.

`max_frames` is 100 on purpose: with cadence 4 the engine writes `max_frames - cadence` PNGs, so this yields exactly
96 output frames (4.0 s at 24 FPS). The runner derives that expectation itself; override with `--expected-frames`.

## Known API limits

- Job status carries `outdir` and `timestring`; the report is the source of timings, not HTML.
- No cancellation guarantee and no model switching through the API; run one benchmark series per model state.
- Engine 1.038+: `timings.total` also covers cleanup after a failed job; successful runs are measured as before. Optional
  additions: `timings.paused/active_render/active_total` (only if the job was paused), `timings.interpolation/upscale/gif`
  (only if attempted), `async_png_writer_state` and `conditioning_cache_state`. `async_png_writer` stays a boolean
  ("a writer was created"); use the state object for what it actually did.
