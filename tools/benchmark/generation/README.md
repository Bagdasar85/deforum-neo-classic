# Generation benchmark runner

Measures a real Deforum generation through the headless REST API of a **running** Forge Neo and reads the
machine-readable Generation Report (`<timestring>_report.json`, schema 1, engine 1.015+). It does not start or stop
Forge, switch models or touch Forge Core. Standard library only (Pillow is used for PNG checks when installed).

## 1. Start Forge (separately)

The Deforum API needs its own flag; `--api` alone is not enough.

```text
--cuda-malloc --cuda-stream --fast-fp16 --api --deforum-api --api-server-stop --nowebui --server-name 127.0.0.1 --port 7869 --skip-install
```

Ready when both `GET /deforum_api/jobs` and `GET /sdapi/v1/sd-models` return HTTP 200. Select the model beforehand
(`baseline_3d.json` is meant for a Z-Image Turbo checkpoint with its VAE and text encoder; Forge preset `zit`,
`sd_model_checkpoint` in Forge settings). The runner never changes the model; it records the active
`sd_model_checkpoint`/`forge_preset` from `/sdapi/v1/options` into the results (best effort).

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
