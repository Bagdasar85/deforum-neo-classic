#!/usr/bin/env python3
"""Deforum Neo Classic generation benchmark runner.

Drives an ALREADY RUNNING Forge Neo (started with --api --deforum-api) through the Deforum REST API, one job at a
time, and reads the machine-readable ``<timestring>_report.json`` (Generation Report, schema 1) of every job.
It does not start or stop Forge. Standard library only (Pillow is used for PNG decoding when it is installed).

Example:
    python run.py --url http://127.0.0.1:7869 --settings baseline_3d.json --warmup 1 --runs 2 --output bench_out

Exit code: 0 = every run verified, 1 = any failure, 2 = bad arguments / API not ready.
"""
import argparse
import copy
import csv
import json
import os
import re
import statistics
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime

METRICS = ("total", "render_loop", "model_call", "render_minus_model")
ASYNC_OPTION = "deforum_async_png_writer_enabled"
COND_CACHE_OPTION = "deforum_conditioning_cache_enabled"


class BenchmarkError(Exception):
    pass


def http(method, base, path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return response.status, (json.loads(raw) if raw.strip() else None)


def check_api(base):
    for path in ("/deforum_api/jobs", "/sdapi/v1/sd-models"):
        try:
            code, _ = http("GET", base, path, timeout=15)
        except Exception as exc:
            raise BenchmarkError(f"API not ready: GET {path} failed: {exc}")
        if code != 200:
            raise BenchmarkError(f"API not ready: GET {path} returned HTTP {code}")


def model_info(base):
    """Active model/preset as reported by Forge (recorded in the results; never changes anything)."""
    keys = ("sd_model_checkpoint", "forge_preset", "forge_additional_modules", "forge_unet_storage_dtype")
    try:
        _, options = http("GET", base, "/sdapi/v1/options", timeout=15)
        return {k: options.get(k) for k in keys if isinstance(options, dict) and k in options}
    except Exception as exc:
        return {"error": f"could not read /sdapi/v1/options: {exc}"}


def png_decodes(path):
    """True when the whole PNG decodes. Pillow if available, otherwise signature + chunk CRC + IDAT inflate check."""
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.load()
        return True
    except ImportError:
        pass
    except Exception:
        return False
    try:
        with open(path, "rb") as stream:
            data = stream.read()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return False
        pos, idat, ended = 8, b"", False
        while pos + 8 <= len(data):
            length, kind = struct.unpack(">I4s", data[pos:pos + 8])
            body = data[pos + 8:pos + 8 + length]
            crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
            if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
                return False
            if kind == b"IDAT":
                idat += body
            if kind == b"IEND":
                ended = True
                break
            pos += 12 + length
        return ended and len(zlib.decompress(idat)) > 0
    except Exception:
        return False


def mp4_ok(path):
    try:
        with open(path, "rb") as stream:
            head = stream.read(12)
        return os.path.getsize(path) > 1024 and head[4:8] == b"ftyp"
    except OSError:
        return False


def wait_for_job(base, job_id, timeout, log):
    quoted = urllib.parse.quote(job_id, safe="")
    deadline = time.monotonic() + timeout
    last, status = None, {}
    while time.monotonic() < deadline:
        try:
            _, status = http("GET", base, f"/deforum_api/jobs/{quoted}", timeout=15)
        except Exception as exc:  # polling is idempotent: a transient error is simply retried
            log(f"    poll error (will retry): {exc}")
            time.sleep(2)
            continue
        state = (status.get("status"), status.get("phase"))
        if state != last:
            log(f"    {state[0]} / {state[1]}")
            last = state
        if status.get("status") in ("SUCCEEDED", "FAILED", "CANCELLED"):
            return status
        time.sleep(1)
    raise BenchmarkError(f"job {job_id} did not finish within {timeout} s (last status: {last})")


def read_report(outdir, timestring):
    path = os.path.join(outdir, f"{timestring}_report.json")
    for _ in range(20):  # the report is published before success is exposed; the retry only covers filesystem lag
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as stream:
                return json.load(stream)
        time.sleep(0.5)
    raise BenchmarkError(f"report not found: {path}")


def verify_outputs(outdir, timestring, report, expected_frames):
    pattern = re.compile(r"^" + re.escape(timestring) + r"_\d{9}\.png$")
    names = sorted(n for n in os.listdir(outdir) if pattern.match(n))
    problems = []
    if report.get("schema_version") != 1:
        problems.append(f"unexpected report schema_version {report.get('schema_version')!r}")
    if report.get("status") != "Completed":
        problems.append(f"report status is {report.get('status')!r}")
    if not names:
        problems.append("no frame PNGs")
    if expected_frames is not None:
        if len(names) != expected_frames:
            problems.append(f"{len(names)} PNG files, expected {expected_frames}")
        if report.get("frames") != expected_frames:
            problems.append(f"report frames={report.get('frames')!r}, expected {expected_frames}")
    bad = [n for n in names if not png_decodes(os.path.join(outdir, n))]
    if bad:
        problems.append(f"{len(bad)} undecodable PNG(s), first: {bad[0]}")
    parts = [n for n in os.listdir(outdir) if n.endswith(".part")]
    if parts:
        problems.append(f"leftover .part files: {len(parts)}")
    videos = [n for n in os.listdir(outdir) if n.lower().endswith(".mp4") and not n.endswith("_preview.mp4")]
    if not videos:
        problems.append("no MP4")
    elif not all(mp4_ok(os.path.join(outdir, v)) for v in videos):
        problems.append("MP4 unreadable (size/ftyp check)")
    for key in ("total", "render_loop", "model_call"):
        if not isinstance(report.get("timings", {}).get(key), (int, float)):
            problems.append(f"report has no timings.{key}")
    return len(names), len(bad), videos, problems


def one_run(base, settings, overrides, label, output_root, timeout, expected_frames, expect_async, log):
    batch_name = f"bench_{datetime.now():%Y%m%d_%H%M%S}_{label}"
    run_settings = copy.deepcopy(settings)
    run_settings["batch_name"] = batch_name
    run_settings["shifter_output_root"] = output_root  # isolated per-run directory: <output_root>/<batch_name>
    body = {"deforum_settings": run_settings, "options_overrides": overrides}
    outdir_expected = os.path.join(output_root, batch_name)
    if os.path.exists(outdir_expected):
        raise BenchmarkError(f"output directory already exists, refusing to reuse: {outdir_expected}")
    log(f"  submit {label} (batch_name={batch_name})")
    try:
        code, reply = http("POST", base, "/deforum_api/batches", body, timeout=60)
    except Exception as exc:
        # The request may have created a job already: never re-POST automatically.
        raise BenchmarkError(f"POST failed ({exc}); NOT retried because the job may already exist - check /deforum_api/jobs")
    if code != 202 or not reply or not reply.get("job_ids"):
        raise BenchmarkError(f"unexpected submit reply: HTTP {code} {reply}")
    job_id = reply["job_ids"][0]
    status = wait_for_job(base, job_id, timeout, log)
    if not (status.get("status") == "SUCCEEDED" and status.get("phase") == "DONE"):
        raise BenchmarkError(f"job ended as {status.get('status')}/{status.get('phase')}: {status.get('message')}")
    outdir, timestring = status.get("outdir"), status.get("timestring")
    if not outdir or not timestring:
        raise BenchmarkError("job status has no outdir/timestring")
    if os.path.normcase(os.path.realpath(outdir)) != os.path.normcase(os.path.realpath(outdir_expected)):
        raise BenchmarkError(f"job wrote to an unexpected directory: {outdir} (expected {outdir_expected})")
    report = read_report(outdir, timestring)
    pngs, bad, videos, problems = verify_outputs(outdir, timestring, report, expected_frames)
    if expect_async is not None and report.get("async_png_writer") is not expect_async:
        problems.append(f"async_png_writer={report.get('async_png_writer')!r}, expected {expect_async}")
    timings = report.get("timings", {})
    row = {"label": label, "batch_name": batch_name, "job_id": job_id, "timestring": timestring,
           "report_status": report.get("status"), "frames_reported": report.get("frames"), "png_files": pngs,
           "png_undecodable": bad, "mp4": bool(videos), "async_png_writer": report.get("async_png_writer"),
           "output_duration_seconds": report.get("output_duration_seconds"), "timings": timings,
           "render_minus_model": (timings["render_loop"] - timings["model_call"])
           if "render_loop" in timings and "model_call" in timings else None,
           "problems": problems}
    return row


def summarize(rows):
    summary = {}
    for metric in METRICS:
        values = [r["render_minus_model"] if metric == "render_minus_model" else r["timings"].get(metric) for r in rows]
        values = [v for v in values if isinstance(v, (int, float))]
        if values:
            summary[metric] = {"mean": statistics.fmean(values), "median": statistics.median(values),
                               "min": min(values), "max": max(values), "n": len(values)}
    return summary


def format_table(rows, summary):
    def cell(v):
        return "-" if v is None else f"{v:8.2f}"
    lines = [f"{'run':<10}{'total':>9}{'render':>9}{'model':>9}{'r-m':>9}{'frames':>8}{'png':>6}{'async':>7}  ok"]
    for r in rows:
        t = r["timings"]
        lines.append(f"{r['label']:<10}{cell(t.get('total')):>9}{cell(t.get('render_loop')):>9}{cell(t.get('model_call')):>9}"
                     f"{cell(r['render_minus_model']):>9}{str(r['frames_reported']):>8}{r['png_files']:>6}"
                     f"{str(r['async_png_writer']):>7}  {'OK' if not r['problems'] else 'FAIL'}")
    for stat in ("mean", "median", "min", "max"):
        if summary:
            vals = [summary.get(m, {}).get(stat) for m in ("total", "render_loop", "model_call", "render_minus_model")]
            lines.append(f"{stat:<10}" + "".join(f"{cell(v):>9}" for v in vals))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="base URL of the running Forge, e.g. http://127.0.0.1:7869")
    ap.add_argument("--settings", required=True, help="Deforum settings JSON (full settings object)")
    ap.add_argument("--warmup", type=int, default=1, help="warm-up runs, reported but excluded from statistics")
    ap.add_argument("--runs", type=int, default=2, help="measured runs")
    ap.add_argument("--output", required=True, help="results directory (frames, MP4s, results.json/csv)")
    ap.add_argument("--timeout", type=int, default=1800, help="per-job timeout, seconds")
    ap.add_argument("--expected-frames", type=int, help="expected PNG count (default: max_frames minus cadence when cadence > 1)")
    ap.add_argument("--cond-cache", choices=("on", "off", "keep"), default="keep",
                    help="set the Forge option deforum_conditioning_cache_enabled for the jobs (default keep)")
    ap.add_argument("--async-png", choices=("on", "off", "keep"), default="on",
                    help="set the Forge option deforum_async_png_writer_enabled for the jobs (default on); "
                         "the report must then confirm it. keep = leave the option alone and do not check")
    args = ap.parse_args(argv)

    base = args.url.rstrip("/")
    log = lambda m: print(m, flush=True)
    if args.warmup < 0 or args.runs < 1:
        log("--warmup must be >= 0 and --runs >= 1")
        return 2
    try:
        with open(args.settings, encoding="utf-8") as stream:
            settings = json.load(stream)
        output_root = os.path.abspath(args.output)
        os.makedirs(output_root, exist_ok=True)
        check_api(base)
    except (BenchmarkError, OSError, ValueError) as exc:
        log(f"ERROR: {exc}")
        return 2
    log(f"API ready at {base}")
    forge_options = model_info(base)
    log(f"Forge model options: {forge_options}")

    overrides, expect_async = {}, None
    if args.cond_cache != "keep":
        overrides[COND_CACHE_OPTION] = args.cond_cache == "on"
    if args.async_png != "keep":
        expect_async = args.async_png == "on"
        overrides[ASYNC_OPTION] = expect_async
    expected_frames = args.expected_frames
    if expected_frames is None:
        # Observed engine semantics (not changed here): with cadence N > 1 the last N frames of max_frames are not
        # written, so max_frames=100, cadence=4 yields 96 PNGs. Pass --expected-frames to override.
        cadence = int(settings.get("diffusion_cadence", 1) or 1)
        expected_frames = int(settings["max_frames"]) - (cadence if cadence > 1 else 0)

    labels = [f"warmup{i + 1}" for i in range(args.warmup)] + [f"run{i + 1}" for i in range(args.runs)]
    rows, failed = [], False
    for label in labels:
        try:
            row = one_run(base, settings, overrides, label, output_root, args.timeout, expected_frames, expect_async, log)
        except BenchmarkError as exc:
            log(f"  FAILED {label}: {exc}")
            rows.append({"label": label, "timings": {}, "render_minus_model": None, "frames_reported": None,
                         "png_files": 0, "async_png_writer": None, "problems": [str(exc)]})
            failed = True
            break  # one job at a time and never continue after an unclear state
        rows.append(row)
        for problem in row["problems"]:
            log(f"  PROBLEM {label}: {problem}")
        failed = failed or bool(row["problems"])

    measured = [r for r in rows if r["label"].startswith("run") and not r["problems"]]
    summary = summarize(measured)
    log("")
    log(format_table(rows, summary))
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    result = {"generated_at": stamp, "url": base, "settings_file": os.path.basename(args.settings),
              "options_overrides": overrides, "forge_options": forge_options, "warmup": args.warmup, "runs": args.runs,
              "expected_frames": expected_frames, "rows": rows, "summary_measured_runs": summary, "failed": failed}
    with open(os.path.join(output_root, f"results_{stamp}.json"), "w", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    with open(os.path.join(output_root, f"results_{stamp}.csv"), "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["label", "total", "render_loop", "model_call", "render_minus_model", "frames", "png_files",
                         "async_png_writer", "problems"])
        for r in rows:
            t = r["timings"]
            writer.writerow([r["label"], t.get("total"), t.get("render_loop"), t.get("model_call"),
                             r["render_minus_model"], r["frames_reported"], r["png_files"], r["async_png_writer"],
                             "; ".join(r["problems"])])
    log(f"\nresults saved to {output_root}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
