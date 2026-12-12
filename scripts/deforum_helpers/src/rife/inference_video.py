# thanks to https://github.com/n00mkrad for the inspiration and a bit of code. Also thanks for https://github.com/XmYx for the initial reorganization of this script
import os
from types import SimpleNamespace
import cv2
import torch
import shutil
import numpy as np
from tqdm import tqdm
from torch.nn import functional as F
import warnings
import time
from .model.pytorch_msssim import ssim_matlab

from deforum_helpers.video_audio_utilities import ffmpeg_stitch_video
from deforum_helpers.general_utils import duplicate_pngs_from_folder
from deforum_helpers.interpolation_io import FrameIOError, FrameWorkers
from deforum_helpers.partial_output import claim_dir, discard_cancelled_frames, publish_video, require_frame_sequence

warnings.filterwarnings("ignore")

def run_rife_new_video_infer(
        output=None,
        model=None,
        fp16=False,
        UHD=False, # *Will be received as *True* if imgs/vid resolution is 2K or higher*
        scale=1.0,
        fps=None,
        deforum_models_path=None,
        raw_output_imgs_path=None,
        img_batch_id=None,
        ffmpeg_location=None,
        audio_track=None,
        interp_x_amount=2,
        slow_mo_enabled=False,
        slow_mo_x_amount=2,
        ffmpeg_crf=17,
        ffmpeg_preset='veryslow',
        keep_imgs=False,
        orig_vid_name = None,
        srt_path = None,
        cancel = None,
        status = None): # optional dict receiving the failed stage / error / audio results; the return value is unchanged

    status = {} if status is None else status
    status["stage"] = "preparation"
    args = SimpleNamespace()
    args.output = output
    args.modelDir = model
    args.fp16 = fp16
    args.UHD = UHD
    args.scale = scale
    args.fps = fps
    args.deforum_models_path = deforum_models_path
    args.raw_output_imgs_path = raw_output_imgs_path
    args.img_batch_id = img_batch_id
    args.ffmpeg_location = ffmpeg_location
    args.audio_track = audio_track
    args.interp_x_amount = interp_x_amount
    args.slow_mo_enabled = slow_mo_enabled
    args.slow_mo_x_amount = slow_mo_x_amount
    args.ffmpeg_crf = ffmpeg_crf
    args.ffmpeg_preset = ffmpeg_preset
    args.keep_imgs = keep_imgs
    args.orig_vid_name = orig_vid_name

    if args.UHD and args.scale == 1.0:
        args.scale = 0.5
        
    start_time = time.time()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.set_grad_enabled(False)
    if torch.cuda.is_available():
        torch.backends.cudnn.enabled = True
        torch.backends.cudnn.benchmark = True
        # TODO: Can/ need to handle this? currently it's always False and give errors if True but faster speeds on tensortcore equipped gpus?
        if (args.fp16):
            torch.set_default_tensor_type(torch.cuda.HalfTensor)
    if args.modelDir is not None:
        try:
            from .rife_new_gen.RIFE_HDv3 import Model
        except ImportError as e:
            raise ValueError(f"{args.modelDir} could not be found. Please contact deforum support {e}")
        except Exception as e:
            raise ValueError(f"An error occured while trying to import {args.modelDir}: {e}")
    else:
        print("Got a request to frame-interpolate but no valid frame interpolation engine value provided. Doing... nothing")
        return
   
    if cancel is not None:
        cancel.raise_if_cancelled()

    model = Model()
    if not hasattr(model, 'version'):
        model.version = 0
    model.load_model(args.modelDir, -1, deforum_models_path)
    model.eval()
    model.device()
    
    print(f"{args.modelDir}.pkl model successfully loaded into memory")
    print("Interpolation progress (it's OK if it finishes before 100%):")
   
    interpolated_path = os.path.join(args.raw_output_imgs_path, 'interpolated_frames_rife')
    # set custom name depending on if we interpolate after a run, or interpolate a video (related/unrelated to deforum, we don't know) directly from within the RIFE tab
    if args.orig_vid_name is not None: # interpolating a video (deforum or unrelated)
        custom_interp_path = "{}_{}".format(interpolated_path, args.orig_vid_name)
    else: # interpolating after a deforum run:
        custom_interp_path = "{}_{}".format(interpolated_path, args.img_batch_id)

    # In this folder we temporarily keep the original frames (converted/ copy-pasted and img format depends on scenario)
    # the convertion case is done to avert a problem with 24 and 32 mixed outputs from the same animation run
    # Both working folders are created new by this attempt, so everything in them is ours to delete.
    temp_convert_raw_png_path = claim_dir(os.path.join(args.raw_output_imgs_path, "tmp_rife_folder"))
    frames_folder = None
    workers = None
    try:
        duplicate_pngs_from_folder(args.raw_output_imgs_path, os.path.basename(temp_convert_raw_png_path), args.img_batch_id, args.orig_vid_name, cancel=cancel)

        videogen = []
        for f in os.listdir(temp_convert_raw_png_path):
            # double check for old _depth_ files, not really needed probably but keeping it for now
            if '_depth_' not in f:
                videogen.append(f)
        tot_frame = len(videogen)
        videogen.sort(key= lambda x:int(x.split('.')[0]))
        img_path = os.path.join(temp_convert_raw_png_path, videogen[0])
        lastframe = read_frame(img_path)
        videogen = videogen[1:]
        h, w, _ = lastframe.shape

        frames_folder = claim_dir(custom_interp_path)

        tmp = max(128, int(128 / args.scale))
        ph = ((h - 1) // tmp + 1) * tmp
        pw = ((w - 1) // tmp + 1) * tmp
        padding = (0, pw - w, 0, ph - h)
        pbar = tqdm(total=tot_frame)

        workers = FrameWorkers(videogen,
                               load=lambda name: read_frame(os.path.join(temp_convert_raw_png_path, name)),
                               write=lambda index, item: write_frame(frames_folder, index, item),
                               cancel=cancel, maxsize=500)

        I1 = torch.from_numpy(np.transpose(lastframe, (2, 0, 1))).to(device, non_blocking=True).unsqueeze(0).float() / 255.
        I1 = pad_image(I1, args.fp16, padding)
        temp = None  # save lastframe when processing static frame
        status["stage"] = "computation"

        while True:
            if cancel is not None:
                cancel.raise_if_cancelled()
            if temp is not None:
                frame = temp
                temp = None
            else:
                frame = workers.read()
            if frame is None:
                break
            I0 = I1
            I1 = torch.from_numpy(np.transpose(frame, (2, 0, 1))).to(device, non_blocking=True).unsqueeze(0).float() / 255.
            I1 = pad_image(I1, args.fp16, padding)
            I0_small = F.interpolate(I0, (32, 32), mode='bilinear', align_corners=False)
            I1_small = F.interpolate(I1, (32, 32), mode='bilinear', align_corners=False)
            ssim = ssim_matlab(I0_small[:, :3], I1_small[:, :3])

            break_flag = False
            if ssim > 0.996:
                frame = workers.read()  # read a new frame
                if frame is None:
                    break_flag = True
                    frame = lastframe
                else:
                    temp = frame
                I1 = torch.from_numpy(np.transpose(frame, (2, 0, 1))).to(device, non_blocking=True).unsqueeze(0).float() / 255.
                I1 = pad_image(I1, args.fp16, padding)
                I1 = model.inference(I0, I1, args.scale)
                I1_small = F.interpolate(I1, (32, 32), mode='bilinear', align_corners=False)
                ssim = ssim_matlab(I0_small[:, :3], I1_small[:, :3])
                frame = (I1[0] * 255).byte().cpu().numpy().transpose(1, 2, 0)[:h, :w]

            if ssim < 0.2:
                output = []
                for i in range(args.interp_x_amount - 1):
                    output.append(I0)
            else:
                output = make_inference(model, I0, I1, args.interp_x_amount - 1, scale)

            workers.write(lastframe)
            for mid in output:
                mid = (((mid[0] * 255.).byte().cpu().numpy().transpose(1, 2, 0)))
                workers.write(mid[:h, :w])
            pbar.update(1)
            lastframe = frame
            if break_flag:
                break

        workers.write(lastframe)
        workers.finish()  # every frame is on disk and the writer has stopped
        pbar.close()
        if cancel is not None:
            cancel.commit()  # from here on the video is stitched; a later cancel request is rejected
    except BaseException:
        if workers is not None:
            workers.close()  # no thread may still write while the frames are discarded
        if cancel is not None and cancel.cancelled():
            discard_cancelled_frames(frames_folder, args.keep_imgs)
        raise
    finally:
        if workers is not None:
            workers.close()  # returns only after both threads have terminated
        shutil.rmtree(temp_convert_raw_png_path, ignore_errors=True)

    print(f"Interpolation \033[0;32mdone\033[0m in {time.time()-start_time:.2f} seconds!")
    # stitch video from interpolated frames, and add audio if needed
    status["stage"] = "stitching"
    try:
        print (f"*Passing interpolated frames to ffmpeg...*")
        vid_out_path = stitch_video(args.img_batch_id, args.fps, frames_folder, args.audio_track, args.ffmpeg_location, args.interp_x_amount, args.slow_mo_enabled, args.slow_mo_x_amount, args.ffmpeg_crf, args.ffmpeg_preset, args.keep_imgs, args.orig_vid_name, srt_path=srt_path, status=status)
        # remove folder with raw (non-interpolated) vid input frames in case of input VID and not PNGs
        if orig_vid_name is not None:
            shutil.rmtree(raw_output_imgs_path, ignore_errors=True)
        return vid_out_path
    except Exception as e:
        status["error"] = e
        print(f'Video stitching gone wrong. *Interpolated frames were saved to HD as backup!*. Actual error: {e}')
    
def read_frame(img_path):
    image = cv2.imdecode(np.fromfile(img_path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise FrameIOError(f"Could not read interpolation frame {img_path}")
    return image[:, :, ::-1].copy()

def write_frame(folder, index, item):
    filename = '{}/{:0>9d}.png'.format(folder, index)
    if not cv2.imwrite(filename, item[:, :, ::-1]):
        raise FrameIOError(f"Could not write interpolated frame {filename}")

def make_inference(model, I0, I1, n, scale):
    if model.version >= 3.9:
        res = []
        for i in range(n):
            res.append(model.inference(I0, I1, (i + 1) * 1. / (n + 1), scale))
        return res
    else:
        middle = model.inference(I0, I1, scale)
        if n == 1:
            return [middle]
        first_half = make_inference(model, I0, middle, n=n // 2, scale=scale)
        second_half = make_inference(model, middle, I1, n=n // 2, scale=scale)
        if n % 2:
            return [*first_half, middle, *second_half]
        else:
            return [*first_half, *second_half]

def pad_image(img, fp16, padding):
    if (fp16):
        return F.pad(img, padding).half()
    else:
        return F.pad(img, padding)

# TODO: move to fream_interpolation and add FILM to it!
def stitch_video(img_batch_id, fps, img_folder_path, audio_path, ffmpeg_location, interp_x_amount, slow_mo_enabled, slow_mo_x_amount, f_crf, f_preset, keep_imgs, orig_vid_name, srt_path=None, status=None):
    parent_folder = os.path.dirname(img_folder_path)
    grandparent_folder = os.path.dirname(parent_folder)
    if orig_vid_name is not None:
        mp4_path = os.path.join(grandparent_folder, str(orig_vid_name) +'_RIFE_' + 'x' + str(interp_x_amount))
    else:
        mp4_path = os.path.join(parent_folder, str(img_batch_id) +'_RIFE_' + 'x' + str(interp_x_amount))

    if slow_mo_enabled:
        mp4_path = mp4_path + '_slomo_x' + str(slow_mo_x_amount)
    mp4_path = mp4_path + '.mp4'

    t = os.path.join(img_folder_path, "%09d.png")
    add_soundtrack = 'None'
    if not audio_path is None:
        add_soundtrack = 'File'
        
    exception_raised = False
    complete = False  # frames are only discarded once the video is known to contain all of them
    try:
        expected = require_frame_sequence(img_folder_path)
        published = publish_video(ffmpeg_stitch_video, mp4_path, expected_frames=expected, ffmpeg_location=ffmpeg_location, fps=fps, stitch_from_frame=0, stitch_to_frame=1000000, imgs_path=t, add_soundtrack=add_soundtrack, audio_path=audio_path, crf=f_crf, preset=f_preset, srt_path=srt_path)
        complete = published.info.frames == expected
        if status is not None:
            status.update(stitch=published.stitch, expected=expected, frames=published.info.frames)
    except Exception as e:
        exception_raised = True
        if status is not None:
            status["error"] = e
        print(f"An error occurred while stitching the video: {e}")

    keep = keep_imgs or not complete
    if not keep:
        shutil.rmtree(img_folder_path, ignore_errors=True)

    if orig_vid_name is not None and keep:
        shutil.move(img_folder_path, grandparent_folder)

    return None if exception_raised else mp4_path