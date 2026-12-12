# Copyright (C) 2023 Deforum LLC
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

# Contact the authors: https://deforum.github.io/

import os
import shutil
from base64 import b64encode
import traceback
import gc
import torch
import modules.shared as shared
from modules.sd_models import forge_model_reload, FakeInitialModel
from modules.processing import Processed, StableDiffusionProcessingImg2Img
from .args import get_component_names, process_args
from .output_destination import OutputRootError, default_output_root
from .deforum_tqdm import DeforumTQDM
from .async_png_writer import AsyncPngWriter, should_use_async_png_writer
from .async_png_options import get_async_png_option, async_png_disabled_reasons, async_png_precondition, async_png_state
from .conditioning_cache import JobConditioningCache, get_conditioning_cache_option, job_precondition, cache_state
from .generation_report import conditioning_cache_snapshot, JobTiming, build_report, failure_report, count_produced_frames, save_report_json, api_failure_message, STATUS_COMPLETED, STATUS_INTERRUPTED
from .output_lifecycle import discard_failed_output
from .partial_output import count_frames_on_disk, discard_frames, find_frame_sequence, probe_video, publish_video, stitch_base_video
from .postprocess_results import PostResults, CREATED, FAILED, CANCELLED, SKIPPED
from .job_lifecycle import jobs as job_registry, InterpolationCancelled, GENERATING, SAVING, FINALIZING
from .wan_options import WAN_MODE, WanDisabledError
from .save_images import dump_frames_cache, reset_frames_cache
from .frame_interpolation import process_video_interpolation
from .general_utils import get_deforum_version, get_commit_date
from .upscaling import make_upscale_v2
from .video_audio_utilities import ffmpeg_stitch_video, make_gifski_gif, handle_imgs_deletion, handle_input_frames_deletion, handle_cn_frames_deletion, get_ffmpeg_params, get_ffmpeg_paths
from pathlib import Path
from .rendering.util.log_utils import UNDERLINE, YELLOW, ORANGE, RED, RESET_COLOR
from .settings import save_settings_from_animation_run
from .deforum_controlnet import num_of_models

from scripts.deforum_api import JobStatusTracker
from scripts.deforum_api_models import DeforumJobPhase


# this global param will contain the latest generated video HTML-data-URL info (for preview inside the UI when needed)
last_vid_data = None
NO_VIDEO_PREVIEW = "<p class='neo-video-empty'>No video was created for this generation.</p>"
PREVIEW_FAILED = "<p class='neo-video-empty'>The video was created, but its preview could not be loaded.</p>"

PNG_WRITER_DRAIN_TIMEOUT = 600  # seconds; a drain that times out fails the job instead of reporting success


def _publish_preview(path):
    """Make a video created by the current attempt the Show video content; the file itself is not affected."""
    global last_vid_data
    try:
        with open(path, 'rb') as stream:
            data_url = f"data:video/mp4;base64, {b64encode(stream.read()).decode()}"
        last_vid_data = f'<video controls loop><source src="{data_url}" type="video/mp4"></video>'
    except Exception as e:
        last_vid_data = PREVIEW_FAILED
        print(f"{ORANGE}WARNING:{RESET_COLOR} video preview could not be prepared: {e}")


def _discard_output(root, job_id, writer_confirmed):
    """Remove this job's brand-new, result-free output folder (see output_lifecycle.py); True only when it is gone.

    ``writer_confirmed`` must be True only when no background write can still touch the folder. Never raises.
    The API status then no longer advertises a folder that does not exist (job id and timestring are kept).
    """
    ownership = getattr(root, "output_ownership", None)
    if ownership is None:
        return False
    try:
        ram_frames = bool(getattr(root, "frames_cache", None))
        if not discard_failed_output(ownership, writer_confirmed, ram_frames_present=ram_frames):
            return False
        job_registry.forget_output_dir(ownership.path)
        if job_id is not None:
            JobStatusTracker().update_output_info(job_id, outdir=None, timestring=getattr(root, "timestring", None))
        print("Deforum: no results were produced, the empty output folder of this attempt was removed.")
        return True
    except Exception as exc:
        print(f"{ORANGE}WARNING:{RESET_COLOR} output folder cleanup failed: {exc}")
        return False


def _failed_report_html(timing, note, writer=None, frames=None, async_writer=None, args=None, root=None, conditioning_cache=None, error=None,
                        job_id=None, writer_confirmed=False, output_seconds=None, outputs=None, async_writer_state=None,
                        conditioning_state=None):
    """Report HTML for a failed job (shown in the same fixed report slot; the traceback stays in the console).

    Closes the still-open intervals at the failure point and includes whatever was measured so far.
    ``async_writer`` is the actual per-job writer state (True/False), or None when the job state is unknown.
    """
    # Required cleanup first: Total Job Time ends immediately before the report is built.
    discarded = _discard_output(root, job_id, writer_confirmed)
    timing.finish()
    writer_stats = None
    if writer is not None:
        try:
            writer_stats = writer.stats()
        except Exception:
            writer_stats = None
    if frames and outputs is not None and outputs.source_frames is None:
        outputs.source_frames = "preserved"  # a failed job never deletes them
    report = failure_report(note, timing, writer_stats, frames=frames, async_writer=async_writer, conditioning_cache=conditioning_cache, error=error,
                            output_seconds=output_seconds, outputs=outputs, async_writer_state=async_writer_state,
                            conditioning_state=conditioning_state)
    # The HTML / Copy Report never depends on the folder. The JSON is published only for a folder that is kept.
    if not discarded:
        save_report_json(report, getattr(args, "outdir", None), getattr(root, "timestring", None))
    return report.to_html()


def _count_frames(args, root):
    """Finished frame PNGs of this run, or None when the directory/timestring is unavailable (never raises)."""
    try:
        return count_produced_frames(args.outdir, root.timestring)
    except Exception:
        return None


def _close_pipeline(p):
    """Close the pipeline; returns the exception (traceback printed to the console) instead of raising, else None."""
    try:
        p.close()
    except Exception as close_error:
        print(f"{ORANGE}WARNING:{RESET_COLOR} pipeline close failed: {close_error}")
        traceback.print_exc()
        return close_error
    return None


def _stitch_kwargs(args, root, anim_args, video_args):
    """FFmpeg parameters shared by the normal and the partial base-video stitch (the frame range / output path are separate)."""
    f_location, f_crf, f_preset = get_ffmpeg_params()
    image_path, mp4_path, real_audio_track, srt_path = get_ffmpeg_paths(args.outdir, root.timestring, anim_args, video_args)
    kwargs = dict(ffmpeg_location=f_location, fps=video_args.fps, imgs_path=image_path, add_soundtrack=video_args.add_soundtrack,
                  audio_path=real_audio_track, crf=f_crf, preset=f_preset, srt_path=srt_path)
    return kwargs, mp4_path


def _salvage_failed_video(args, root, anim_args, video_args, writer_safe, timing):
    """Best-effort partial base MP4 after a genuine render failure; returns the StitchResult or None.

    Only when no background PNG write can still be pending or failed (``writer_safe``) and video creation is not skipped.
    Never raises: the original failure stays the job's diagnostic.
    """
    if video_args.skip_video_creation:
        return None
    if not writer_safe:
        print(f"{ORANGE}WARNING:{RESET_COLOR} partial video skipped: PNG writer shutdown is unconfirmed or reported errors; existing frames were left untouched.")
        return None
    try:
        if video_args.store_frames_in_ram:
            dump_frames_cache(root)
        kwargs, mp4_path = _stitch_kwargs(args, root, anim_args, video_args)
        with timing.measure('ffmpeg'):
            result = stitch_base_video(ffmpeg_stitch_video, args.outdir, root.timestring, mp4_path, **kwargs)
        if result.error is not None:
            print(f"{ORANGE}WARNING:{RESET_COLOR} partial video after the failure could not be created (PNG frames are preserved): {result.error}")
        elif result.created:
            print(f"Deforum: partial video of {result.frames} frame(s) saved after the failure: {mp4_path}")
        return result
    except Exception as salvage_error:
        print(f"{ORANGE}WARNING:{RESET_COLOR} partial video after the failure was not attempted: {salvage_error}")
        return None


def _salvage_results(salvage, video_args, writer_safe, frames):
    """Report entries of the partial video of a failed job. The generation error stays the primary diagnostic."""
    outputs = PostResults()
    if salvage is not None and salvage.created:
        outputs.add("partial_video", "Partial video", CREATED)
        outputs.add_mux(salvage.stitch, "partial video")
        gap = _coverage_warning(salvage.sequence, salvage.info, salvage.sequence.count)
        if gap:
            outputs.warn(gap)
    elif salvage is not None and salvage.error is not None:
        outputs.add("partial_video", "Partial video", FAILED, text="Not created",
                    warning="Partial video could not be created; see the console.")
    elif not writer_safe and frames and not video_args.skip_video_creation:
        outputs.add("partial_video", "Partial video", SKIPPED,
                    warning="Partial video was not attempted: PNG writer shutdown is unconfirmed or reported errors.")
    return outputs


def _gap_warning(sequence):
    return f"Frame files are not contiguous: the video covers frames {sequence.start}-{sequence.last} only."


def _coverage_warning(sequence, info, expected):
    """Why the video does not represent the whole frame sequence, or None."""
    if not sequence.contiguous:
        return _gap_warning(sequence)
    if info is not None and info.frames is not None and info.frames != expected:
        return f"The video contains {info.frames} of {expected} saved frames."
    return None


def _interpolation_failure(label, stage, error, interrupted):
    """User-facing reason of a failed interpolation, by the stage it failed in."""
    cause = error
    while cause is not None and type(cause).__name__ != "FrameIOError":
        cause = cause.__cause__
    if type(error).__name__ == "FrameCoverageError":
        text = f"{label}: {error} Interpolated frames were preserved."
    elif cause is not None:
        text = f"{label}: an interpolation frame could not be read or written."
    elif stage == "preparation":
        text = f"{label}: interpolation preparation (input frames / model loading) failed."
    elif stage == "computation":
        text = f"{label}: interpolation computation failed."
    else:
        text = f"Interpolated video could not be created ({label})."
    return ("Interpolation after the interrupt failed. " if interrupted else "") + text


def _interpolation_coverage(label, status):
    """Why the interpolated video is not known to contain every prepared frame, or None."""
    expected, frames = status.get("expected"), status.get("frames")
    if expected is None or frames is None:
        return f"{label}: the frame count of the interpolated video could not be verified."
    if frames == expected:
        return None
    stitch = status.get("stitch")
    if stitch is not None and stitch.audio_requested and stitch.encoded_frames == expected:
        cause = " because adding the audio ended it early (shortest stream)"
    else:
        cause = ""
    return f"{label}: the video contains {frames} of {expected} interpolated frames{cause}. Interpolated frames were preserved."


def _cleanup_sources(args, root, video_args, outputs, interrupted, base_info, mp4_path, sequence, produced_frames):
    """Requested deletion of recoverable source files. Only after complete success; anything unresolved keeps them."""
    if video_args.delete_imgs and not video_args.skip_video_creation and not interrupted and produced_frames and outputs.clean:
        if base_info is None:
            pass  # no verified base video (for example none was requested for this mode): keep the frames
        elif base_info.frames is None or base_info.frames != sequence.total or not sequence.contiguous:
            outputs.warn("Source PNG frames were not deleted: full frame coverage of the video could not be established.")
        else:
            handle_imgs_deletion(vid_path=mp4_path, imgs_folder_path=args.outdir, batch_id=root.timestring)
            remaining = count_frames_on_disk(args.outdir, root.timestring)
            if remaining == 0:
                outputs.source_frames = "deleted"
            else:
                outputs.warn("Delete images was requested but removal of the source frames could not be confirmed (see console).")
    if produced_frames and count_frames_on_disk(args.outdir, root.timestring):  # claimed only with evidence on disk
        outputs.source_frames = "preserved"

    if video_args.delete_input_frames and not interrupted:
        folders = [os.path.join(args.outdir, 'inputframes')]
        folders += [os.path.join(args.outdir, f'controlnet_{i}_inputframes') for i in range(1, num_of_models + 1)]
        if not outputs.clean:  # the inputs are needed to retry or resume
            if any(os.path.exists(folder) for folder in folders):
                print("Deforum: input frames were kept because postprocessing did not fully succeed.")
                outputs.input_frames = "preserved"
            return
        # Check if the path exists
        if os.path.exists(folders[0]):
            print(f"Deleting inputframes")
            handle_input_frames_deletion(imgs_folder_path=folders[0])
        # Now do CN input frame deletion
        handle_cn_frames_deletion(folders[1:])


def run_deforum(*args):
    # args[0] is the task id of the submitting browser (or the API batch id); the action button is bound to it.
    job = job_registry.start(f"{args[0]}")  # waits while another Deforum job is still running
    try:
        if job.stop_requested:  # Interrupt clicked while this job was still queued
            shared.state.interrupt()
        return _run_deforum(job, *args)
    finally:
        job_registry.finish(job)  # reached only after every owned step and worker has finished


def _run_deforum(job, *args):
    print("Starting Deforum...")

    component_names = get_component_names()
    args_dict = {component_names[i]: args[i+2] for i in range(0, len(component_names))}
    args_dict['outpath_samples'] = default_output_root(shared.opts)
    rejected_startup_settings = args[1] is True
    p = None

    times_to_run = 1
    # find how many times in total we need to run according to file count uploaded to Batch Mode upload box
    # but we need to respec the Enable batch mode checkbox. If it's false, then don't increment times_to_run (this check
    # is necessary because before we were holding onto the length of custom_settings_file even when enable batch mode was
    # set back to false
    if args_dict['custom_settings_file'] is not None and args_dict['override_settings_with_file'] and len(args_dict['custom_settings_file']) > 1:
        times_to_run = len(args_dict['custom_settings_file'])

    print(f"times_to_run: {times_to_run}")
    # extract the job_id_prefix before entering the loop. Why? Because once we're in the loop, args gets turned into a SimpleNamespace
    # so if we're in batch mode, the 2nd time we come into the loop, args[0] throws an exception
    job_id_prefix = f"{args[0]}"
    for i in range(times_to_run): # run for as many times as we need
        job_id = f"{job_id_prefix}-{i}"
        # Total Job Time starts here (job enters PREPARING, before argument processing); see generation_report.py.
        timing = JobTiming()
        paused_before = job_registry.paused_seconds(job)  # a batch item counts only its own pauses
        timing.pause_source = lambda before=paused_before: job_registry.paused_seconds(job) - before
        timing.start('total')
        job_registry.set_phase(job, GENERATING)
        JobStatusTracker().update_phase(job_id, DeforumJobPhase.PREPARING)

        print(f"{UNDERLINE}{YELLOW}Zirteqs Fluxabled Fork of the Deforum Extension for WebUI Forge{RESET_COLOR}")
        print(f"Version: {get_commit_date()} | Git commit: {get_deforum_version()}")
        print(f"Starting job {job_id}...")
        args_dict['self'] = None
        try:
            if rejected_startup_settings:
                raise WanDisabledError()
            args_loaded_ok, root, args, anim_args, video_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, wan_args = process_args(args_dict, i)
        except WanDisabledError as exc:
            message = str(exc)
            print(message)
            JobStatusTracker().fail_job(job_id, error_type="TERMINAL", message=message)
            failed_html = _failed_report_html(timing, message)
            if i + 1 < times_to_run:
                continue
            return None, None, None, failed_html
        except OutputRootError as e:  # an unusable custom root: say so, never redirect to the default folder
            print(f"Error: {e}")
            JobStatusTracker().fail_job(job_id, error_type="TERMINAL", message=api_failure_message(e))
            return None, None, None, _failed_report_html(timing, str(e))
        except Exception as e:
            JobStatusTracker().fail_job(job_id, error_type="TERMINAL", message="Invalid arguments.")
            print("\n*START OF TRACEBACK*")
            traceback.print_exc()
            print("*END OF TRACEBACK*\nUser friendly error message:")
            print(f"Error: {e}. Please, check your prompts with a JSON validator.")
            return None, None, None, _failed_report_html(timing, "Invalid arguments (check your prompts with a JSON validator); details in the console")
        if args_loaded_ok is not False:
            job_registry.set_output_dir(job, args.outdir)  # the folder "Open Generation Folder" opens for this job
        if args_loaded_ok is False:
            if times_to_run > 1:
                print(f"{ORANGE}WARNING:{RESET_COLOR} skipped running from the following setting file, as it contains an invalid JSON: {os.path.basename(args_dict['custom_settings_file'][i].name)}")
                _discard_output(root, None, True)  # the skipped file produced nothing: drop its fresh folder
                continue
            else:
                print(f"{RED}ERROR!{RESET_COLOR} Couldn't load data from '{os.path.basename(args_dict['custom_settings_file'][i].name)}'. Make sure it's a valid JSON using a JSON validator")
                failed_html = _failed_report_html(timing, "Invalid settings file (not valid JSON); details in the console",
                                                  args=args, root=root, job_id=job_id, writer_confirmed=True)
                JobStatusTracker().fail_job(job_id, error_type="TERMINAL", message="Invalid settings file.")
                return None, None, None, failed_html

        # The generation really starts and replaces the displayed result: an earlier video must not be shown as its own.
        # (A rejected submission returned above and leaves the previous preview alone.)
        global last_vid_data
        last_vid_data = NO_VIDEO_PREVIEW

        try:  # a failure before the render loop must not leave this job's empty folder behind
            if p is None:
                if isinstance(shared.sd_model, FakeInitialModel):
                    print("Loading Models...")
                    forge_model_reload()
                f_location, f_crf, f_preset = get_ffmpeg_params()
                p = StableDiffusionProcessingImg2Img(sd_model=shared.sd_model, outpath_samples=args_dict['outpath_samples'])
            root.initial_clipskip = shared.opts.data.get("CLIP_stop_at_last_layers", 1)
            root.initial_img2img_fix_steps = shared.opts.data.get("img2img_fix_steps", False)
            root.initial_noise_multiplier = shared.opts.data.get("initial_noise_multiplier", 1.0)
            root.initial_ddim_eta = shared.opts.data.get("eta_ddim", 0.0)
            root.initial_ancestral_eta = shared.opts.data.get("eta_ancestral", 1.0)
            root.job_id = job_id
            root.job_timing = timing  # read by generate.py to accumulate Diffusion / Model Call time

            # clean up unused memory
            reset_frames_cache(root)
            gc.collect()
            torch.cuda.empty_cache()
        
            # Import them *here* or we add 3 seconds to initial webui launch-time. user doesn't feel it when we import inside the func:
            from .render import render_animation, is_use_experimental_render_core
            from .render_modes import render_input_video, render_animation_with_video_mask, render_interpolation

            tqdm_backup = shared.total_tqdm

            if not is_use_experimental_render_core(anim_args):  # The experimental core provides its own tqdm directly.
                shared.total_tqdm = DeforumTQDM(args, anim_args, parseq_args, video_args)
        except BaseException:
            _discard_output(root, job_id, True)
            raise

        png_writer = None
        cond_cache = None
        cond_enabled = None
        png_enabled = None
        png_precondition = cond_precondition = None  # why an optimization is ruled out for this job
        eligibility_known = False
        writer_start_failed = False
        job_failure = None
        writer_problem = None  # shutdown unconfirmed / raised (actionable message)
        drain_failed = False  # accepted PNG writes could not be confirmed published (timeout / writer error)
        writer_confirmed = True  # no PNG writer -> no background writes; with a writer only a True shutdown() confirms it
        try:  # dispatch to appropriate renderer
            JobStatusTracker().update_phase(job_id, DeforumJobPhase.GENERATING)
            # These modes render through a loop with a pause checkpoint (job_lifecycle.pause_point); Wan has none.
            job_registry.allow_pause(job, anim_args.animation_mode in ('2D', '3D', 'Video Input', 'Interpolation'))
            JobStatusTracker().update_output_info(job_id, outdir=args.outdir, timestring=root.timestring)
            timing.start('render_loop')  # Render Loop: renderer dispatch (incl. PNG writer setup) until the renderer returns
            cond_enabled = get_conditioning_cache_option(shared.opts)
            png_enabled = get_async_png_option(shared.opts)
            experimental_core = is_use_experimental_render_core(anim_args)
            png_reasons = async_png_disabled_reasons(png_enabled, anim_args.animation_mode,
                                                     experimental_core, video_args.store_frames_in_ram)
            png_precondition = async_png_precondition(png_enabled, anim_args.animation_mode,
                                                      experimental_core, video_args.store_frames_in_ram)
            cond_precondition = job_precondition(
                cond_enabled, anim_args.animation_mode, experimental_core, getattr(anim_args, 'use_mask_video', False),
                getattr(loop_args, 'use_looper', False),
                any(getattr(controlnet_args, f'cn_{i}_enabled', False) for i in range(1, 6)))
            eligibility_known = True
            print("Deforum Async PNG Writer: " + ("OFF (" + "; ".join(png_reasons) + ")" if png_reasons else "ON"))
            if anim_args.animation_mode == '2D' or anim_args.animation_mode == '3D':
                if should_use_async_png_writer(png_enabled, anim_args.animation_mode, experimental_core,
                                               video_args.store_frames_in_ram):
                    writer_start_failed = True
                    png_writer = AsyncPngWriter()
                    writer_start_failed = False
                    root.async_png_writer = png_writer
                if cond_precondition is None:
                    cond_cache = JobConditioningCache()
                    root.conditioning_cache = cond_cache
                if anim_args.use_mask_video: 
                    render_animation_with_video_mask(args, anim_args, video_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, root)  # allow mask video without an input video
                else:    
                    render_animation(args, anim_args, video_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, root)
            elif anim_args.animation_mode == 'Video Input':
                render_input_video(args, anim_args, video_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, root)#TODO: prettify code
            elif anim_args.animation_mode == 'Interpolation':
                render_interpolation(args, anim_args, video_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, root)
            elif anim_args.animation_mode == WAN_MODE:
                # Use direct Wan integration
                try:
                    # Simple Wan validation (inline replacement)
                    def validate_wan_settings(wan_args):
                        """Simple Wan settings validation"""
                        if video_args.fps <= 0:
                            raise ValueError("FPS must be greater than 0 (set in Overview tab)")
                            
                        print("✅ Wan settings validated")
                    
                    # Import generation function from ui_elements
                    from .ui_elements import generate_wan_video
                    
                    # Validate Wan settings before proceeding
                    validate_wan_settings(wan_args)
                    
                    print(f"{YELLOW}Starting Wan Video Generation (AUTO-DISCOVERY)...{RESET_COLOR}")
                    print(f"Using smart model discovery and direct integration.")
                    
                    # Use the generate function that handles everything
                    output_dir = generate_wan_video(args, anim_args, video_args, 0, False, False, root, root.animation_prompts, loop_args, parseq_args, freeu_args, controlnet_args, None, None, None, wan_args, None)
                    
                    print(f"✅ Wan video generation completed successfully!")
                    print(f"📁 Output directory: {output_dir}")
                    
                except Exception as e:
                    print(f"{RED}Wan video generation failed: {e}{RESET_COLOR}")
                    raise
            else:
                print('Other modes are not available yet!')
            timing.stop('render_loop')
            job_registry.set_phase(job, SAVING)
            if png_writer is not None:
                # All accepted PNG writes must be published (and error free) before FFmpeg / POST_PROCESSING.
                with timing.measure('final_drain'):  # Final PNG Drain: the explicit drain() only
                    drained = png_writer.drain(PNG_WRITER_DRAIN_TIMEOUT)
                if not drained:
                    drain_failed = True
                    raise RuntimeError(f"Timed out after {PNG_WRITER_DRAIN_TIMEOUT}s waiting for background PNG writes to finish.")
                try:
                    png_writer.raise_if_failed()
                except Exception:
                    drain_failed = True
                    raise
        except Exception as e:
            job_failure = e
            print("\n*START OF TRACEBACK*")
            traceback.print_exc()
            print("*END OF TRACEBACK*\n")
            print("User friendly error message:")
            print(f"Error: {e}. Please, check your schedules/ init values.")
        finally:
            job_registry.set_phase(job, SAVING)  # also on a render failure; interrupt is closed from here
            if cond_cache is not None:
                root.conditioning_cache = None
                cond_cache.close()
                print("Deforum Conditioning Cache: " + cond_cache.summary())
            if png_writer is not None:
                root.async_png_writer = None
                writer_confirmed = False
                try:  # never mask the original exception; drains accepted writes and joins the workers
                    if png_writer.shutdown(PNG_WRITER_DRAIN_TIMEOUT):
                        writer_confirmed = True
                    else:
                        writer_problem = "PNG writer threads did not stop in time"
                        print(f"{ORANGE}WARNING:{RESET_COLOR} PNG writer threads did not stop in time.")
                except Exception as shutdown_error:
                    writer_problem = f"PNG writer shutdown failed: {shutdown_error}"
                    print(f"{ORANGE}WARNING:{RESET_COLOR} PNG writer shutdown failed: {shutdown_error}")
            shared.total_tqdm = tqdm_backup
            # reset shared.opts.data vals to what they were before we started the animation. Else they will stick to the last value - it actually updates webui settings (config.json)
            shared.opts.data["CLIP_stop_at_last_layers"] = root.initial_clipskip
            shared.opts.data["img2img_fix_steps"] = root.initial_img2img_fix_steps
            shared.opts.data["initial_noise_multiplier"] = root.initial_noise_multiplier
            shared.opts.data["eta_ddim"] = root.initial_ddim_eta
            shared.opts.data["eta_ancestral"] = root.initial_ancestral_eta

        # One writer-safety condition for every finalization path (normal, interrupted, failed).
        writer_safe = writer_confirmed and not drain_failed and (png_writer is None or not png_writer.has_errors())
        if not writer_safe and job_failure is None:
            # Never report Completed / Interrupted when no background write can be proven finished: Failed, artifacts untouched.
            detail = writer_problem or "PNG writer reported write errors"
            job_failure = RuntimeError(f"{detail}; existing frames were left untouched and no video was created. Check disk space and permissions, then rerun with Resume.")
            print(f"{ORANGE}WARNING:{RESET_COLOR} {job_failure}")
        cond_report = conditioning_cache_snapshot(cond_enabled, cond_cache)
        # Displayed outcomes. Without established eligibility only an explicit OFF is certain.
        writer_state = conditioning_state = None
        if eligibility_known or png_enabled is False:
            writer_state = async_png_state(png_precondition if eligibility_known else ("OFF", None), png_writer,
                                           failed=writer_start_failed or not writer_safe)
        if eligibility_known or cond_enabled is False:
            conditioning_state = cache_state(cond_precondition if eligibility_known else ("OFF", None), cond_cache)
        states = dict(async_writer_state=writer_state, conditioning_state=conditioning_state)
        async_writer_used = png_writer is not None  # actual per-job state: an AsyncPngWriter instance was created
        # Captured right after the renderer returned: an orderly user stop (a genuine failure never counts as one).
        interrupted = job_failure is None and bool(shared.state.interrupted)
        if job_failure is not None:
            # Returned after the finally block so the PNG writer has been drained/shut down and its stats are complete.
            # A usable partial result is preserved first: only when the writer is provably down and error free.
            timing.stop('render_loop')
            job_registry.set_phase(job, FINALIZING)
            salvage = _salvage_failed_video(args, root, anim_args, video_args, writer_safe, timing)
            _close_pipeline(p)  # attempted on failure too; never masks job_failure
            salvaged = salvage is not None and salvage.created
            if salvaged:
                _publish_preview(salvage.path)
            frames = _count_frames(args, root)
            failed_html = _failed_report_html(timing, f"{type(job_failure).__name__}: {job_failure}", png_writer,
                                              frames=frames, async_writer=async_writer_used, args=args, root=root,
                                              conditioning_cache=cond_report, error=job_failure, job_id=job_id, writer_confirmed=writer_confirmed,
                                              output_seconds=salvage.info.duration if salvaged else None,
                                              outputs=_salvage_results(salvage, video_args, writer_safe, frames), **states)
            # Final status after the writer is down and the folder decision is made (outdir reflects the file system).
            JobStatusTracker().fail_job(job_id, error_type="RETRYABLE", message=api_failure_message(job_failure))
            return None, None, None, failed_html

        produced_frames = None
        post_failure = None
        close_error = None
        outputs = PostResults()  # optional postprocessing; never changes the generation status
        base_info = None         # verified metadata of this attempt's base video
        mp4_path = None
        sequence = None
        try:
            JobStatusTracker().update_phase(job_id, DeforumJobPhase.POST_PROCESSING)

            if video_args.store_frames_in_ram:
                dump_frames_cache(root)

            # Produced frames = finished frame PNGs of this run on disk (async writes are drained, RAM-cached frames dumped).
            produced_frames = count_produced_frames(args.outdir, root.timestring)  # captured once; kept if a later step fails
            sequence = find_frame_sequence(args.outdir, root.timestring)
            video_created = False
            partial_sequence = None
            report_note = None
            f_location = f_crf = f_preset = real_audio_track = srt_path = None

            # Delete folder with duplicated imgs from OS temp folder
            shutil.rmtree(root.tmp_deforum_run_duplicated_folder, ignore_errors=True)

            engine = video_args.frame_interpolation_engine
            interpolation_requested = engine != "None" and not video_args.skip_video_creation
            interp_label = f"{engine.split()[0]} x{video_args.frame_interpolation_x_amount}" if interpolation_requested else None
            # Decide whether we need to try and frame interpolate later
            need_to_frame_interpolate = interpolation_requested and not video_args.store_frames_in_ram
            ram_skip = "Skipped (Store frames in RAM)"

            if video_args.skip_video_creation:
                print("\nSkipping video creation, uncheck 'Skip video creation' in 'Output' tab if you want to get a video too :)")
            elif anim_args.animation_mode == WAN_MODE and not sequence.total:
                print("Deforum: no PNG frame sequence to stitch for this mode.")
            else:
                job_registry.set_phase(job, FINALIZING)
                video_name = "partial video" if interrupted else "base video"
                video_id, video_label = ("partial_video", "Partial video") if interrupted else ("base_video", "Base video")
                # Stitch video using ffmpeg!
                try:
                    f_location, f_crf, f_preset = get_ffmpeg_params() # get params for ffmpeg exec
                    image_path, mp4_path, real_audio_track, srt_path = get_ffmpeg_paths(args.outdir, root.timestring, anim_args, video_args)
                    stitch_kwargs = dict(ffmpeg_location=f_location, fps=video_args.fps, imgs_path=image_path, add_soundtrack=video_args.add_soundtrack, audio_path=real_audio_track, crf=f_crf, preset=f_preset, srt_path=srt_path)
                    stitch_status = None
                    if interrupted:
                        # Partial result: stitch the actual contiguous PNG sequence (start index and count), never max_frames.
                        with timing.measure('ffmpeg'):
                            partial = stitch_base_video(ffmpeg_stitch_video, args.outdir, root.timestring, mp4_path, **stitch_kwargs)
                        partial_sequence = partial.sequence
                        if partial.error is not None:
                            raise partial.error
                        if not partial.created:
                            print("Deforum: interrupted before the first frame was saved, no video was created.")
                        else:
                            base_info, stitch_status, video_created = partial.info, partial.stitch, True
                    else:
                        with timing.measure('ffmpeg'):  # FFmpeg / Video Stitching (also when it raises)
                            published = publish_video(ffmpeg_stitch_video, mp4_path, stitch_from_frame=0, stitch_to_frame=anim_args.max_frames, **stitch_kwargs)
                        base_info, stitch_status, video_created = published.info, published.stitch, True
                    if video_created:
                        outputs.add(video_id, video_label, CREATED)
                        outputs.add_mux(stitch_status, video_name)
                        gap = _coverage_warning(sequence, base_info, sequence.count if interrupted else sequence.total)
                        if gap:
                            print(f"{ORANGE}WARNING:{RESET_COLOR} {gap}")
                            outputs.warn(gap)
                except Exception as e:
                    print(f"** FFMPEG DID NOT STITCH ANY VIDEO ** Error: {e}")
                    traceback.print_exc()
                    outputs.add(video_id, video_label, FAILED, text="Not created", detail=e,
                                warning="Partial video could not be created (FFmpeg error, see console); PNG frames are preserved." if interrupted
                                else "Video stitching failed. Check FFmpeg and the output directory.")
                if video_created:
                    _publish_preview(mp4_path)

            if video_args.make_gif and not video_args.skip_video_creation and not interrupted:
                if video_args.store_frames_in_ram:
                    outputs.add("gif", "GIF", SKIPPED, text=ram_skip)
                else:
                    try:
                        with timing.measure('gif'):
                            gif_path = make_gifski_gif(imgs_raw_path = args.outdir, imgs_batch_id = root.timestring, fps = video_args.fps, models_folder = root.models_path, current_user_os = root.current_user_os)
                        if not gif_path or not os.path.isfile(gif_path):
                            raise RuntimeError("No GIF file was produced.")
                        outputs.add("gif", "GIF", CREATED)
                    except Exception as e:
                        traceback.print_exc()
                        outputs.add("gif", "GIF", FAILED, warning="GIF could not be created.", detail=e)

            # Upscale video once generation is done:
            upscaled, upscale_complete = None, False
            if video_args.r_upscale_video and not video_args.skip_video_creation and not interrupted:
                upscale_label = f"Upscale {video_args.r_upscale_factor}" if getattr(video_args, "r_upscale_factor", None) else "Upscale"
                if video_args.store_frames_in_ram:
                    outputs.add("upscale", upscale_label, SKIPPED, text=ram_skip)
                else:
                    try:
                        # out mp4 path is defined in make_upscale func
                        with timing.measure('upscale'):
                            upscaled = make_upscale_v2(upscale_factor = video_args.r_upscale_factor, upscale_model = video_args.r_upscale_model, keep_imgs = True, imgs_raw_path = args.outdir, imgs_batch_id = root.timestring, fps = video_args.fps, deforum_models_path = root.models_path, current_user_os = root.current_user_os, ffmpeg_location=f_location, stitch_from_frame=0, stitch_to_frame=anim_args.max_frames, ffmpeg_crf=f_crf, ffmpeg_preset=f_preset, add_soundtrack = video_args.add_soundtrack ,audio_path=real_audio_track, srt_path=srt_path)
                        if upscaled is None:
                            raise RuntimeError("No upscaled video was produced.")
                        outputs.add("upscale", upscale_label, CREATED)
                        outputs.add_mux(upscaled.stitch, "upscaled video", id_prefix="upscale_")
                        gap = _coverage_warning(sequence, upscaled.info, sequence.total)
                        if gap and sequence.contiguous:  # gaps were already reported for the base video
                            outputs.warn(f"Upscaled video: {gap}")
                        elif upscaled.info is None or upscaled.info.frames is None:
                            outputs.warn("Upscaled video: its frame count could not be verified.")
                        else:
                            upscale_complete = not gap
                    except Exception as e:
                        upscaled = None
                        traceback.print_exc()
                        outputs.add("upscale", upscale_label, FAILED, warning="Upscaled video could not be created.", detail=e)

            if interrupted and need_to_frame_interpolate:
                # Interpolate on interrupt: only after a safe partial base video and with a usable, gap-free sequence of >= 2 frames.
                wanted = getattr(video_args, "frame_interpolation_on_interrupt", True)
                need_to_frame_interpolate = bool(wanted and video_created and partial_sequence is not None
                                                 and partial_sequence.contiguous and partial_sequence.count >= 2)
                if wanted and not need_to_frame_interpolate and produced_frames:
                    outputs.add("interpolation", interp_label, SKIPPED, text="Skipped (needs a partial video of 2+ contiguous frames)")
            elif interpolation_requested and video_args.store_frames_in_ram and not interrupted:
                outputs.add("interpolation", interp_label, SKIPPED, text=ram_skip)

            # FRAME INTERPOLATION TIME
            path_to_interpolate = args.outdir
            use_upscaled_images = False
            # "Use Upscaled" is a dependency only when this run upscales: a stale checkbox must not reach for old frames.
            needs_upscaled = bool(need_to_frame_interpolate and not interrupted and video_args.r_upscale_video
                                  and video_args.frame_interpolation_use_upscaled)
            interpolation_complete = False
            if needs_upscaled:
                frames_dir = upscaled.frames_dir if upscaled is not None else None
                if frames_dir and sequence.total and find_frame_sequence(frames_dir, root.timestring) == sequence:
                    print(f"Using upscaled images for frame interpolation.")
                    path_to_interpolate, use_upscaled_images = frames_dir, True
                else:  # never substitute the original frames for a requested upscaled result
                    need_to_frame_interpolate = False
                    reason = "upscaling failed" if upscaled is None else "not every frame was upscaled"
                    outputs.add("interpolation", interp_label, SKIPPED,
                                warning=f"Interpolation was skipped: upscaled frames are unavailable because {reason}.")

            if need_to_frame_interpolate:
                with timing.measure('interpolation'):
                    print(f"Got a request to *frame interpolate* using {engine}")
                    cancel = job_registry.begin_interpolation(job)  # separate from state.interrupted
                    interp_status, interp_error, ouput_vid_path = {}, None, None
                    try:
                        ouput_vid_path = process_video_interpolation(frame_interpolation_engine=engine, frame_interpolation_x_amount=video_args.frame_interpolation_x_amount,frame_interpolation_slow_mo_enabled=video_args.frame_interpolation_slow_mo_enabled, frame_interpolation_slow_mo_amount=video_args.frame_interpolation_slow_mo_amount, orig_vid_fps=video_args.fps, deforum_models_path=root.models_path, real_audio_track=real_audio_track, raw_output_imgs_path=path_to_interpolate, img_batch_id=root.timestring, ffmpeg_location=f_location, ffmpeg_crf=f_crf, ffmpeg_preset=f_preset, keep_interp_imgs=video_args.frame_interpolation_keep_imgs, orig_vid_name=None, resolution=None, srt_path=srt_path, cancel=cancel, status=interp_status)
                    except InterpolationCancelled:
                        pass
                    except Exception as e:  # optional: the generated frames and the base video already exist
                        interp_error = e
                        traceback.print_exc()

                    cancelled = cancel.cancelled()
                    job_registry.set_phase(job, FINALIZING)
                    if cancelled:  # intentional: the generation result stays Completed / Interrupted
                        kept = "PNG frames and the base video are preserved." if video_created else "PNG frames are preserved."
                        report_note = f"Interpolation cancelled; {kept}"
                        outputs.add("interpolation", interp_label, CANCELLED)
                        print(f"Deforum: {report_note}")
                    else:
                        try:
                            # If the interpolated video was stitched from the upscaled frames, the video needs to be moved
                            # out of the upscale directory.
                            if use_upscaled_images and ouput_vid_path and os.path.exists(ouput_vid_path):
                                ouput_vid_path_final = os.path.join(args.outdir, Path(ouput_vid_path).stem + "_upscaled.mp4")
                                print(f"Moving upscaled, interpolated vid from {ouput_vid_path} to {ouput_vid_path_final}")
                                os.replace(ouput_vid_path, ouput_vid_path_final)
                                ouput_vid_path = ouput_vid_path_final
                            if ouput_vid_path is None or probe_video(ouput_vid_path) is None:
                                raise interp_error or interp_status.get("error") or RuntimeError("No interpolated video was produced.")
                            outputs.add("interpolation", interp_label, CREATED)
                            outputs.add_mux(interp_status.get("stitch"), "interpolated video", id_prefix="interpolation_")
                            coverage = _interpolation_coverage(interp_label, interp_status)
                            interpolation_complete = coverage is None
                            if coverage:
                                print(f"{ORANGE}WARNING:{RESET_COLOR} {coverage}")
                                outputs.warn(coverage)
                        except Exception as e:
                            warning = _interpolation_failure(interp_label, interp_status.get("stage"), e, interrupted)
                            print(f"{ORANGE}WARNING:{RESET_COLOR} {warning} Source frames are preserved. Actual error: {e}")
                            outputs.add("interpolation", interp_label, FAILED, warning=warning, detail=e)

            # "Keep upscaled images" OFF is applied last, and only when nothing still needs or may need the frames.
            if upscaled is not None and upscaled.frames_dir and not video_args.r_upscale_keep_imgs:
                if upscale_complete and (not needs_upscaled or interpolation_complete):
                    try:
                        with timing.measure('upscale'):  # the upscale's own cleanup
                            discard_frames(upscaled.frames_dir, root.timestring)
                    except OSError as e:
                        print(f"{ORANGE}WARNING:{RESET_COLOR} upscaled frames could not be removed: {e}")
                else:
                    print(f"Deforum: upscaled frames were kept for recovery in {upscaled.frames_dir}")

            root.initial_info = (root.initial_info or " ") + f"\n The animation is stored in {args.outdir}"
            reset_frames_cache(root)  # cleanup the RAM in any case
            processed = Processed(p, [root.first_frame], 0, root.initial_info)

            shared.total_tqdm.clear()

            generation_info_js = processed.js()

            if shared.opts.data.get("deforum_enable_persistent_settings", False):
                persistent_sett_path = shared.opts.data.get("deforum_persistent_settings_path")
                save_settings_from_animation_run(args, anim_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, video_args, root, persistent_sett_path, wan_args)

        except Exception as e:
            post_failure = e
            print("\n*START OF TRACEBACK*")
            traceback.print_exc()
            print("*END OF TRACEBACK*\n")
        finally:
            close_error = _close_pipeline(p)  # Close the pipeline, not to interfere with ControlNet (success and failure)

        if post_failure is None and close_error is not None:
            post_failure = close_error  # a close failure on its own is a job failure; it never masks an earlier one
        if post_failure is None:
            # Last step: source files are deleted only once nothing else can fail.
            _cleanup_sources(args, root, video_args, outputs, interrupted, base_info, mp4_path, sequence, produced_frames)
        output_seconds = base_info.duration if base_info is not None else None
        if post_failure is not None:
            if produced_frames is None:
                produced_frames = _count_frames(args, root)
            failed_html = _failed_report_html(timing, f"{type(post_failure).__name__}: {post_failure}", png_writer,
                                              frames=produced_frames, async_writer=async_writer_used, args=args, root=root,
                                              conditioning_cache=cond_report, error=post_failure, job_id=job_id, writer_confirmed=writer_confirmed,
                                              output_seconds=output_seconds, outputs=outputs, **states)
            JobStatusTracker().fail_job(job_id, error_type="RETRYABLE", message="Post-processing error.")
            return None, None, None, failed_html

        status = STATUS_INTERRUPTED if interrupted else STATUS_COMPLETED
        # Interrupted before any result: same conservative policy as a failure (only a proven-empty new folder goes).
        interrupted_empty = (status == STATUS_INTERRUPTED and not produced_frames
                             and _discard_output(root, job_id, writer_confirmed))
        timing.finish()  # Total Job Time ends here: all job work and cleanup are done, only the report remains
        writer_stats = png_writer.stats() if png_writer is not None else None
        report = build_report(status, timing, writer_stats, frames=produced_frames, output_seconds=output_seconds, note=report_note,
                              async_writer=async_writer_used, conditioning_cache=cond_report, outputs=outputs, **states)
        if not interrupted_empty:
            save_report_json(report, args.outdir, root.timestring)
        report_html = report.to_html()
        # Publish the report before exposing successful API completion.
        if status == STATUS_COMPLETED:
            JobStatusTracker().complete_job(root.job_id)

    # The 4th output (html_info) is the compact Generation Report; generation_info_js keeps the generation metadata.
    return processed.images, root.timestring, generation_info_js, report_html
