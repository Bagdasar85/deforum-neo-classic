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

from .args import DeforumOutputArgs, get_component_names, get_settings_component_names
from modules.shared import cmd_opts, opts
from modules.ui import create_output_panel, wrap_gradio_call
from modules.call_queue import wrap_gradio_gpu_call
from .run_deforum import run_deforum
from .settings import save_settings, load_all_settings, load_video_settings, get_default_settings_path, update_settings_path
from .ui_left import setup_deforum_left_side_ui
from .gradio_funcs import apply_initial_visibility, wire_visibility_refresh
from .ui_overview import get_startup_banner, wire_overview_controls, refresh_performance_options
from scripts.deforum_extend_paths import deforum_sys_extend
import gradio as gr
import os
import traceback
from .ui_error_dialog import settings_path_error, error_dialog_html
from .wan_options import WanDisabledError
from .ui_output import wire_output_destination
from .ui_icons import RESULT_TOOL_ICONS, COPY_FLASH_ICONS, button_icon_style

def on_ui_tabs():
    # extend paths using sys.path.extend so we can access all of our files and folders
    deforum_sys_extend()
    print(get_startup_banner())  # application version + Git SHA in the Forge startup log
    with gr.Blocks(analytics_enabled=False) as deforum_interface:
        components = {}
        dummy_component = gr.Button(visible=False)
        rejected_startup_settings = gr.State(False)
        with gr.Row(elem_id='deforum_progress_row', equal_height=False, variant='compact'):
            with gr.Column(scale=1, variant='panel'):
                # setting the left side of the ui:
                components = setup_deforum_left_side_ui()
            with gr.Column(scale=1, variant='compact'):
                id_part = 'deforum'
                with gr.Row(elem_id=f"{id_part}_generate_box", variant='compact'):
                    # Hidden at idle by style.css, not by visible=False: Forge's ".hidden" rule would keep it hidden forever.
                    pause = gr.Button('Pause', elem_id=f"{id_part}_skip")  # "_skip": Forge's Alt+Enter clicks this id
                    interrupt = gr.Button('Interrupt', elem_id=f"{id_part}_interrupt", visible=True)
                    # Disabled placeholder for every intermediate phase; javascript/deforum.js sets its label.
                    gr.Button('Interrupting...', elem_id=f"{id_part}_interrupting", elem_classes="generate-box-interrupting")
                    cancel_interpolation = gr.Button('Cancel interpolation', elem_id=f"{id_part}_cancel_interpolation")
                    submit = gr.Button('Generate', elem_id=f"{id_part}_generate", variant='primary')

                    # Client-side only: the button changes at once and the request goes to the extension's own route
                    # (job_lifecycle.py), so it never waits behind the running Generate callback.
                    pause.click(fn=None, inputs=[], outputs=[], _js="() => { deforumAction.togglePause(); return []; }",
                                show_progress='hidden')
                    interrupt.click(fn=None, inputs=[], outputs=[], _js="() => { deforumAction.interrupt(); return []; }",
                                    show_progress='hidden')
                    cancel_interpolation.click(fn=None, inputs=[], outputs=[], _js="() => { deforumAction.cancelInterpolation(); return []; }",
                                               show_progress='hidden')

                res = create_output_panel("deforum", opts.outdir_img2img_samples)
                
                #deforum_gallery, generation_info, html_info, _ 

                generation_info = res.generation_info
                html_info= res.html_log
                deforum_gallery = res.gallery

                # Single preview viewport. Forge's create_output_panel() builds, inside Column #deforum_results_panel:
                #   Group #deforum_gallery_container -> [Gallery #deforum_gallery, hidden Video #deforum_player]
                #   Row #image_buttons_deforum (.image-buttons) -> Forge's utility ToolButtons (open folder, save, save zip, send to ...)
                #   hidden File, Group -> [infotext, html_log #html_log_deforum, ...]
                # Re-entering those existing containers adds the video HTML to the SAME Group as the Gallery (the viewport) and the
                # Deforum buttons to the SAME Row as Forge's utility buttons, so there is one toolbar. style.css puts the Deforum
                # buttons on the left and Forge's on the right (flex order) and draws every icon from ui_icons.py.
                # Forge core is untouched; the native Gallery and its utility buttons keep their ids and callbacks.
                gallery_container = deforum_gallery.parent
                results_panel = gallery_container.parent
                toolbar = next((c for c in results_panel.children if getattr(c, 'elem_id', None) == f"image_buttons_{id_part}"), None)
                with gallery_container:
                    i1 = gr.HTML(None, elem_id='deforum_video_area', elem_classes=['neo-video-area'], visible=False)
                components['i1'] = i1
                if toolbar is None:  # Forge changed its panel layout: keep the controls usable in a row of our own
                    with results_panel:
                        toolbar = gr.Row(elem_id=f"image_buttons_{id_part}", elem_classes=['image-buttons'])
                with toolbar:
                    # Show/Update/Close are separate buttons so each state has a fixed Lucide icon, label and tooltip.
                    # DOM order is Show|Update, Close, Copy report: keep video actions together.
                    tool_classes = ['neo-icon-btn']
                    btn = gr.Button("Show video", elem_id='deforum_show_video_btn', elem_classes=tool_classes, variant='secondary',
                                    scale=0, min_width=0, tooltip="Show video")
                    update_btn = gr.Button("Update video", elem_id='deforum_update_video_btn', elem_classes=tool_classes, variant='secondary',
                                           visible=False, scale=0, min_width=0, tooltip="Update video")
                    close_btn = gr.Button("Close video", elem_id='deforum_close_video_btn', elem_classes=tool_classes, variant='secondary',
                                          visible=False, scale=0, min_width=0, tooltip="Close video")
                    copy_report_btn = gr.Button("Copy report", elem_id='deforum_copy_report_btn', elem_classes=tool_classes + ['neo-icon-btn-copy'],
                                                variant='secondary', scale=0, min_width=0, tooltip="Copy report")
                    # Replaces Forge's folder button, which only ever opens the img2img output root. Disabled until
                    # javascript/deforum.js knows of a generation folder; the browser sends a job id, never a path.
                    folder_btn = gr.Button("Open Generation Folder", elem_id='deforum_open_generation_folder', variant='secondary',
                                           visible=not getattr(cmd_opts, 'hide_ui_dir_config', False), interactive=False,
                                           scale=0, min_width=0, tooltip="Open Generation Folder")
                folder_btn.click(fn=None, inputs=[], outputs=[], _js="() => { deforumAction.openFolder(); return []; }",
                                 show_progress='hidden')
                stock = next((c for c in toolbar.children if getattr(c, 'elem_id', None) == f"{id_part}_open_folder"), None)
                if stock is not None:  # same place in the toolbar, one visible folder button
                    stock.visible = False
                    toolbar.children.remove(folder_btn)
                    toolbar.children.insert(toolbar.children.index(stock), folder_btn)
                components['btn'] = btn
                gr.HTML(button_icon_style(RESULT_TOOL_ICONS, flash_icons=COPY_FLASH_ICONS), elem_id='deforum_toolbar_icon_style', elem_classes=['neo-style-holder'])

                # Copy report: purely client-side. The plain-text report travels inside the report HTML (hidden <pre>), so no extra
                # Generate output is needed. A gr.Button + js is used because <script>/inline handlers inside gr.HTML are not reliable.
                # Feedback never touches the button's text or size: data-neo-flash swaps the icon mask and aria-label carries the message.
                copy_report_js = '''
                async () => {
                    const btn = document.getElementById('deforum_copy_report_btn');
                    const flash = (state, label) => {
                        if (!btn) { return; }
                        btn.dataset.neoFlash = state;
                        btn.setAttribute('aria-label', label);
                        clearTimeout(btn._neoFlash);
                        btn._neoFlash = setTimeout(() => { delete btn.dataset.neoFlash; btn.removeAttribute('aria-label'); }, 1400);
                    };
                    const src = document.querySelector('#html_log_deforum .neo-report-copytext');
                    const text = src ? src.textContent.trim() : '';
                    if (!text) { flash('empty', 'No report yet'); return []; }
                    let ok = false;
                    try {
                        if (navigator.clipboard && navigator.clipboard.writeText) {
                            await navigator.clipboard.writeText(text);
                            ok = true;
                        }
                    } catch (e) { ok = false; }
                    if (!ok) {  // non-secure context (e.g. LAN http): legacy copy through a temporary textarea
                        const ta = document.createElement('textarea');
                        ta.value = text;
                        ta.setAttribute('readonly', '');
                        ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
                        document.body.appendChild(ta);
                        ta.select();
                        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
                        document.body.removeChild(ta);
                    }
                    ok ? flash('ok', 'Copied') : flash('fail', 'Copy failed');
                    return [];
                }
                '''
                copy_report_btn.click(fn=None, inputs=[], outputs=[], _js=copy_report_js, show_progress='hidden')

                def show_vid():  # Show / Update video buttons related func
                    from .run_deforum import last_vid_data  # get latest vid preview data (this import needs to stay inside the function!)
                    return {
                        i1: gr.update(value=last_vid_data or "<p class='neo-video-empty'>No video available yet. Generate first, then click Update video.</p>", visible=True),
                        close_btn: gr.update(visible=True),
                        update_btn: gr.update(visible=True),
                        btn: gr.update(visible=False),
                    }
                video_outputs = [i1, close_btn, update_btn, btn]
                btn.click(fn=show_vid, inputs=[], outputs=video_outputs)
                update_btn.click(fn=show_vid, inputs=[], outputs=video_outputs)

                def close_vid():  # Close video button related func
                    return {
                        i1: gr.update(value=None, visible=False),
                        close_btn: gr.update(visible=False),
                        update_btn: gr.update(visible=False),
                        btn: gr.update(visible=True),
                    }
                close_btn.click(fn=close_vid, inputs=[], outputs=video_outputs)

                with gr.Row(variant='compact', equal_height=False, elem_id='deforum_settings_row', elem_classes=['neo-row', 'neo-row-settings']):
                    settings_path = gr.Textbox(get_default_settings_path(), elem_id='deforum_settings_path', label="Settings File", info="Settings are automatically loaded on startup. Path can be relative to webui folder OR full/absolute.", scale=1, min_width=0, max_lines=1, elem_classes=['neo-cell', 'neo-path-field'])
                    paste_load_btn = gr.Button('Paste & Load', elem_id='deforum_paste_load_btn', elem_classes=['neo-btn', 'neo-btn-compact'], scale=0, min_width=0)
                with gr.Row(variant='compact', elem_id='deforum_settings_buttons', elem_classes=['neo-row', 'neo-row-buttons']):
                    save_settings_btn = gr.Button('Save Settings', elem_id='deforum_save_settings_btn', elem_classes=['neo-btn'])
                    load_settings_btn = gr.Button('Load All Settings', elem_id='deforum_load_settings_btn', elem_classes=['neo-btn'])
                    load_video_settings_btn = gr.Button('Load Video Settings', elem_id='deforum_load_video_settings_btn', elem_classes=['neo-btn'])

        error_dialog = gr.HTML(value="", elem_id='deforum_error_dialog')
        error_dialog.do_not_save_to_config = True

        component_list = [components[name] for name in get_component_names()]

        generate_event = submit.click(
                    # DEF-FORGE-LEGACY-RENDER-01: uncaught exceptions in run_deforum made Forge's wrapper return only 3 values
                    # (default extra_outputs=[None, ""] + error html) for these 4 outputs -> "didn't receive enough output values".
                    # [gallery, resume_timestring, generation_info] + error html -> 4. Normal/handled returns are unchanged.
                    fn=wrap_gradio_gpu_call(run_deforum, extra_outputs=[None, gr.update(), ""]),
                    _js="submit_deforum",
                    inputs=[dummy_component, rejected_startup_settings] + component_list,
                    outputs=[
                         deforum_gallery,
                         components["resume_timestring"],
                         generation_info,
                         html_info                 
                    ],
                )
        # Runs once Gradio has delivered (or failed) that callback: only then does Generate become available again.
        generate_event.then(fn=None, inputs=[], outputs=[], _js="() => { deforumAction.callbackSettled(); return []; }",
                            show_progress='hidden')
        # The new result is now displayed: close a viewer still holding the previous video (Show video reopens the current one).
        generate_event.then(fn=close_vid, inputs=[], outputs=video_outputs, queue=False, show_progress='hidden', api_name=False)
        
        settings_component_list = [components[name] for name in get_settings_component_names()]
        video_settings_component_list = [components[name] for name in list(DeforumOutputArgs().keys())]

        save_settings_btn.click(
            fn=wrap_gradio_call(save_settings),
            inputs=[settings_path] + settings_component_list + video_settings_component_list,
            outputs=[],
        )
        
        # Explicit loads must not silently fall back to default settings.
        def checked_load(loader, args, operation):
            problem = settings_path_error(args[0], operation)
            if problem:
                return None, error_dialog_html(*problem)
            try:
                return list(loader(*args, strict=True)), ""
            except WanDisabledError as exc:
                return None, error_dialog_html("Settings could not be loaded", str(exc))
            except Exception as exc:
                print(f"{operation}: {type(exc).__name__}: {exc}")
                traceback.print_exc()
                return None, error_dialog_html("Settings could not be loaded",
                                               "The selected file could not be read or interpreted. Settings were not loaded.",
                                               f"{type(exc).__name__}: {exc}")

        # The Overview components are the canonical ones: loaders write them directly, no fan-out is needed.
        overview = components['overview']

        def load_all_with_error(*args):
            res, error = checked_load(load_all_settings, args, "Load All Settings")
            if res is None:
                return [gr.update() for _ in settings_component_list] + [error]
            return res + [""]

        load_all_event = load_settings_btn.click(
            fn=wrap_gradio_call(load_all_with_error),
            inputs=[settings_path] + settings_component_list,
            outputs=settings_component_list + [error_dialog],
        )

        # Paste & Load: the browser clipboard is read client-side (js runs BEFORE fn and its return value replaces the
        # inputs, so fn already receives the pasted path). On clipboard failure js puts a sentinel into the path slot;
        # fn then loads nothing and leaves every component (including the old path) untouched. Never starts generation.
        PASTE_FAIL_PREFIX = '\u0000PASTE_FAILED:'
        paste_load_js = '''
        async (...args) => {
            try {
                if (!navigator.clipboard || !navigator.clipboard.readText) {
                    throw new Error('clipboard API unavailable (needs localhost/https)');
                }
                const text = ((await navigator.clipboard.readText()) || '').trim();
                if (!text) { throw new Error('clipboard is empty'); }
                args[0] = text;
            } catch (e) {
                args[0] = '\\u0000PASTE_FAILED:' + ((e && e.message) ? e.message : String(e));
            }
            return args;
        }
        '''

        def paste_and_load(*args):
            path = args[0]
            unchanged = [gr.update() for _ in [settings_path] + settings_component_list]
            if not isinstance(path, str) or path.startswith(PASTE_FAIL_PREFIX):
                reason = path[len(PASTE_FAIL_PREFIX):] if isinstance(path, str) else 'no data'
                return unchanged + [error_dialog_html("Clipboard unavailable",
                    "Copy a settings file path and try again, or enter the path manually.", reason)]
            res, error = checked_load(load_all_settings, args, "Paste & Load")
            if res is None:
                return unchanged + [error]
            return [path] + res + [""]

        paste_outputs = [settings_path] + settings_component_list + [error_dialog]
        paste_load_event = paste_load_btn.click(
            fn=wrap_gradio_call(paste_and_load),
            _js=paste_load_js,
            inputs=[settings_path] + settings_component_list,
            outputs=paste_outputs,
        )

        def load_video_with_error(*args):
            res, error = checked_load(load_video_settings, args, "Load Video Settings")
            if res is None:
                return [gr.update() for _ in video_settings_component_list] + [error]
            return res + [""]

        load_video_event = load_video_settings_btn.click(
            fn=wrap_gradio_call(load_video_with_error),
            inputs=[settings_path] + video_settings_component_list,
            outputs=video_settings_component_list + [error_dialog],
        )

        def clear_startup_rejection(error):
            return gr.update() if error else False

        for event in (load_all_event, paste_load_event):
            event.success(fn=clear_startup_rejection, inputs=[error_dialog], outputs=[rejected_startup_settings],
                          queue=False, api_name=False)

        # Overview-only controls: FPS normalization, Seed random, Append timestring, Performance options.
        overview_events = wire_overview_controls(overview)
        wire_output_destination(deforum_interface, components, generate_event,
                                (load_all_event, paste_load_event, load_video_event), overview_events)
        wire_visibility_refresh(deforum_interface, components['initial_visibility_rules'],
                                (load_all_event, paste_load_event, load_video_event), error_dialog)
        
    # handle settings loading on UI launch
    def trigger_load_general_settings():
        print("Loading general settings...")
        
        # First check if deforum_settings.txt exists in webui root
        import os
        from modules import paths_internal
        webui_root_settings = os.path.join(paths_internal.script_path, "deforum_settings.txt")
        
        # Determine the settings file to load
        if os.path.isfile(webui_root_settings):
            # Use the settings file from webui root if it exists
            settings_file_path = webui_root_settings
            print(f"Loading existing settings from webui root: {settings_file_path}")
        else:
            # Fall back to default settings provided by the extension
            settings_file_path = get_default_settings_path()
            print(f"No settings found in webui root, using default settings from: {settings_file_path}")
        
        # Update the settings path field with the path
        settings_path.value = settings_file_path
        
        # Now call load_all_settings with ui_launch=True to update all components
        inputs = [settings_file_path] + [component.value for component in settings_component_list]
        try:
            updated_values = load_all_settings(*inputs, ui_launch=True)[0]
        except WanDisabledError as exc:
            message = f"{exc} Load a compatible settings file before generating."
            print(f"Deforum startup settings skipped: {settings_file_path}. {message}")
            error_dialog.value = error_dialog_html("Startup settings could not be loaded", message)
            rejected_startup_settings.value = True
            updated_values = {}
        
        # Update all the component values
        settings_component_name_to_obj = {name: component for name, component in zip(get_settings_component_names(), settings_component_list)}
        for key, value in updated_values.items():
            if key in settings_component_name_to_obj:
                settings_component_name_to_obj[key].value = value['value']
        # Performance options come from Forge options, not from the settings file.
        refresh_performance_options(overview)
        apply_initial_visibility(components['initial_visibility_rules'])
    # Always load settings on startup - either from persistent settings path (if enabled),
    # from webui root, or from the extension's default settings
    trigger_load_general_settings()
        
    return [(deforum_interface, "Deforum", "deforum_interface")]
