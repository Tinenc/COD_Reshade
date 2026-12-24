#pragma once
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <d3dcompiler.h>
#include <wrl/client.h>
#include <cstdint>
using Microsoft::WRL::ComPtr;

// Single render thread, one graphics command list, one immutable scene pipeline.
// Only this host may provide a template. No general-purpose process attachment.
struct Lab {
    DWORD thread = 0;
    const D3D12_GRAPHICS_PIPELINE_STATE_DESC *creating = nullptr;
    bool recording = false, interactive = false, request = false;
    unsigned limit = 0, frames = 0, draws = 0, unique = 0;
    unsigned made = 0, failed = 0, swaps = 0;
    bool registered = false, panel = false, enabled = false;
    uint64_t key = 0;
    void (*release)() = nullptr;
};
