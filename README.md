# Deforum Neo Classic

**Classic Deforum. Refined for Forge Neo.**

Deforum Neo Classic is an independently maintained fork of the classic Deforum animation extension, focused on compatibility, reliability, performance and everyday creative workflows in [Forge Neo](https://github.com/Haoming02/sd-webui-forge-classic/tree/neo).

Originally created to work with Deforum Shifter, a separate creative editor designed to make building Deforum animations faster and more intuitive, Neo Classic remains a standalone Forge extension. Shifter is not required.

![Deforum Neo Classic — Overview and Generation Report](assets/neo-classic-overview.png)

## Current Highlights — December 10, 2026

- **Overview:** A new default starting tab brings frequently used generation controls together.
- **Graphite Console:** A refreshed, more compact interface with a shared image and video preview area.
- **Generation Report:** The verbose post-generation output has been replaced by a concise report with status, frame count, phase timings and a Copy report action.
- **Advanced:** Distribution, Camera Shakify, Parseq and other specialized tools share a dedicated tab.
- **Performance:** Optional asynchronous PNG writing reduces frame-saving overhead without modifying the generation algorithms.

## Core Features

Neo Classic retains the established Classic Deforum workflow:

- 2D and 3D animation, camera movement and keyframe schedules.
- Frame-based prompt, seed, strength and sampling parameter control.
- Init images, Video Input, Hybrid Video and Interpolation.
- PNG sequences, video output and frame interpolation.
- Integrated tools such as ControlNet, FreeU and Kohya HR Fix.

Additional inherited tools remain available in the interface, including those grouped under Advanced. Not every inherited feature or experimental rendering path has been independently validated in Neo Classic.

## Performance

Asynchronous PNG writing allows frame encoding and disk I/O to overlap with generation. Completed PNG files are published atomically, which also helps external applications discover finished frames.

A preliminary comparison of twelve 96-frame generation jobs on Forge Neo 2.32 produced the following results:

| Average time | Async OFF | Async ON |
| --- | ---: | ---: |
| Render loop | 44.93 s | 42.98 s |
| Total job time | 46.96 s | 45.04 s |

Total job time was approximately **4% lower** with asynchronous writing enabled. The optimization does not change the diffusion algorithms or artistic parameters. Actual gains depend on the workload and system.

The option is available under **Overview → Performance** for supported Classic 2D/3D rendering paths. Starting with version 1.013, it is enabled by default when no saved Forge preference exists. Explicit saved OFF preferences are preserved. The checkbox is excluded from Forge UI Defaults so its value follows the actual Forge option; startup behavior still awaits runtime validation. The Generation Report shows whether the writer was actually active for the job.

## Compatibility

Primary development and testing environment:

| Component | Tested version |
| --- | --- |
| Forge | Forge Neo 2.32 |
| Operating system | Windows 11 |
| Python | 3.13.15 |
| PyTorch | 2.14.0+cu130 |
| Neo Classic | [1.013](VERSION) |

Successful Classic generation workflows have been observed with SDXL and Z-Image Turbo. The environment above is a tested configuration, not a minimum requirement or a guarantee of compatibility with every model and Forge version.

## Installation

The intended installation method is through Forge Neo:

1. Back up any existing Deforum extension and avoid running two copies of Deforum in the same installation.
2. Open **Extensions → Install from URL**.
3. Enter the following repository URL:

   ```text
   https://github.com/Bagdasar85/deforum-neo-classic.git
   ```

4. Install the extension and restart Forge.
5. Open the Deforum tab and check the displayed Neo Classic version.

The default repository branch is `classic-baseline`. An installation script for Python dependencies is included. A clean installation through this method has not yet been independently validated.

### Experimental Wan Video

Starting with 1.031, Wan Video defaults to off. To expose its controls, select **Settings → Deforum → Enable experimental Wan Video integration**, apply the setting, and restart WebUI.

If your Wan setup needs extra Python packages, review [requirements-wan.txt](requirements-wan.txt) against the packages in your Forge environment. Use Forge's Python interpreter to install any missing compatible packages explicitly with `python -m pip install <package-spec>` from that list. Keep Forge's installed Transformers version. The setting only exposes the experimental controls. The inherited Wan package currently has a missing internal `wan/models/` module and may fail when used.

## Credits & License

Neo Classic builds on the work of the [original Deforum project](https://github.com/deforum-art) and the [Tok/sd-forge-deforum](https://github.com/Tok/sd-forge-deforum) fork.

Thanks to the Forge Neo developers, Deforum contributors, and the creators of inherited tools, including [Camera Shakify](https://github.com/EatTheFuture/camera_shakify) and [Lucide](https://github.com/lucide-icons/lucide).

The Deforum extension is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0). See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for copyright and third-party notices. Inherited components may have additional license terms.
