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

import json
import os
import sys

import modules.shared as sh
from modules.sd_models import FakeInitialModel

from .args import DeforumArgs, DeforumAnimArgs, DeforumOutputArgs, ParseqArgs, LoopArgs, get_settings_component_names, \
    pack_args, FreeUArgs, KohyaHRFixArgs, WanArgs, normalize_fps
from .defaults import mask_fill_choices, get_camera_shake_list
from .deforum_controlnet import controlnet_component_names
from .deprecation_utils import handle_deprecated_settings
from .wan_options import require_animation_mode
from .general_utils import get_deforum_version, clean_gradio_path_strings


def get_extension_base_dir():
    """Return the base directory of the extension"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

def get_default_settings_path():
    """Return the path to the default settings file in the extension directory"""
    return os.path.join(get_extension_base_dir(), "scripts", "default_settings.txt")


def get_keys_to_exclude():
    return ["init_sample", "perlin_w", "perlin_h", "image_path", "outdir", "init_image_box"]
    # perlin params are used just not shown in ui for now, so not to be deleted
    # image_path and outdir are in use, not to be deleted
    # init_image_box is PIL object not string, so ignore.

# --- shifter_output_root (optional absolute output root, carried from settings JSON to the next generation) ---
SHIFTER_OUTPUT_ROOT_KEY = "shifter_output_root"
_UNSET = object()
_pending_shifter_output_root = None  # WebUI context: set by every Load All Settings, persists until the next load
_batch_shifter_output_root = _UNSET  # per-file value for override-with-file (batch) runs; never touches the WebUI context


def set_pending_shifter_output_root(value):
    global _pending_shifter_output_root
    _pending_shifter_output_root = value


def set_batch_shifter_output_root(value):
    global _batch_shifter_output_root
    _batch_shifter_output_root = value


def get_effective_shifter_output_root(use_batch_file):
    """Raw value for the current run. Batch/override-with-file runs use only their own file's value (no inheritance
    from the WebUI context); otherwise the WebUI context value is used and stays set for later generations."""
    global _batch_shifter_output_root
    batch_value, _batch_shifter_output_root = _batch_shifter_output_root, _UNSET
    if use_batch_file and batch_value is not _UNSET:
        return batch_value
    return _pending_shifter_output_root


def resolve_shifter_output_root(value):
    """None/empty -> None (standard Forge output). Otherwise a validated, normalized absolute directory.
    Raises ValueError (never falls back silently) when the value is invalid or the directory is not writable."""
    import tempfile
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{SHIFTER_OUTPUT_ROOT_KEY} must be a string path, got {type(value).__name__}")
    raw = value.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1].strip()
    if not raw:
        return None
    if os.name == 'nt' and not os.path.splitdrive(raw)[0]:
        raise ValueError(f"{SHIFTER_OUTPUT_ROOT_KEY} must be an absolute path with a drive letter or UNC share: '{value}'")
    if not os.path.isabs(raw):
        raise ValueError(f"{SHIFTER_OUTPUT_ROOT_KEY} must be an absolute path: '{value}'")
    path = os.path.normpath(raw)
    try:
        os.makedirs(path, exist_ok=True)
        if not os.path.isdir(path):
            raise OSError("not a directory")
        with tempfile.TemporaryFile(dir=path):
            pass  # write-access check
    except Exception as e:
        raise ValueError(f"{SHIFTER_OUTPUT_ROOT_KEY} '{value}' is invalid or not writable: {e}")
    return path


def load_args(args_dict_main, args, anim_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, video_args, custom_settings_file, root, run_id, wan_args):
    custom_settings_file = custom_settings_file[run_id]
    set_batch_shifter_output_root(_UNSET)
    print(f"reading custom settings from {custom_settings_file.name}")
    if not os.path.isfile(custom_settings_file.name):
        print('Custom settings file does not exist. Using in-notebook settings.')
        return
    with open(custom_settings_file.name, "r") as f:
        try:
            jdata = json.loads(f.read())
        except:
            return False
        handle_deprecated_settings(jdata)
        require_animation_mode(jdata.get("animation_mode", anim_args.animation_mode))
        set_batch_shifter_output_root(jdata.get(SHIFTER_OUTPUT_ROOT_KEY))
        for name in vars(wan_args):
            if name in jdata:
                setattr(wan_args, name, jdata[name])
        root.animation_prompts = jdata.get("prompts", root.animation_prompts)
        if "animation_prompts_positive" in jdata:
            args_dict_main['animation_prompts_positive'] = jdata["animation_prompts_positive"]
        if "animation_prompts_negative" in jdata:
            args_dict_main['animation_prompts_negative'] = jdata["animation_prompts_negative"]
        keys_to_exclude = get_keys_to_exclude()
        for args_namespace in [args, anim_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, video_args]:
            for k, v in vars(args_namespace).items():
                if k not in keys_to_exclude:
                    if k in jdata:
                        setattr(args_namespace, k, jdata[k])
                    else:
                        print(f"Key {k} doesn't exist in the custom settings data! Using default value of {v}")
        print(args, anim_args, parseq_args, loop_args)
        return True

# save settings function that get calls when run_deforum is being called
def save_settings_from_animation_run(args, anim_args, parseq_args, loop_args, controlnet_args, freeu_args, kohya_hrfix_args, video_args, root, full_out_file_path = None, wan_args = None):
    if full_out_file_path:
        args.__dict__["seed"] = root.raw_seed
        args.__dict__["batch_name"] = root.raw_batch_name
    args.__dict__["prompts"] = root.animation_prompts
    args.__dict__["positive_prompts"] = args.positive_prompts
    args.__dict__["negative_prompts"] = args.negative_prompts
    exclude_keys = get_keys_to_exclude()
    settings_filename = full_out_file_path if full_out_file_path else os.path.join(args.outdir, f"{root.timestring}_settings.txt")
    existed_before = os.path.exists(settings_filename)
    with open(settings_filename, "w+", encoding="utf-8") as f:
        s = {}
        # Preserve Wan values on generation snapshots as well as explicit settings saves.
        dicts_to_merge = [args.__dict__, anim_args.__dict__, parseq_args.__dict__, loop_args.__dict__, controlnet_args.__dict__, freeu_args.__dict__, kohya_hrfix_args.__dict__, video_args.__dict__]
        if wan_args is None:
            wan_args = getattr(root, "wan_args", None)
        if wan_args is not None:
            dicts_to_merge.append(wan_args.__dict__)
        
        for d in dicts_to_merge:
            s.update({k: v for k, v in d.items() if k not in exclude_keys})
        s["sd_model_name"] = sh.sd_model.sd_checkpoint_info.name
        s["sd_model_hash"] = sh.sd_model.sd_checkpoint_info.hash
        s["deforum_git_commit_id"] = get_deforum_version()
        json.dump(s, f, ensure_ascii=False, indent=4)
    ownership = getattr(root, "output_ownership", None)
    if ownership is not None and not full_out_file_path and not existed_before:
        ownership.record_file(settings_filename)  # proven written by this job (see output_lifecycle.py)

# In gradio gui settings save/ load funcs:
def save_settings(*args, **kwargs):
    settings_path = args[0].strip()
    settings_path = clean_gradio_path_strings(settings_path)
    
    # If path is empty, use a default path in the webui root
    if not settings_path:
        from modules import paths_internal
        settings_path = os.path.join(paths_internal.script_path, "deforum_settings.txt")
        print(f"No settings path provided, using default path in webui root: {settings_path}")
    
    settings_path = os.path.realpath(settings_path)
    
    # Create directory if it doesn't exist
    settings_dir = os.path.dirname(settings_path)
    if not os.path.exists(settings_dir) and settings_dir != '':
        try:
            os.makedirs(settings_dir, exist_ok=True)
            print(f"Created directory: {settings_dir}")
        except Exception as e:
            print(f"Error creating directory {settings_dir}: {str(e)}")
            # If we can't create the directory, save to the webui root as fallback
            from modules import paths_internal
            settings_path = os.path.join(paths_internal.script_path, "deforum_settings.txt")
            print(f"Falling back to saving in webui root: {settings_path}")
    
    settings_component_names = get_settings_component_names()
    data = {settings_component_names[i]: args[i+1] for i in range(0, len(settings_component_names))}
    args_dict = pack_args(data, DeforumArgs)
    anim_args_dict = pack_args(data, DeforumAnimArgs)
    parseq_dict = pack_args(data, ParseqArgs)
    
    # Handle animation prompts with proper error checking
    try:
        args_dict["prompts"] = json.loads(data['animation_prompts'])
    except json.JSONDecodeError as e:
        print(f"Error parsing animation prompts JSON: {str(e)}")
        # Use empty prompts as fallback if JSON is invalid
        args_dict["prompts"] = {}
    
    args_dict["animation_prompts_positive"] = data['animation_prompts_positive']
    args_dict["animation_prompts_negative"] = data['animation_prompts_negative']
    loop_dict = pack_args(data, LoopArgs)
    controlnet_dict = pack_args(data, controlnet_component_names)
    freeu_args_dict = pack_args(data, FreeUArgs)
    kohya_hrfix_args_dict = pack_args(data, KohyaHRFixArgs)
    wan_args_dict = pack_args(data, WanArgs)
    video_args_dict = pack_args(data, DeforumOutputArgs)
    combined = {**args_dict, **anim_args_dict, **parseq_dict, **loop_dict, **controlnet_dict, **freeu_args_dict, **kohya_hrfix_args_dict, **wan_args_dict, **video_args_dict}
    exclude_keys = get_keys_to_exclude()
    filtered_combined = {k: v for k, v in combined.items() if k not in exclude_keys}
    
    # Add metadata to settings file
    if not isinstance(sh.sd_model, FakeInitialModel):
        filtered_combined["sd_model_name"] = sh.sd_model.sd_checkpoint_info.name
        filtered_combined["sd_model_hash"] = sh.sd_model.sd_checkpoint_info.hash
    filtered_combined["deforum_git_commit_id"] = get_deforum_version()
    
    # Save the file with error handling
    try:
        print(f"Saving settings to {settings_path}")
        with open(settings_path, "w", encoding='utf-8') as f:
            f.write(json.dumps(filtered_combined, ensure_ascii=False, indent=4))
        print(f"Settings saved successfully to {settings_path}")
    except Exception as e:
        print(f"Error saving settings to {settings_path}: {str(e)}")
        # Try to save to webui root as fallback
        try:
            from modules import paths_internal
            fallback_path = os.path.join(paths_internal.script_path, "deforum_settings.txt")
            print(f"Attempting to save to fallback location: {fallback_path}")
            with open(fallback_path, "w", encoding='utf-8') as f:
                f.write(json.dumps(filtered_combined, ensure_ascii=False, indent=4))
            print(f"Settings saved to fallback location: {fallback_path}")
        except Exception as e2:
            print(f"Error saving to fallback location: {str(e2)}")
    
    # Return empty message to clear any previous messages
    return [""]

def update_settings_path(path):
    """Updates the settings path field after loading settings"""
    return path


def load_all_settings(*args, ui_launch=False, update_path=False, strict=False, **kwargs):
    import gradio as gr
    if not strict:
        set_pending_shifter_output_root(None)  # startup/legacy load keeps its existing reset behavior
    settings_path = args[0].strip()
    settings_path = clean_gradio_path_strings(settings_path)
    settings_path = os.path.realpath(settings_path)
    settings_component_names = get_settings_component_names()
    data = {settings_component_names[i]: args[i+1] for i in range(len(settings_component_names))}
    
    # First check webui root for deforum_settings.txt if no specific path is provided
    if strict and not os.path.isfile(settings_path):
        raise FileNotFoundError(settings_path)
    if not strict and (settings_path == get_default_settings_path() or not os.path.exists(settings_path)):
        # Check for a settings file in webui root
        from modules import paths_internal
        webui_root_settings = os.path.join(paths_internal.script_path, "deforum_settings.txt")
        if os.path.isfile(webui_root_settings):
            print(f"Using settings file from webui root: {webui_root_settings}")
            settings_path = webui_root_settings
    
    # Check if the file exists, if not fall back to default settings
    if not os.path.isfile(settings_path):
        default_path = get_default_settings_path()
        print(f"The settings file '{settings_path}' does not exist. Using default settings from {default_path}")
        settings_path = default_path
        # If default file also doesn't exist, return unchanged data
        if not os.path.isfile(settings_path):
            print(f"Default settings file '{default_path}' also not found. The values will be unchanged.")
            if ui_launch:
                return ({key: gr.update(value=value) for key, value in data.items()},)
            else:
                return [settings_path] + list(data.values()) + [""]
    
    print(f"Reading settings from {settings_path}")

    try:
        with open(settings_path, "r", encoding='utf-8') as f:
            jdata = json.load(f)
            if strict and not isinstance(jdata, dict):
                raise ValueError('Settings must be a JSON object')
            handle_deprecated_settings(jdata)
            if 'animation_prompts' in jdata:
                jdata['prompts'] = jdata['animation_prompts']
    except Exception as e:
        if strict:
            raise
        print(f"Error loading settings file: {str(e)}")
        # If there's an error loading the file, fall back to default settings
        default_path = get_default_settings_path()
        print(f"Falling back to default settings from {default_path}")
        settings_path = default_path
        if not os.path.isfile(settings_path):
            print(f"Default settings file '{default_path}' also not found. The values will be unchanged.")
            if ui_launch:
                return ({key: gr.update(value=value) for key, value in data.items()},)
            else:
                return [settings_path] + list(data.values()) + [""]
        with open(settings_path, "r", encoding='utf-8') as f:
            jdata = json.load(f)
            if strict and not isinstance(jdata, dict):
                raise ValueError('Settings must be a JSON object')
            handle_deprecated_settings(jdata)
            if 'animation_prompts' in jdata:
                jdata['prompts'] = jdata['animation_prompts']

    require_animation_mode(jdata.get("animation_mode"))

    # Optional field that has no UI component: remember it for the next Generate
    if not strict:
        set_pending_shifter_output_root(jdata.get(SHIFTER_OUTPUT_ROOT_KEY))
    if jdata.get(SHIFTER_OUTPUT_ROOT_KEY):
        print(f"{SHIFTER_OUTPUT_ROOT_KEY} found in settings: {jdata.get(SHIFTER_OUTPUT_ROOT_KEY)}")

    result = {}
    for key, default_val in data.items():
        val = jdata.get(key, default_val)
        if key == 'show_info_on_ui':
            # Presentation preference, not a generation setting. Keep the legacy field/arity.
            val = False if ui_launch else default_val
        elif key == 'sampler' and isinstance(val, int):
            from modules.sd_samplers import samplers_for_img2img
            val = samplers_for_img2img[val].name
        elif key == 'fps':
            val = normalize_fps(val, default_val)  # legacy float / out-of-range / empty values -> valid integer 1-240
        elif key == 'fill' and isinstance(val, int):
            val = mask_fill_choices[val]
        elif key in {'reroll_blank_frames', 'noise_type'} and key not in jdata:
            default_key_val = (DeforumArgs if key != 'noise_type' else DeforumAnimArgs)()[key]["value"]
            print(f"{key} not found in load file, using default value: {default_key_val}")
            val = default_key_val
        elif key in {'animation_prompts_positive', 'animation_prompts_negative'}:
            val = jdata.get(key, default_val)
        elif key == 'animation_prompts' and 'prompts' in jdata:
            val = json.dumps(jdata['prompts'], ensure_ascii=False, indent=4)
        # Special handling for camera shake
        elif key == 'shake_name':
            # Check if the value is a key in the camera shake list
            camera_shake_list = get_camera_shake_list()
            if val in camera_shake_list.keys():
                # If it's a key, convert it to the display name
                print(f"Converting camera shake key '{val}' to display name '{camera_shake_list[val]}'")
                val = camera_shake_list[val]
            # Make sure the value exists in the list of display names
            elif val not in camera_shake_list.values():
                print(f"Warning: Unknown camera shake value '{val}'. Using default 'Investigation'.")
                val = 'Investigation'

        result[key] = val

    if strict:
        set_pending_shifter_output_root(jdata.get(SHIFTER_OUTPUT_ROOT_KEY))

    # Include the settings path in the results
    if ui_launch:
        updates = {key: gr.update(value=value) for key, value in result.items()}
        # Add the settings path update
        updates['settings_path'] = gr.update(value=settings_path)
        return (updates,)
    else:
        # Return values for all components
        return list(result.values())


def load_video_settings(*args, strict=False, **kwargs):
    video_settings_path = args[0].strip()
    video_settings_path = clean_gradio_path_strings(video_settings_path)
    video_settings_path = os.path.realpath(video_settings_path)
    vid_args_names = list(DeforumOutputArgs().keys())
    data = {vid_args_names[i]: args[i+1] for i in range(0, len(vid_args_names))}
    
    # First check webui root for deforum_settings.txt if no specific path is provided
    if strict and not os.path.isfile(video_settings_path):
        raise FileNotFoundError(video_settings_path)
    if not strict and (video_settings_path == get_default_settings_path() or not os.path.exists(video_settings_path)):
        # Check for a settings file in webui root
        from modules import paths_internal
        webui_root_settings = os.path.join(paths_internal.script_path, "deforum_settings.txt")
        if os.path.isfile(webui_root_settings):
            print(f"Using video settings from webui root file: {webui_root_settings}")
            video_settings_path = webui_root_settings
    
    # Check if the file exists, if not fall back to default settings
    if not os.path.isfile(video_settings_path):
        default_path = get_default_settings_path()
        print(f"The video settings file '{video_settings_path}' does not exist. Using default settings from {default_path}")
        video_settings_path = default_path
        # If default file also doesn't exist, return unchanged data
        if not os.path.isfile(video_settings_path):
            print(f"Default settings file '{default_path}' also not found. The values will be unchanged.")
            return [data[name] for name in vid_args_names]
    
    print(f"Reading video settings from {video_settings_path}")
    
    try:
        with open(video_settings_path, "r", encoding='utf-8') as f:
            jdata = json.load(f)
            if strict and not isinstance(jdata, dict):
                raise ValueError('Settings must be a JSON object')
            handle_deprecated_settings(jdata)
    except Exception as e:
        if strict:
            raise
        print(f"Error loading video settings file: {str(e)}")
        # If there's an error loading the file, fall back to default settings
        default_path = get_default_settings_path()
        print(f"Falling back to default settings from {default_path}")
        video_settings_path = default_path
        if not os.path.isfile(video_settings_path):
            print(f"Default settings file '{default_path}' also not found. The values will be unchanged.")
            return [data[name] for name in vid_args_names]
        with open(video_settings_path, "r", encoding='utf-8') as f:
            jdata = json.load(f)
            if strict and not isinstance(jdata, dict):
                raise ValueError('Settings must be a JSON object')
            handle_deprecated_settings(jdata)
        
    require_animation_mode(jdata.get("animation_mode"))
    ret = []

    for key in data:
        if key == 'add_soundtrack':
            # Handle the add_soundtrack property with error checking
            if key in jdata:
                add_soundtrack_val = jdata[key]
                if type(add_soundtrack_val) == bool:
                    ret.append('File' if add_soundtrack_val else 'None')
                else:
                    ret.append(add_soundtrack_val)
            else:
                # Default to None if not specified
                ret.append('None')
        elif key == 'fps':
            ret.append(normalize_fps(jdata.get(key, data[key]), data[key]))
        elif key in jdata:
            ret.append(jdata[key])
        else:
            ret.append(data[key])
    
    return ret
