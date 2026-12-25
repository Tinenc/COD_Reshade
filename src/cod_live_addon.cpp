// COD HQ runtime buffer capture addon (ReShade 6.9, D3D12).
//
// Key design principles (verified against Steam build 26884249 frame1759):
// 1. IW9 uses Transient Heap Aliasing: G-buffer / material targets are
//    overwritten by later passes before Present.  We capture them *in-frame*
//    inside addon_event::barrier (called AFTER ResourceBarrier) right as they
//    transition from render_target / unordered_access to shader_resource.
// 2. Inside on_barrier we ONLY emit pure copy commands (copy_resource for
//    4x MSAA staging, copy_texture_region subresource 0 for 1-sample/arrays).
//    We NEVER bind PSOs, alter root signatures, or call resolve_texture_region
//    inside game command lists (avoiding pipeline corruption and Async Compute
//    queue restrictions).
// 3. Inside on_render_technique (ReShade's isolated graphics command list),
//    we unpack our self-owned 4x MSAA staging textures:
//      - R11G11B10_FLOAT x4 -> resolve_texture_region -> readback
//      - R16_UINT x4 (Geometry Normal) -> Compute Shader Texture2DMS::Load(xy,0) -> readback
//    and copy end-of-frame persistent targets like 1920x1088 R16_FLOAT FloatZ.
// 4. Readback mapping waits >= 3 Present frames after copy and writes an atomic
//    manifest.json carrying semantic role, format, dimensions, layers, and pitch
//    so the Python decoder never relies on fragile slot indices.
#include <windows.h>
#include <share.h>
#include <reshade.hpp>
#include <cstdio>
#include <cstdarg>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>
#include <unordered_map>
#include <unordered_set>
#include <algorithm>
#include <mutex>

// Minimal COM / D3DCompiler typedefs so we load d3dcompiler_47.dll dynamically.
struct ID3DBlobMinimal
{
    struct Vtbl
    {
        HRESULT(__stdcall *QueryInterface)(ID3DBlobMinimal *, const void *, void **);
        ULONG(__stdcall *AddRef)(ID3DBlobMinimal *);
        ULONG(__stdcall *Release)(ID3DBlobMinimal *);
        void *(__stdcall *GetBufferPointer)(ID3DBlobMinimal *);
        SIZE_T(__stdcall *GetBufferSize)(ID3DBlobMinimal *);
    };
    Vtbl *lpVtbl;
};

using PFN_D3DCompile = HRESULT(WINAPI *)(
    const void *pSrcData, SIZE_T SrcDataSize, const char *pSourceName,
    const void *pDefines, void *pInclude, const char *pEntrypoint,
    const char *pTarget, UINT Flags1, UINT Flags2,
    ID3DBlobMinimal **ppCode, ID3DBlobMinimal **ppErrorMsgs);

static FILE *g_log = nullptr;
static char g_outDir[MAX_PATH] = {};
static uint32_t g_frame = 0;
static uint32_t g_present = 0;
static uint32_t g_fullW = 0;
static uint32_t g_fullH = 0;
static uint32_t g_barrierOrder = 0;
static constexpr uint32_t kCaptureInterval = 15; // ~4 fps at 60Hz

static void init_out_dir()
{
    DWORD n = GetEnvironmentVariableA("COD_LIVE_CAPTURE_DIR", g_outDir, MAX_PATH);
    if (n > 0 && n < MAX_PATH)
        return;
    char home[MAX_PATH] = {};
    DWORD hn = GetEnvironmentVariableA("USERPROFILE", home, MAX_PATH);
    if (hn > 0 && hn + 32 < MAX_PATH)
        sprintf_s(g_outDir, "%s\\Desktop\\cod_live_capture", home);
    else
        strcpy_s(g_outDir, "C:\\Users\\Public\\cod_live_capture");
}

static bool is_full_res(uint32_t w, uint32_t h)
{
    if (g_fullW > 0 && g_fullH > 0)
        return w == g_fullW && h == g_fullH;
    return w >= 960 && w <= 4096 && h >= 540 && h <= 2304 && w > h;
}

static bool is_half_res(uint32_t w, uint32_t h)
{
    if (g_fullW > 0 && g_fullH > 0)
        return w == (g_fullW / 2) && h == (g_fullH / 2);
    return w >= 480 && w <= 2048 && h >= 270 && h <= 1152 && w > h;
}

static void logf(const char *fmt, ...)
{
    if (!g_log) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    fprintf(g_log, "%02d:%02d:%02d.%03d ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_list a;
    va_start(a, fmt);
    vfprintf(g_log, fmt, a);
    va_end(a);
    fprintf(g_log, "\n");
    fflush(g_log);
}

enum class Role : uint32_t
{
    Unknown = 0,
    FloatZ1920,     // Full-res (e.g. 1920x1088 / 2288x960) R16_FLOAT x1 mip>=10 (Native Linear FloatZ)
    GeomNormalX4,   // Half-res R16_UINT x4 (Visibility PrePass Geometry Normal)
    GtaoBentArr4,   // Half-res R32_UINT x1 arr=4 (cs_gtao 2x2 interleaved Bent Normal hi16 + GTAO lo8)
    SunVisArr4,     // Half-res R11G11B10 x1 arr=4 (cs_sunvis / fog 2x2 interleaved)
    NormalPyr,      // Half-res R8G8_SNORM x1 mip>=4 (cs_diffuse_downsample_interior_init normal pyramid)
    MatRt0,         // Half-res R11G11B10 x4 MRT0 (Direct/Specular Lighting Split)
    MatRt1,         // Half-res R11G11B10 x4 MRT1 (Diffuse/SSS Irradiance Split)
    SceneX4,        // Half-res R11G11B10 x4 single RT (SceneColor / Combine)
    ColorX4,        // Half-res R11G11B10 x4 unclassified until RTV bind
    SssAlbedoArr4,  // Half-res R8G8B8A8_UNORM x1 arr=4 (2x2 interleaved SSS sqrt(albedo))
    SssProfileArr4, // Half-res R8G8_UNORM x1 arr=4 (2x2 interleaved SSS radius/profile)
    ShadowSpotArr8, // Full-res R8_UNORM x1 arr=8 (SpotVis Shadow)
    Scene1920,      // Full-res R11G11B10 x1 (VRS Resolved SceneColor)
    DepthPacked960, // Half-res R32_FLOAT x1 (Packed depth/vel)
    Velocity1920,   // Full-res R16G16_FLOAT x1 (Full-res resolved velocity)
};

static const char *role_name(Role r)
{
    switch (r)
    {
    case Role::FloatZ1920: return "FLOATZ_1920";
    case Role::GeomNormalX4: return "GEOM_NORMAL_X4";
    case Role::GtaoBentArr4: return "GTAO_BENT_ARR4";
    case Role::SunVisArr4: return "SUNVIS_ARR4";
    case Role::NormalPyr: return "NORMAL_PYR";
    case Role::MatRt0: return "MAT_RT0";
    case Role::MatRt1: return "MAT_RT1";
    case Role::SceneX4: return "SCENE_X4";
    case Role::ColorX4: return "COLOR_X4";
    case Role::SssAlbedoArr4: return "SSS_ALBEDO_ARR4";
    case Role::SssProfileArr4: return "SSS_PROFILE_ARR4";
    case Role::ShadowSpotArr8: return "SHADOW_SPOT_ARR8";
    case Role::Scene1920: return "SCENE_1920";
    case Role::DepthPacked960: return "DEPTH_PACKED_960";
    case Role::Velocity1920: return "VELOCITY_1920";
    default: return "UNKNOWN";
    }
}

struct Track
{
    reshade::api::resource_usage state = reshade::api::resource_usage::undefined;
    bool known = false;
    uint32_t lastSeen = 0;
    uint32_t barrierCount = 0;
};

struct Capture
{
    reshade::api::resource res = { 0 };
    reshade::api::resource_desc desc;
    Role role = Role::Unknown;
    bool inFrameBarrier = false; // true = copy in on_barrier; false = copy in on_render_technique
    bool msaa = false;
    bool needCsUnpack = false;   // true for R16_UINT x4

    // Self-owned GPU resources
    reshade::api::resource msaaCopy = { 0 };      // 4x MSAA staging copy (default heap)
    reshade::api::resource_view msaaSrv = { 0 };  // SRV for Texture2DMS<uint>
    reshade::api::resource resolveTex = { 0 };    // 1x default heap (resolve dest or CS UAV)
    reshade::api::resource_view uavView = { 0 };  // UAV for CS unpack
    uint32_t dumpLayers = 1;                      // 1 for normal 2D, 4 for 2x2 interleaved arr=4
    reshade::api::resource readback[4] = {};      // 1x readback heap per dumped slice

    bool ready = false;
    bool failed = false;
    uint32_t slot = 0;
    uint32_t lastStagedPresent = 0;
    bool hasStaged = false;       // msaaCopy has fresh frame data waiting for end-of-frame unpack/resolve
    uint32_t copiedPresent = 0;
    uint32_t copiedFrame = 0;
    bool readyToMap = false;      // readback has fresh data waiting >=3 presents to map
    uint32_t dumpPitch = 0;
    uint32_t dumpFrame = 0;
    uint32_t dumpPresent = 0;
    uint64_t dumpEpochMs = 0;
    uint32_t barrierHits = 0;
    uint32_t lastBarrierOrder = 0;
    std::string dumpFile;
    std::string rtvSig;
};

// Compute shader resources for unpacking 960x544 R16_UINT 4x MSAA -> 1x R16_UINT
struct UnpackCs
{
    bool attempted = false;
    bool ok = false;
    reshade::api::pipeline_layout layout = { 0 };
    reshade::api::pipeline pipe = { 0 };
};

static std::recursive_mutex g_mutex;
static std::unordered_map<uint64_t, Track> g_track;
static std::vector<Capture> g_caps;
static std::unordered_map<uint64_t, size_t> g_resToIdx;
static std::unordered_set<uint64_t> g_failedRes;
static uint32_t g_nextSlot = 0;
static bool g_techEnabled = false;
static uint32_t g_resLog = 0;
static UnpackCs g_cs;

static uint64_t epoch_ms()
{
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER ui;
    ui.LowPart = ft.dwLowDateTime;
    ui.HighPart = ft.dwHighDateTime;
    return (ui.QuadPart - 116444736000000000ULL) / 10000ULL;
}

static bool init_unpack_cs(reshade::api::device *dev)
{
    if (g_cs.attempted) return g_cs.ok;
    g_cs.attempted = true;

    HMODULE comp = LoadLibraryA("d3dcompiler_47.dll");
    if (!comp)
    {
        logf("CS: failed to load d3dcompiler_47.dll");
        return false;
    }
    auto pCompile = reinterpret_cast<PFN_D3DCompile>(GetProcAddress(comp, "D3DCompile"));
    if (!pCompile)
    {
        logf("CS: D3DCompile not found");
        return false;
    }

    static const char *kHlsl =
        "Texture2DMS<uint> src : register(t0);\n"
        "RWTexture2D<uint> dst : register(u0);\n"
        "[numthreads(8, 8, 1)]\n"
        "void main(uint3 id : SV_DispatchThreadID)\n"
        "{\n"
        "    uint w, h, s;\n"
        "    src.GetDimensions(w, h, s);\n"
        "    if (id.x < w && id.y < h)\n"
        "        dst[id.xy] = src.Load(int2(id.xy), 0);\n"
        "}\n";

    ID3DBlobMinimal *code = nullptr;
    ID3DBlobMinimal *err = nullptr;
    HRESULT hr = pCompile(kHlsl, strlen(kHlsl), "unpack_r16u.hlsl", nullptr, nullptr,
                          "main", "cs_5_0", 0, 0, &code, &err);
    if (FAILED(hr) || !code)
    {
        const char *msg = err ? (const char *)err->lpVtbl->GetBufferPointer(err) : "unknown";
        logf("CS: D3DCompile failed hr=0x%08x msg=%s", (unsigned)hr, msg ? msg : "");
        if (err) err->lpVtbl->Release(err);
        if (code) code->lpVtbl->Release(code);
        return false;
    }
    if (err) err->lpVtbl->Release(err);

    reshade::api::descriptor_range r0 = {};
    r0.binding = 0;
    r0.dx_register_index = 0;
    r0.dx_register_space = 0;
    r0.count = 1;
    r0.visibility = reshade::api::shader_stage::compute;
    r0.array_size = 1;
    r0.type = reshade::api::descriptor_type::shader_resource_view;

    reshade::api::descriptor_range r1 = {};
    r1.binding = 1;
    r1.dx_register_index = 0;
    r1.dx_register_space = 0;
    r1.count = 1;
    r1.visibility = reshade::api::shader_stage::compute;
    r1.array_size = 1;
    r1.type = reshade::api::descriptor_type::unordered_access_view;

    reshade::api::pipeline_layout_param params[2];
    params[0] = reshade::api::pipeline_layout_param(r0);
    params[1] = reshade::api::pipeline_layout_param(r1);

    if (!dev->create_pipeline_layout(2, params, &g_cs.layout) || !g_cs.layout.handle)
    {
        logf("CS: create_pipeline_layout failed");
        code->lpVtbl->Release(code);
        return false;
    }

    reshade::api::shader_desc cs_desc = {};
    cs_desc.code = code->lpVtbl->GetBufferPointer(code);
    cs_desc.code_size = code->lpVtbl->GetBufferSize(code);
    cs_desc.entry_point = "main";

    reshade::api::pipeline_subobject sub = {};
    sub.type = reshade::api::pipeline_subobject_type::compute_shader;
    sub.count = 1;
    sub.data = &cs_desc;

    bool ok = dev->create_pipeline(g_cs.layout, 1, &sub, &g_cs.pipe);
    code->lpVtbl->Release(code);
    if (!ok || !g_cs.pipe.handle)
    {
        logf("CS: create_pipeline failed");
        dev->destroy_pipeline_layout(g_cs.layout);
        g_cs.layout = { 0 };
        return false;
    }
    g_cs.ok = true;
    logf("CS: unpack_r16u pipeline ready");
    return true;
}

static Role classify_resource(const reshade::api::resource_desc &d, bool &inFrameBarrier, bool &needCsUnpack)
{
    inFrameBarrier = false;
    needCsUnpack = false;
    if (d.type != reshade::api::resource_type::texture_2d) return Role::Unknown;
    const uint32_t w = d.texture.width;
    const uint32_t h = d.texture.height;
    const auto f = d.texture.format;
    const uint16_t s = d.texture.samples;
    const uint16_t mip = d.texture.levels;
    const uint16_t arr = d.texture.depth_or_layers;

    // 1. Primary FloatZ linear depth pyramid anchor (e.g. 1920x1088 mip=11 or 2288x960 mip=12)
    if (f == reshade::api::format::r16_float && s == 1 && mip >= 10 && arr == 1 &&
        w >= 960 && w <= 4096 && h >= 540 && h <= 2304 && w > h)
    {
        if (g_fullW != w || g_fullH != h)
        {
            g_fullW = w;
            g_fullH = h;
            logf("anchor full-res FloatZ = %ux%u (half=%ux%u)", g_fullW, g_fullH, g_fullW / 2, g_fullH / 2);
        }
        inFrameBarrier = false;
        return Role::FloatZ1920;
    }

    if (is_full_res(w, h))
    {
        // Full-res SpotVis shadow mask (arr=8)
        if (f == reshade::api::format::r8_unorm && s == 1 && mip == 1 && arr == 8)
        {
            inFrameBarrier = true;
            return Role::ShadowSpotArr8;
        }
        // Full-res VRS resolved SceneColor
        if (f == reshade::api::format::r11g11b10_float && s == 1 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::Scene1920;
        }
        // Full-res resolved velocity
        if (f == reshade::api::format::r16g16_float && s == 1 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::Velocity1920;
        }
    }

    if (is_half_res(w, h))
    {
        // Visibility PrePass Geometry Normal (4x MSAA R16_UINT -> CS unpack sample 0)
        if (f == reshade::api::format::r16_uint && s == 4 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            needCsUnpack = true;
            return Role::GeomNormalX4;
        }
        // cs_gtao Bent Normal (hi16) + GTAO (lo8), 1-sample 2x2 interleaved array=4
        if (f == reshade::api::format::r32_uint && s == 1 && mip == 1 && arr == 4)
        {
            inFrameBarrier = true;
            return Role::GtaoBentArr4;
        }
        // cs_sunvis / fog 2x2 interleaved array=4 (R11G11B10_FLOAT)
        if (f == reshade::api::format::r11g11b10_float && s == 1 && mip == 1 && arr == 4)
        {
            inFrameBarrier = true;
            return Role::SunVisArr4;
        }
        // Normal pyramid (cs_diffuse_downsample_interior_init)
        if (f == reshade::api::format::r8g8_snorm && s == 1 && mip >= 4 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::NormalPyr;
        }
        // 4x MSAA R11G11B10 targets (MAT_RT0, MAT_RT1, SCENE_X4)
        if (f == reshade::api::format::r11g11b10_float && s == 4 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::ColorX4;
        }
        // SSS Albedo (sqrt(albedo) + mask), 1-sample 2x2 interleaved array=4
        if (f == reshade::api::format::r8g8b8a8_unorm && s == 1 && mip == 1 && arr == 4)
        {
            inFrameBarrier = true;
            return Role::SssAlbedoArr4;
        }
        // SSS Profile / radius, 1-sample 2x2 interleaved array=4
        if (f == reshade::api::format::r8g8_unorm && s == 1 && mip == 1 && arr == 4)
        {
            inFrameBarrier = true;
            return Role::SssProfileArr4;
        }
        // Packed depth/vel R32_FLOAT (end-of-frame persistent backup)
        if (f == reshade::api::format::r32_float && s == 1 && mip == 1 && arr == 1)
        {
            inFrameBarrier = false;
            return Role::DepthPacked960;
        }
    }
    return Role::Unknown;
}

static void destroy_capture_gpu(reshade::api::device *dev, Capture &c)
{
    if (!dev) return;
    if (c.msaaSrv.handle) { dev->destroy_resource_view(c.msaaSrv); c.msaaSrv = { 0 }; }
    if (c.uavView.handle) { dev->destroy_resource_view(c.uavView); c.uavView = { 0 }; }
    if (c.msaaCopy.handle) { dev->destroy_resource(c.msaaCopy); c.msaaCopy = { 0 }; }
    if (c.resolveTex.handle) { dev->destroy_resource(c.resolveTex); c.resolveTex = { 0 }; }
    for (int i = 0; i < 4; ++i)
    {
        if (c.readback[i].handle) { dev->destroy_resource(c.readback[i]); c.readback[i] = { 0 }; }
    }
    c.ready = false;
}

static Capture *ensure_capture(reshade::api::device *dev, reshade::api::resource res, const reshade::api::resource_desc &desc)
{
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    auto it = g_resToIdx.find(res.handle);
    if (it != g_resToIdx.end())
        return &g_caps[it->second];
    if (g_failedRes.find(res.handle) != g_failedRes.end())
        return nullptr;

    bool inFrame = false, needCs = false;
    Role role = classify_resource(desc, inFrame, needCs);
    if (role == Role::Unknown) return nullptr;

    // Limit active captures safely
    size_t liveCount = 0;
    for (const auto &x : g_caps) if (x.ready) ++liveCount;
    if (liveCount >= 64) return nullptr;

    Capture c;
    c.res = res;
    c.desc = desc;
    c.role = role;
    c.inFrameBarrier = inFrame;
    c.msaa = desc.texture.samples > 1;
    c.needCsUnpack = needCs;
    c.dumpLayers = (!c.msaa && desc.texture.depth_or_layers == 4) ? 4 : 1;
    c.slot = g_nextSlot++;

    // Readback textures: 1 per dumped layer (4 layers for 2x2 interleaved arrays)
    reshade::api::resource_desc rd(desc.texture.width, desc.texture.height, 1, 1,
                                   desc.texture.format, 1,
                                   reshade::api::memory_heap::readback,
                                   reshade::api::resource_usage::copy_dest);
    for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
    {
        if (!dev->create_resource(rd, nullptr, reshade::api::resource_usage::copy_dest, &c.readback[sl]) || !c.readback[sl].handle)
        {
            logf("ERR readback[%u] create role=%s slot=%u %ux%u fmt=%u", sl, role_name(role), c.slot,
                 desc.texture.width, desc.texture.height, (unsigned)desc.texture.format);
            destroy_capture_gpu(dev, c);
            return nullptr;
        }
    }

    if (c.msaa)
    {
        // D3D12 requires D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET (render_target usage)
        // on any committed multisampled Texture2D (samples > 1).
        auto msUsage = reshade::api::resource_usage::render_target |
                       reshade::api::resource_usage::copy_dest |
                       (c.needCsUnpack ? reshade::api::resource_usage::shader_resource
                                       : reshade::api::resource_usage::resolve_source);
        reshade::api::resource_desc md(desc.texture.width, desc.texture.height, 1, 1,
                                       desc.texture.format, desc.texture.samples,
                                       reshade::api::memory_heap::default_, msUsage);
        if (!dev->create_resource(md, nullptr, reshade::api::resource_usage::copy_dest, &c.msaaCopy) || !c.msaaCopy.handle)
        {
            logf("ERR msaaCopy create role=%s slot=%u fmt=%u s=%u", role_name(role), c.slot,
                 (unsigned)desc.texture.format, desc.texture.samples);
            g_failedRes.insert(res.handle);
            destroy_capture_gpu(dev, c);
            return nullptr;
        }

        // Self-owned 1x intermediate texture (resolve_dest for color, unordered_access for CS unpack)
        auto rUsage = c.needCsUnpack
            ? (reshade::api::resource_usage::unordered_access | reshade::api::resource_usage::copy_source)
            : (reshade::api::resource_usage::resolve_dest | reshade::api::resource_usage::render_target | reshade::api::resource_usage::copy_source);
        auto rInit = c.needCsUnpack ? reshade::api::resource_usage::unordered_access : reshade::api::resource_usage::resolve_dest;
        reshade::api::resource_desc rtd(desc.texture.width, desc.texture.height, 1, 1,
                                        desc.texture.format, 1,
                                        reshade::api::memory_heap::default_, rUsage);
        if (!dev->create_resource(rtd, nullptr, rInit, &c.resolveTex) || !c.resolveTex.handle)
        {
            logf("ERR resolveTex create role=%s slot=%u", role_name(role), c.slot);
            g_failedRes.insert(res.handle);
            destroy_capture_gpu(dev, c);
            return nullptr;
        }

        if (c.needCsUnpack)
        {
            reshade::api::resource_view_desc srvd(reshade::api::resource_view_type::texture_2d_multisample,
                                                  desc.texture.format, 0, 1, 0, 1);
            if (!dev->create_resource_view(c.msaaCopy, reshade::api::resource_usage::shader_resource, srvd, &c.msaaSrv) || !c.msaaSrv.handle)
            {
                logf("ERR msaaSrv create role=%s slot=%u", role_name(role), c.slot);
                g_failedRes.insert(res.handle);
                destroy_capture_gpu(dev, c);
                return nullptr;
            }
            reshade::api::resource_view_desc uavd(reshade::api::resource_view_type::texture_2d,
                                                  desc.texture.format, 0, 1, 0, 1);
            if (!dev->create_resource_view(c.resolveTex, reshade::api::resource_usage::unordered_access, uavd, &c.uavView) || !c.uavView.handle)
            {
                logf("ERR uavView create role=%s slot=%u", role_name(role), c.slot);
                g_failedRes.insert(res.handle);
                destroy_capture_gpu(dev, c);
                return nullptr;
            }
        }
    }

    c.ready = true;
    size_t idx = g_caps.size();
    // Reuse a dead slot in g_caps if available so vector stays compact
    for (size_t i = 0; i < g_caps.size(); ++i)
    {
        if (!g_caps[i].ready && g_caps[i].res.handle == 0)
        {
            idx = i;
            g_caps[i] = std::move(c);
            g_resToIdx[res.handle] = idx;
            logf("capture slot=%u role=%s res=%llu %ux%u fmt=%u s=%u mip=%u arr=%u inFrame=%d",
                 g_caps[idx].slot, role_name(g_caps[idx].role), (unsigned long long)res.handle,
                 desc.texture.width, desc.texture.height, (unsigned)desc.texture.format,
                 desc.texture.samples, desc.texture.levels, desc.texture.depth_or_layers,
                 g_caps[idx].inFrameBarrier ? 1 : 0);
            return &g_caps[idx];
        }
    }
    g_caps.push_back(std::move(c));
    g_resToIdx[res.handle] = idx;
    logf("capture slot=%u role=%s res=%llu %ux%u fmt=%u s=%u mip=%u arr=%u inFrame=%d",
         g_caps[idx].slot, role_name(g_caps[idx].role), (unsigned long long)res.handle,
         desc.texture.width, desc.texture.height, (unsigned)desc.texture.format,
         desc.texture.samples, desc.texture.levels, desc.texture.depth_or_layers,
         g_caps[idx].inFrameBarrier ? 1 : 0);
    return &g_caps[idx];
}

static void on_init_resource(reshade::api::device *dev, const reshade::api::resource_desc &desc,
                             const reshade::api::subresource_data *, reshade::api::resource_usage initial_state,
                             reshade::api::resource res)
{
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    g_track[res.handle] = { initial_state, true, g_present, 0 };
    if (desc.type == reshade::api::resource_type::texture_2d &&
        (is_half_res(desc.texture.width, desc.texture.height) ||
         is_full_res(desc.texture.width, desc.texture.height)) &&
        g_resLog < 400)
    {
        ++g_resLog;
        logf("resScene res=%llu %ux%u fmt=%u s=%u mip=%u arr=%u init=0x%x",
             (unsigned long long)res.handle, desc.texture.width, desc.texture.height,
             (unsigned)desc.texture.format, desc.texture.samples,
             desc.texture.levels, desc.texture.depth_or_layers, (unsigned)initial_state);
    }
    if (dev)
        ensure_capture(dev, res, desc);
}

static void on_destroy_resource(reshade::api::device *dev, reshade::api::resource res)
{
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    g_track.erase(res.handle);
    g_failedRes.erase(res.handle);
    auto it = g_resToIdx.find(res.handle);
    if (it != g_resToIdx.end())
    {
        Capture &c = g_caps[it->second];
        destroy_capture_gpu(dev, c);
        c.res = { 0 };
        c.failed = false;
        c.hasStaged = false;
        c.readyToMap = false;
        g_resToIdx.erase(it);
    }
}

static void tag_mrt_signature(reshade::api::device *dev, uint32_t count, const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    if (!dev || count == 0) return;
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    reshade::api::resource r[8] = {};
    reshade::api::resource_desc d[8] = {};
    uint32_t validCount = 0;
    for (uint32_t i = 0; i < count && i < 8; ++i)
    {
        if (!rtvs[i].handle) continue;
        r[i] = dev->get_resource_from_view(rtvs[i]);
        if (!r[i].handle) continue;
        d[i] = dev->get_resource_desc(r[i]);
        ++validCount;
        ensure_capture(dev, r[i], d[i]);
    }

    // Dual-MRT Material Pass: RT0 & RT1 are both half-res R11G11B10_FLOAT x4 (no RT2)
    if (count >= 2 && validCount == 2 && r[0].handle && r[1].handle && r[0] != r[1] &&
        is_half_res(d[0].texture.width, d[0].texture.height) &&
        d[0].texture.format == reshade::api::format::r11g11b10_float && d[0].texture.samples == 4 &&
        d[1].texture.width == d[0].texture.width && d[1].texture.height == d[0].texture.height &&
        d[1].texture.format == reshade::api::format::r11g11b10_float && d[1].texture.samples == 4)
    {
        auto it0 = g_resToIdx.find(r[0].handle);
        auto it1 = g_resToIdx.find(r[1].handle);
        if (it0 != g_resToIdx.end() && g_caps[it0->second].role != Role::MatRt0)
        {
            g_caps[it0->second].role = Role::MatRt0;
            g_caps[it0->second].rtvSig = "dual_mrt_rt0";
            logf("role-tag slot=%u res=%llu -> MAT_RT0", g_caps[it0->second].slot, (unsigned long long)r[0].handle);
        }
        if (it1 != g_resToIdx.end() && g_caps[it1->second].role != Role::MatRt1)
        {
            g_caps[it1->second].role = Role::MatRt1;
            g_caps[it1->second].rtvSig = "dual_mrt_rt1";
            logf("role-tag slot=%u res=%llu -> MAT_RT1", g_caps[it1->second].slot, (unsigned long long)r[1].handle);
        }
    }
    // Single-MRT half-res R11G11B10 x4 (SceneColor / Combine target)
    else if (validCount == 1 && r[0].handle &&
             is_half_res(d[0].texture.width, d[0].texture.height) &&
             d[0].texture.format == reshade::api::format::r11g11b10_float && d[0].texture.samples == 4)
    {
        auto it0 = g_resToIdx.find(r[0].handle);
        if (it0 != g_resToIdx.end() && g_caps[it0->second].role == Role::ColorX4)
        {
            g_caps[it0->second].role = Role::SceneX4;
            g_caps[it0->second].rtvSig = "single_rt0";
            logf("role-tag slot=%u res=%llu -> SCENE_X4", g_caps[it0->second].slot, (unsigned long long)r[0].handle);
        }
    }
    // Geometry PrePass: RT0=R32_UINT x4, RT1=R16_UINT x4
    else if (count >= 2 && r[0].handle && r[1].handle &&
             d[0].texture.format == reshade::api::format::r32_uint &&
             d[1].texture.format == reshade::api::format::r16_uint && d[1].texture.samples == 4)
    {
        auto it1 = g_resToIdx.find(r[1].handle);
        if (it1 != g_resToIdx.end() && g_caps[it1->second].rtvSig.empty())
        {
            g_caps[it1->second].rtvSig = "vis_prepass_rt1";
            logf("role-tag slot=%u res=%llu -> GEOM_NORMAL_X4 (confirmed RT1)",
                 g_caps[it1->second].slot, (unsigned long long)r[1].handle);
        }
    }
    (void)dsv;
}

static void on_bind_rt(reshade::api::command_list *cmd_list, uint32_t count,
                       const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    auto dev = cmd_list ? cmd_list->get_device() : nullptr;
    if (dev) tag_mrt_signature(dev, count, rtvs, dsv);
}

static bool on_render_pass(reshade::api::command_list *cmd_list, uint32_t count,
                           const reshade::api::render_pass_render_target_desc *rts,
                           const reshade::api::render_pass_depth_stencil_desc *ds,
                           reshade::api::render_pass_flags)
{
    auto dev = cmd_list ? cmd_list->get_device() : nullptr;
    if (!dev || !rts || count == 0) return false;
    reshade::api::resource_view views[8] = {};
    uint32_t n = count < 8 ? count : 8;
    for (uint32_t i = 0; i < n; ++i) views[i] = rts[i].view;
    tag_mrt_signature(dev, n, views, ds ? ds->view : reshade::api::resource_view{ 0 });
    return false;
}

static void on_barrier(reshade::api::command_list *cl, uint32_t count,
                       const reshade::api::resource *res,
                       const reshade::api::resource_usage *old_states,
                       const reshade::api::resource_usage *new_states)
{
    if (!cl || !res || !old_states || !new_states) return;
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    for (uint32_t i = 0; i < count; ++i)
    {
        auto old_s = old_states[i];
        auto new_s = new_states[i];
        auto &tr = g_track[res[i].handle];
        tr.state = new_s;
        tr.known = true;
        tr.lastSeen = g_present;
        ++tr.barrierCount;

        auto cit = g_resToIdx.find(res[i].handle);
        if (cit == g_resToIdx.end()) continue;
        Capture &c = g_caps[cit->second];
        if (!c.ready || c.failed || !c.inFrameBarrier) continue;

        // Only capture ColorX4 once it has been identified as MAT_RT0/MAT_RT1/SCENE_X4
        // (avoids unnecessary copies of unused scratch color buffers).
        if (c.role == Role::ColorX4) continue;

        // Safe write-to-read transition check (called AFTER game's ResourceBarrier):
        // old_state had render_target or unordered_access; new_state is pure shader_resource.
        constexpr auto kWriters = reshade::api::resource_usage::render_target |
                                  reshade::api::resource_usage::unordered_access;
        constexpr auto kReaders = reshade::api::resource_usage::shader_resource_pixel |
                                  reshade::api::resource_usage::shader_resource_non_pixel;
        constexpr auto kBad = reshade::api::resource_usage::render_target |
                              reshade::api::resource_usage::unordered_access |
                              reshade::api::resource_usage::depth_stencil_write |
                              reshade::api::resource_usage::general;
        if (old_s == new_s || old_s == reshade::api::resource_usage::undefined ||
            new_s == reshade::api::resource_usage::undefined)
            continue;
        if ((old_s & kWriters) == 0) continue;
        if ((new_s & kReaders) == 0) continue;
        if ((new_s & kBad) != 0) continue;

        ++c.barrierHits;
        c.lastBarrierOrder = ++g_barrierOrder;

        // Rate-limit captures and never overwrite an unmapped readback buffer.
        if (c.readyToMap || c.hasStaged) continue;
        if (g_present < 30 || (g_present - c.lastStagedPresent) < kCaptureInterval) continue;

        // Pure copy inside the game command list (zero PSO/root-sig mutation, legal on graphics & compute).
        cl->barrier(c.res, new_s, reshade::api::resource_usage::copy_source);
        if (c.msaa)
        {
            if (c.msaaCopy.handle)
            {
                cl->copy_resource(c.res, c.msaaCopy);
                c.hasStaged = true;
            }
        }
        else
        {
            const uint32_t mipCount = c.desc.texture.levels > 0 ? c.desc.texture.levels : 1;
            for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
            {
                if (c.readback[sl].handle)
                    cl->copy_texture_region(c.res, sl * mipCount, nullptr, c.readback[sl], 0, nullptr);
            }
            c.copiedPresent = g_present;
            c.copiedFrame = g_frame;
            c.readyToMap = true;
        }
        cl->barrier(c.res, reshade::api::resource_usage::copy_source, new_s);
        c.lastStagedPresent = g_present;
    }
}

static void on_render_technique(reshade::api::effect_runtime *, reshade::api::effect_technique,
                                reshade::api::command_list *cl, reshade::api::resource_view,
                                reshade::api::resource_view)
{
    if (!cl) return;
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    ++g_frame;
    auto dev = cl->get_device();
    if (!dev) return;

    int processed = 0;
    for (auto &c : g_caps)
    {
        if (!c.ready || c.failed) continue;

        // 1. Unpack/resolve staged 4x MSAA copies captured in-frame during on_barrier.
        if (c.msaa && c.hasStaged && !c.readyToMap)
        {
            if (c.needCsUnpack)
            {
                if (!init_unpack_cs(dev))
                {
                    c.hasStaged = false;
                    continue;
                }
                cl->barrier(c.msaaCopy, reshade::api::resource_usage::copy_dest,
                            reshade::api::resource_usage::shader_resource_non_pixel);
                cl->bind_pipeline(reshade::api::pipeline_stage::compute_shader, g_cs.pipe);

                reshade::api::descriptor_table_update u0 = {};
                u0.binding = 0;
                u0.count = 1;
                u0.type = reshade::api::descriptor_type::shader_resource_view;
                u0.descriptors = &c.msaaSrv;
                cl->push_descriptors(reshade::api::shader_stage::compute, g_cs.layout, 0, u0);

                reshade::api::descriptor_table_update u1 = {};
                u1.binding = 1;
                u1.count = 1;
                u1.type = reshade::api::descriptor_type::unordered_access_view;
                u1.descriptors = &c.uavView;
                cl->push_descriptors(reshade::api::shader_stage::compute, g_cs.layout, 1, u1);

                cl->dispatch((c.desc.texture.width + 7) / 8, (c.desc.texture.height + 7) / 8, 1);

                cl->barrier(c.msaaCopy, reshade::api::resource_usage::shader_resource_non_pixel,
                            reshade::api::resource_usage::copy_dest);
                cl->barrier(c.resolveTex, reshade::api::resource_usage::unordered_access,
                            reshade::api::resource_usage::copy_source);
                cl->copy_texture_region(c.resolveTex, 0, nullptr, c.readback[0], 0, nullptr);
                cl->barrier(c.resolveTex, reshade::api::resource_usage::copy_source,
                            reshade::api::resource_usage::unordered_access);

                c.hasStaged = false;
                c.copiedPresent = g_present;
                c.copiedFrame = g_frame;
                c.readyToMap = true;
                ++processed;
            }
            else if (c.desc.texture.format == reshade::api::format::r11g11b10_float)
            {
                cl->barrier(c.msaaCopy, reshade::api::resource_usage::copy_dest,
                            reshade::api::resource_usage::resolve_source);
                cl->resolve_texture_region(c.msaaCopy, 0, nullptr, c.resolveTex, 0, 0, 0, 0,
                                           c.desc.texture.format);
                cl->barrier(c.msaaCopy, reshade::api::resource_usage::resolve_source,
                            reshade::api::resource_usage::copy_dest);
                cl->barrier(c.resolveTex, reshade::api::resource_usage::resolve_dest,
                            reshade::api::resource_usage::copy_source);
                cl->copy_texture_region(c.resolveTex, 0, nullptr, c.readback[0], 0, nullptr);
                cl->barrier(c.resolveTex, reshade::api::resource_usage::copy_source,
                            reshade::api::resource_usage::resolve_dest);

                c.hasStaged = false;
                c.copiedPresent = g_present;
                c.copiedFrame = g_frame;
                c.readyToMap = true;
                ++processed;
            }
            else
            {
                c.hasStaged = false;
            }
            continue;
        }

        // 2. End-of-frame persistent targets (FloatZ1920, DepthPacked960).
        if (!c.inFrameBarrier && !c.readyToMap && g_present >= 30 &&
            (g_present - c.lastStagedPresent) >= kCaptureInterval)
        {
            auto it = g_track.find(c.res.handle);
            if (it == g_track.end() || !it->second.known) continue;
            auto cur = it->second.state;
            if (cur == reshade::api::resource_usage::undefined ||
                (cur & reshade::api::resource_usage::general) != 0)
                continue;
            // Only copy when resource is in a clean readable state at frame end
            constexpr auto kSafeRead = reshade::api::resource_usage::shader_resource_pixel |
                                       reshade::api::resource_usage::shader_resource_non_pixel |
                                       reshade::api::resource_usage::copy_source;
            if ((cur & kSafeRead) == 0) continue;

            cl->barrier(c.res, cur, reshade::api::resource_usage::copy_source);
            cl->copy_texture_region(c.res, 0, nullptr, c.readback[0], 0, nullptr);
            cl->barrier(c.res, reshade::api::resource_usage::copy_source, cur);
            c.lastStagedPresent = g_present;
            c.copiedPresent = g_present;
            c.copiedFrame = g_frame;
            c.readyToMap = true;
            ++processed;
        }
    }
    if ((g_frame % 180) == 1)
        logf("technique frame=%u present=%u caps=%zu processed=%d", g_frame, g_present, g_caps.size(), processed);
}

static void write_manifest()
{
    char tmpPath[MAX_PATH];
    char finalPath[MAX_PATH];
    sprintf_s(tmpPath, "%s\\manifest.json.tmp", g_outDir);
    sprintf_s(finalPath, "%s\\manifest.json", g_outDir);

    FILE *f = nullptr;
    if (fopen_s(&f, tmpPath, "wb") != 0 || !f) return;
    fprintf(f, "{\n  \"version\": 3,\n  \"present\": %u,\n  \"frame\": %u,\n  \"full_w\": %u,\n  \"full_h\": %u,\n  \"updated_ms\": %llu,\n  \"slots\": [\n",
            g_present, g_frame, g_fullW, g_fullH, (unsigned long long)epoch_ms());
    bool first = true;
    for (const auto &c : g_caps)
    {
        if (!c.ready || c.dumpFile.empty()) continue;
        if (!first) fprintf(f, ",\n");
        first = false;
        fprintf(f,
                "    {\"slot\": %u, \"role\": \"%s\", \"res\": %llu, \"w\": %u, \"h\": %u, "
                "\"fmt\": %u, \"samples\": %u, \"levels\": %u, \"layers\": %u, \"layers_dumped\": %u, \"pitch\": %u, "
                "\"in_frame\": %s, \"frame\": %u, \"present\": %u, \"epoch_ms\": %llu, "
                "\"barrier_hits\": %u, \"barrier_order\": %u, \"rtv_sig\": \"%s\", \"file\": \"%s\"}",
                c.slot, role_name(c.role), (unsigned long long)c.res.handle,
                c.desc.texture.width, c.desc.texture.height, (unsigned)c.desc.texture.format,
                c.desc.texture.samples, c.desc.texture.levels, c.desc.texture.depth_or_layers,
                c.dumpLayers, c.dumpPitch, c.inFrameBarrier ? "true" : "false",
                c.dumpFrame, c.dumpPresent, (unsigned long long)c.dumpEpochMs,
                c.barrierHits, c.lastBarrierOrder, c.rtvSig.c_str(), c.dumpFile.c_str());
    }
    fprintf(f, "\n  ]\n}\n");
    fclose(f);
    MoveFileExA(tmpPath, finalPath, MOVEFILE_REPLACE_EXISTING);
}

static void on_present(reshade::api::command_queue *, reshade::api::swapchain *,
                       const reshade::api::rect *, const reshade::api::rect *,
                       uint32_t, const reshade::api::rect *)
{
    ++g_present;
    g_barrierOrder = 0;
}

static void on_reshade_present(reshade::api::effect_runtime *runtime)
{
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    if (!g_techEnabled)
    {
        auto tech = runtime->find_technique("CodLive.fx", "CodLiveNoop");
        if (tech.handle)
        {
            runtime->set_effects_state(true);
            runtime->set_technique_state(tech, true);
            g_techEnabled = true;
            logf("enabled technique=%llu", (unsigned long long)tech.handle);
        }
    }

    auto dev = runtime->get_device();
    if (!dev) return;

    bool anyDumped = false;
    static uint32_t dumpLogCount = 0;
    for (auto &c : g_caps)
    {
        if (!c.ready || !c.readyToMap || !c.readback[0].handle) continue;
        // Wait at least 3 presents so GPU copy has fully retired.
        if (g_present < c.copiedPresent + 3) continue;

        char fname[128];
        sprintf_s(fname, "slot_%02u_%s_%ux%u_fmt%u.bin",
                  c.slot, role_name(c.role), c.desc.texture.width, c.desc.texture.height,
                  (unsigned)c.desc.texture.format);
        char tmpPath[MAX_PATH];
        char dstPath[MAX_PATH];
        sprintf_s(tmpPath, "%s\\%s.tmp", g_outDir, fname);
        sprintf_s(dstPath, "%s\\%s", g_outDir, fname);

        FILE *f = nullptr;
        if (fopen_s(&f, tmpPath, "wb") == 0 && f)
        {
            bool allOk = true;
            uint32_t pitch0 = 0;
            for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
            {
                reshade::api::subresource_data sd = {};
                if (!c.readback[sl].handle ||
                    !dev->map_texture_region(c.readback[sl], 0, nullptr, reshade::api::map_access::read_only, &sd))
                {
                    allOk = false;
                    break;
                }
                if (sl == 0) pitch0 = sd.row_pitch;
                fwrite(sd.data, 1, (size_t)sd.row_pitch * c.desc.texture.height, f);
                dev->unmap_texture_region(c.readback[sl], 0);
            }
            fclose(f);
            if (allOk && pitch0 > 0)
            {
                MoveFileExA(tmpPath, dstPath, MOVEFILE_REPLACE_EXISTING);
                c.dumpFile = fname;
                c.dumpPitch = pitch0;
                c.dumpFrame = c.copiedFrame;
                c.dumpPresent = c.copiedPresent;
                c.dumpEpochMs = epoch_ms();
                anyDumped = true;
                if (dumpLogCount < 48)
                {
                    ++dumpLogCount;
                    logf("dump slot=%u role=%s %ux%u fmt=%u layers=%u pitch=%u present=%u file=%s",
                         c.slot, role_name(c.role), c.desc.texture.width, c.desc.texture.height,
                         (unsigned)c.desc.texture.format, c.dumpLayers, pitch0, c.copiedPresent, fname);
                }
            }
            else
            {
                DeleteFileA(tmpPath);
            }
        }
        c.readyToMap = false;
    }

    if (anyDumped)
        write_manifest();
}

static void on_reloaded(reshade::api::effect_runtime *runtime)
{
    std::lock_guard<std::recursive_mutex> lock(g_mutex);
    g_techEnabled = false;
    auto tech = runtime->find_technique("CodLive.fx", "CodLiveNoop");
    logf("reloaded technique=%llu", (unsigned long long)tech.handle);
    if (tech.handle)
    {
        runtime->set_effects_state(true);
        runtime->set_technique_state(tech, true);
        g_techEnabled = true;
    }
}

extern "C" __declspec(dllexport) const char *NAME = "COD Live Runtime Buffers v2";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "In-frame barrier + MSAA CS unpack engine buffer capture";
extern "C" __declspec(dllexport) const char *AUTHOR = "COD_Reshade";

extern "C" __declspec(dllexport) BOOL AddonInit(HMODULE self, HMODULE runtime)
{
    char path[MAX_PATH];
    GetModuleFileNameA(nullptr, path, MAX_PATH);
    char *slash = strrchr(path, '\\');
    if (slash) slash[1] = 0;
    strcat_s(path, "cod_live_addon.log");
    g_log = _fsopen(path, "a", _SH_DENYNO);
    init_out_dir();
    CreateDirectoryA(g_outDir, nullptr);
    logf("AddonInit v2.3 (dynamic res + 4-slice 2x2 arr + in-frame barrier + CS unpack) out=%s", g_outDir);
    if (!reshade::register_addon(self, runtime)) return FALSE;
    reshade::register_event<reshade::addon_event::init_resource>(on_init_resource);
    reshade::register_event<reshade::addon_event::destroy_resource>(on_destroy_resource);
    reshade::register_event<reshade::addon_event::barrier>(on_barrier);
    reshade::register_event<reshade::addon_event::bind_render_targets_and_depth_stencil>(on_bind_rt);
    reshade::register_event<reshade::addon_event::begin_render_pass>(on_render_pass);
    reshade::register_event<reshade::addon_event::present>(on_present);
    reshade::register_event<reshade::addon_event::reshade_present>(on_reshade_present);
    reshade::register_event<reshade::addon_event::reshade_reloaded_effects>(on_reloaded);
    reshade::register_event<reshade::addon_event::reshade_render_technique>(on_render_technique);
    return TRUE;
}

extern "C" __declspec(dllexport) void AddonUninit(HMODULE self, HMODULE runtime)
{
    logf("AddonUninit v2");
    reshade::unregister_addon(self, runtime);
    if (g_log) { fclose(g_log); g_log = nullptr; }
}
