# Viztus Splats (OpenFX plugin for DaVinci Resolve)

Renders a Gaussian splat PLY with a camera, the Viztus splat effects and relighting with lamps. CPU renderer, all cores.
`core/` has no OFX in it (PLY, effects, relight, rasteriser) and builds on its own (`core/test_main.cpp`).

Build for Windows from Linux (zig as the cross compiler; OpenFX headers from https://github.com/AcademySoftwareFoundation/openfx):

    pip install ziglang
    python -m ziglang c++ -target x86_64-windows-gnu -O2 -std=c++17 -shared -I<openfx>/include -I. \
        ofx_plugin.cpp core/ply.cpp core/fx.cpp core/relight.cpp core/render.cpp -o ViztusSplats.ofx

Install: `ViztusSplats.ofx.bundle/Contents/Win64/ViztusSplats.ofx` into `C:\Program Files\Common Files\OFX\Plugins` (install.bat does it, as administrator).
