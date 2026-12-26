// DfLive.addon64 v1.0 - Delta Force (UE4 Deferred) Real-Time GBuffer & Perf Diagnostic Addon
// Empirically verified on wegame_2026.12.23_20.31.44_frame27288.rdc & DF-Wen4.rdc via Bread AI + DXIL:
//   - BasePass 7-MRT + DSV signature dynamically anchors (g_fullW, g_fullH) across native & DLSS scaling
//   - RT0 RGBA16F (SCENE_COLOR), RT1 R10G10B10A2 (GBUFFER_A Oct10), RT2 RGBA8_TYPELESS (GBUFFER_B),
//     RT3 RGBA8_TYPELESS (GBUFFER_C), RT4 RGBA16_UNORM (VELOCITY_BASE), RT5 BGRA8 (GBUFFER_D), RT6 BGRA8 (GBUFFER_E)
//   - Post-BasePass: HZB (R16F mip>=9), SSAO (R8 UAV->SRV), SHADOW_MASK (BGRA8 1-RTV+DSV),
//     SSR (RGBA16F 1-RTV no-DSV), SEP_TRANS (RGBA16F 1-RTV+DSV), VELOCITY_COMB (R16G16F output res)
//   - Zero-stutter architecture inherited from CodLive v3.3:
//     shared_mutex fast-path, 13-role round-robin scheduler (1 role / 4 frames), TYPELESS->typed readback
//     mapping, 2x strided point downsampling on map, async writer thread, zero D32S8/R16 depth copy.

#include <windows.h>
#include <process.h>
#include <share.h>
#include <reshade.hpp>
#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <deque>
#include <mutex>
#include <shared_mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#include <algorithm>

static FILE *g_log = nullptr;
static std::mutex g_logMutex;
static char g_outDir[MAX_PATH] = {};

static std::atomic<uint32_t> g_present{ 0 };
static std::atomic<uint32_t> g_frame{ 0 };
static std::atomic<uint32_t> g_barrierOrder{ 0 };
static std::atomic<uint32_t> g_frameStageBudget{ 0 };
static std::atomic<uint32_t> g_targetRole{ 0 };
static std::atomic<bool> g_seenBasePassThisFrame{ false };
static uint32_t g_lastPerfWritePresent = 0;

// Dynamic internal render resolution (anchored by BasePass 7-MRT) & swapchain output resolution
static uint32_t g_fullW = 0;
static uint32_t g_fullH = 0;
static uint32_t g_outW = 0;
static uint32_t g_outH = 0;

// Primary BasePass RT0 handle (distinguishes main opaque BasePass from later water 7-MRT pass EID 9996)
static uint64_t g_primarySceneColor0 = 0;

// Staggered capture throttling: 1 target role per 4 presents, max 2 copies/burst
static constexpr uint32_t kStageEveryNFrames = 4;
static constexpr uint32_t kMaxCopiesPerBurst = 2;
static constexpr uint32_t kMaxMapsPerPresent = 2;
static constexpr uint32_t kSlotMinInterval = 16;
static constexpr uint32_t kPerfWriteInterval = 45;

enum class PhaseTag : uint32_t { Other = 0, Shadow, Prepass, BasePass, Lighting, Trans };
static std::atomic<uint32_t> g_curPhase{ 0 };
static std::atomic<bool> g_sampleDraws{ false };

static std::atomic<uint32_t> g_cntDraw{ 0 };
static std::atomic<uint32_t> g_cntDrawIndexed{ 0 };
static std::atomic<uint32_t> g_cntDispatch{ 0 };
static std::atomic<uint32_t> g_cntIndirect{ 0 };
static std::atomic<uint32_t> g_cntShadowDraws{ 0 };
static std::atomic<uint32_t> g_cntPrepassDraws{ 0 };
static std::atomic<uint32_t> g_cntBasePassDraws{ 0 };
static std::atomic<uint32_t> g_cntLightingDraws{ 0 };
static std::atomic<uint32_t> g_cntTransDraws{ 0 };

static uint32_t g_lastDraw = 0;
static uint32_t g_lastDrawIndexed = 0;
static uint32_t g_lastDispatch = 0;
static uint32_t g_lastIndirect = 0;
static uint32_t g_lastShadowDraws = 0;
static uint32_t g_lastPrepassDraws = 0;
static uint32_t g_lastBasePassDraws = 0;
static uint32_t g_lastLightingDraws = 0;
static uint32_t g_lastTransDraws = 0;

static uint64_t g_qpcFreq = 0;
static uint64_t g_lastPresentQpc = 0;
static double g_lastFrameMs = 0.0;
static double g_emaFrameMs = 0.0;

// Async background writer thread state
struct WriteJob
{
    std::string tmpPath;
    std::string dstPath;
    std::vector<uint8_t> bytes;
};

static std::mutex g_writeMutex;
static std::condition_variable g_writeCv;
static std::deque<WriteJob> g_writeQueue;
static bool g_writeStop = false;
static HANDLE g_writeThread = nullptr;

static unsigned __stdcall writer_thread_proc(void *)
{
    for (;;)
    {
        WriteJob job;
        {
            std::unique_lock<std::mutex> lk(g_writeMutex);
            g_writeCv.wait(lk, []() { return g_writeStop || !g_writeQueue.empty(); });
            if (g_writeStop && g_writeQueue.empty())
                return 0;
            job = std::move(g_writeQueue.front());
            g_writeQueue.pop_front();
        }
        FILE *f = nullptr;
        if (fopen_s(&f, job.tmpPath.c_str(), "wb") == 0 && f)
        {
            if (!job.bytes.empty())
                fwrite(job.bytes.data(), 1, job.bytes.size(), f);
            fclose(f);
            MoveFileExA(job.tmpPath.c_str(), job.dstPath.c_str(),
                        MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
        }
    }
}

static void ensure_writer_thread()
{
    if (g_writeThread) return;
    g_writeStop = false;
    uintptr_t h = _beginthreadex(nullptr, 0, writer_thread_proc, nullptr, 0, nullptr);
    if (h) g_writeThread = reinterpret_cast<HANDLE>(h);
}

static void enqueue_write(const std::string &tmpPath, const std::string &dstPath, std::vector<uint8_t> &&bytes)
{
    ensure_writer_thread();
    if (!g_writeThread)
    {
        FILE *f = nullptr;
        if (fopen_s(&f, tmpPath.c_str(), "wb") == 0 && f)
        {
            if (!bytes.empty()) fwrite(bytes.data(), 1, bytes.size(), f);
            fclose(f);
            MoveFileExA(tmpPath.c_str(), dstPath.c_str(), MOVEFILE_REPLACE_EXISTING);
        }
        return;
    }
    {
        std::lock_guard<std::mutex> lk(g_writeMutex);
        for (auto &q : g_writeQueue)
        {
            if (q.dstPath == dstPath)
            {
                q.bytes = std::move(bytes);
                return;
            }
        }
        if (g_writeQueue.size() >= 32)
            g_writeQueue.pop_front();
        WriteJob j;
        j.tmpPath = tmpPath;
        j.dstPath = dstPath;
        j.bytes = std::move(bytes);
        g_writeQueue.push_back(std::move(j));
    }
    g_writeCv.notify_one();
}

static void enqueue_text_file(const char *tmpPath, const char *dstPath, const std::string &text)
{
    std::vector<uint8_t> buf(text.begin(), text.end());
    enqueue_write(tmpPath, dstPath, std::move(buf));
}

static void stop_writer_thread()
{
    if (!g_writeThread) return;
    {
        std::lock_guard<std::mutex> lk(g_writeMutex);
        g_writeStop = true;
    }
    g_writeCv.notify_all();
    WaitForSingleObject(g_writeThread, 3000);
    CloseHandle(g_writeThread);
    g_writeThread = nullptr;
}

static void init_out_dir()
{
    DWORD n = GetEnvironmentVariableA("DF_LIVE_CAPTURE_DIR", g_outDir, MAX_PATH);
    if (n > 0 && n < MAX_PATH) return;
    n = GetEnvironmentVariableA("COD_LIVE_CAPTURE_DIR", g_outDir, MAX_PATH);
    if (n > 0 && n < MAX_PATH) return;
    char profile[MAX_PATH] = {};
    if (GetEnvironmentVariableA("USERPROFILE", profile, MAX_PATH) > 0)
        sprintf_s(g_outDir, "%s\\Desktop\\df_live_capture", profile);
    else
        strcpy_s(g_outDir, "C:\\Users\\Administrator\\Desktop\\df_live_capture");
}

static bool gpu_timing_enabled()
{
    char buf[16] = {};
    DWORD n = GetEnvironmentVariableA("DF_LIVE_GPU_TIMING", buf, sizeof(buf));
    if (n > 0 && buf[0] == '0') return false;
    return true;
}

static void logf(const char *fmt, ...)
{
    std::lock_guard<std::mutex> lk(g_logMutex);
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

enum class UeRole : uint32_t
{
    Unknown = 0,
    HzbDepth,        // R16_FLOAT mip>=9 pow2 (e.g. 2048x512 or 2048x1024)
    SceneColor,      // BasePass RT0 RGBA16F (captured after lighting barrier)
    GBufferA,        // BasePass RT1 R10G10B10A2_UNORM (Oct10 WorldNormal)
    GBufferB,        // BasePass RT2 RGBA8_TYPELESS (Metallic/Specular/Roughness/ShadingModelID)
    GBufferC,        // BasePass RT3 RGBA8_TYPELESS (sRGB BaseColor + MaterialAO)
    VelocityBase,    // BasePass RT4 RGBA16_UNORM (sqrt-NDC dynamic velocity)
    GBufferD,        // BasePass RT5 BGRA8_TYPELESS (CustomData)
    GBufferE,        // BasePass RT6 BGRA8_TYPELESS (Precomputed Shadow / Volume GI)
    Ssao,            // Internal-res R8_UNORM (UAV->SRV SplitBentNormalAOCS)
    ShadowMask,      // Internal-res BGRA8 1-RTV+DSV post-BasePass
    Ssr,             // Internal-res RGBA16F 1-RTV no-DSV post-BasePass
    SepTrans,        // Internal-res RGBA16F 1-RTV+DSV post-BasePass (!= SceneColor0)
    VelocityComb,    // Output-res R16G16_FLOAT (VelocityCombineMain UAV->SRV)
    Candidate2D,     // Tracked lazily until promoted by MRT/RTV signature
};

static constexpr UeRole kCapturedRoles[13] = {
    UeRole::HzbDepth, UeRole::GBufferA, UeRole::GBufferB, UeRole::GBufferC,
    UeRole::GBufferD, UeRole::GBufferE, UeRole::VelocityBase, UeRole::SceneColor,
    UeRole::Ssao, UeRole::ShadowMask, UeRole::Ssr, UeRole::SepTrans, UeRole::VelocityComb
};

static bool is_captured_role(UeRole r)
{
    return (uint32_t)r >= (uint32_t)UeRole::HzbDepth && (uint32_t)r <= (uint32_t)UeRole::VelocityComb;
}

static const char *role_name(UeRole r)
{
    switch (r)
    {
    case UeRole::HzbDepth:     return "HZB_DEPTH";
    case UeRole::SceneColor:   return "SCENE_COLOR";
    case UeRole::GBufferA:     return "GBUFFER_A";
    case UeRole::GBufferB:     return "GBUFFER_B";
    case UeRole::GBufferC:     return "GBUFFER_C";
    case UeRole::VelocityBase: return "VELOCITY_BASE";
    case UeRole::GBufferD:     return "GBUFFER_D";
    case UeRole::GBufferE:     return "GBUFFER_E";
    case UeRole::Ssao:         return "SSAO";
    case UeRole::ShadowMask:   return "SHADOW_MASK";
    case UeRole::Ssr:          return "SSR";
    case UeRole::SepTrans:     return "SEP_TRANS";
    case UeRole::VelocityComb: return "VELOCITY_COMB";
    case UeRole::Candidate2D:  return "CANDIDATE_2D";
    default: return "UNKNOWN";
    }
}

static bool is_pow2(uint32_t v)
{
    return v >= 64 && (v & (v - 1)) == 0;
}

static bool is_rgba8_like(reshade::api::format f)
{
    return f == reshade::api::format::r8g8b8a8_typeless ||
           f == reshade::api::format::r8g8b8a8_unorm ||
           f == reshade::api::format::r8g8b8a8_unorm_srgb;
}

static bool is_bgra8_like(reshade::api::format f)
{
    return f == reshade::api::format::b8g8r8a8_typeless ||
           f == reshade::api::format::b8g8r8a8_unorm ||
           f == reshade::api::format::b8g8r8a8_unorm_srgb;
}

static bool is_r10g10b10a2_like(reshade::api::format f)
{
    return f == reshade::api::format::r10g10b10a2_unorm ||
           f == reshade::api::format::r10g10b10a2_typeless;
}

static bool is_hdr_color_like(reshade::api::format f)
{
    return f == reshade::api::format::r16g16b16a16_float ||
           f == reshade::api::format::r16g16b16a16_typeless ||
           f == reshade::api::format::r11g11b10_float;
}

static bool is_r8_like(reshade::api::format f)
{
    return f == reshade::api::format::r8_unorm ||
           f == reshade::api::format::r8_typeless;
}

// Map DXGI *_TYPELESS formats to canonical typed formats for safe D3D12 readback creation
static reshade::api::format canonical_readback_fmt(reshade::api::format f)
{
    switch (f)
    {
    case reshade::api::format::r8g8b8a8_typeless:     return reshade::api::format::r8g8b8a8_unorm;
    case reshade::api::format::b8g8r8a8_typeless:     return reshade::api::format::b8g8r8a8_unorm;
    case reshade::api::format::r10g10b10a2_typeless:  return reshade::api::format::r10g10b10a2_unorm;
    case reshade::api::format::r16g16b16a16_typeless: return reshade::api::format::r16g16b16a16_float;
    case reshade::api::format::r16g16_typeless:       return reshade::api::format::r16g16_float;
    case reshade::api::format::r16_typeless:          return reshade::api::format::r16_float;
    case reshade::api::format::r8_typeless:           return reshade::api::format::r8_unorm;
    default: return f;
    }
}

static uint32_t fmt_bpp(reshade::api::format f)
{
    switch (canonical_readback_fmt(f))
    {
    case reshade::api::format::r8_unorm:
    case reshade::api::format::r8_snorm:
    case reshade::api::format::r8_uint:
    case reshade::api::format::r8_sint:
    case reshade::api::format::a8_unorm:
        return 1;
    case reshade::api::format::r16_float:
    case reshade::api::format::r16_unorm:
    case reshade::api::format::r16_snorm:
    case reshade::api::format::r16_uint:
    case reshade::api::format::r16_sint:
    case reshade::api::format::d16_unorm:
    case reshade::api::format::r8g8_unorm:
        return 2;
    case reshade::api::format::r32_float:
    case reshade::api::format::r32_uint:
    case reshade::api::format::r11g11b10_float:
    case reshade::api::format::r10g10b10a2_unorm:
    case reshade::api::format::r16g16_float:
    case reshade::api::format::r16g16_unorm:
    case reshade::api::format::r8g8b8a8_unorm:
    case reshade::api::format::r8g8b8a8_unorm_srgb:
    case reshade::api::format::b8g8r8a8_unorm:
    case reshade::api::format::b8g8r8a8_unorm_srgb:
    case reshade::api::format::d32_float:
    case reshade::api::format::d24_unorm_s8_uint:
        return 4;
    case reshade::api::format::r16g16b16a16_float:
    case reshade::api::format::r16g16b16a16_unorm:
    case reshade::api::format::d32_float_s8_uint:
    case reshade::api::format::r32_g8_typeless:
        return 8;
    default:
        return 4;
    }
}

static bool is_depth_fmt(reshade::api::format f)
{
    return f == reshade::api::format::d16_unorm ||
           f == reshade::api::format::d24_unorm_s8_uint ||
           f == reshade::api::format::d32_float ||
           f == reshade::api::format::d32_float_s8_uint ||
           f == reshade::api::format::r16_typeless ||
           f == reshade::api::format::r32_g8_typeless;
}

struct RtInvEntry
{
    uint32_t w = 0, h = 0, d = 1;
    uint16_t arr = 1, mips = 1, samples = 1;
    uint32_t fmt = 0;
    bool is3d = false;
    bool isDepth = false;
    uint64_t bytes = 0;
};

struct Capture
{
    reshade::api::resource res = { 0 };
    reshade::api::resource_desc desc = {};
    reshade::api::format rbFmt = reshade::api::format::unknown;
    UeRole role = UeRole::Unknown;
    bool inFrameBarrier = true;
    bool gpuInitialized = false;

    reshade::api::resource readback = { 0 };

    bool ready = false;
    bool failed = false;
    uint32_t slot = 0;
    uint32_t lastStagedPresent = 0;
    uint32_t copiedPresent = 0;
    uint32_t copiedFrame = 0;
    bool readyToMap = false;

    uint32_t dumpW = 0;
    uint32_t dumpH = 0;
    uint32_t dumpPitch = 0;
    uint32_t dumpFrame = 0;
    uint32_t dumpPresent = 0;
    uint64_t dumpEpochMs = 0;

    std::atomic<uint32_t> lastState{ 0 };
    std::atomic<uint32_t> barrierHits{ 0 };
    std::atomic<uint32_t> lastBarrierOrder{ 0 };
    std::atomic<bool> inFlight{ false };

    std::string dumpFile;
    std::string rtvSig;
};

struct GpuTimer
{
    bool initAttempted = false;
    bool ok = false;
    uint64_t freq = 0;
    reshade::api::query_heap heap = { 0 };
    reshade::api::resource readback = { 0 };
    uint32_t slotIdx = 0;
    bool hasPending[3] = { false, false, false };
    uint32_t writtenPresent[3] = { 0, 0, 0 };
    double lastAddonGpuMs = 0.0;
};

static constexpr size_t kMaxCaps = 192;
static Capture g_caps[kMaxCaps];
static std::atomic<uint32_t> g_capCount{ 0 };

static std::shared_mutex g_rwMutex;
static std::unordered_map<uint64_t, size_t> g_resToIdx;
static std::unordered_map<uint64_t, RtInvEntry> g_rtInv;
static std::unordered_set<uint64_t> g_failedRes;
static std::unordered_map<uint64_t, uint64_t> g_viewToRes;
static std::unordered_set<uint64_t> g_shadowDsvs;
static uint32_t g_nextSlot = 0;
static bool g_techEnabled = false;
static uint32_t g_resLog = 0;
static GpuTimer g_timer;

static uint64_t epoch_ms()
{
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER ui;
    ui.LowPart = ft.dwLowDateTime;
    ui.HighPart = ft.dwHighDateTime;
    return (ui.QuadPart - 116444736000000000ULL) / 10000ULL;
}

static bool try_claim_stage_budget()
{
    uint32_t cur = g_frameStageBudget.load(std::memory_order_relaxed);
    while (cur > 0)
    {
        if (g_frameStageBudget.compare_exchange_weak(cur, cur - 1, std::memory_order_relaxed))
            return true;
    }
    return false;
}

static void init_gpu_timer(reshade::api::device *dev, uint64_t freq)
{
    if (g_timer.initAttempted) return;
    g_timer.initAttempted = true;
    if (!gpu_timing_enabled() || freq == 0) return;
    if (!dev->check_capability(reshade::api::device_caps::copy_query_heap_results)) return;
    if (!dev->create_query_heap(reshade::api::query_type::timestamp, 6, &g_timer.heap) || !g_timer.heap.handle) return;
    reshade::api::resource_desc bd(6 * sizeof(uint64_t), reshade::api::memory_heap::readback,
                                   reshade::api::resource_usage::copy_dest);
    if (!dev->create_resource(bd, nullptr, reshade::api::resource_usage::copy_dest, &g_timer.readback) ||
        !g_timer.readback.handle)
    {
        dev->destroy_query_heap(g_timer.heap);
        g_timer.heap = { 0 };
        return;
    }
    g_timer.freq = freq;
    g_timer.ok = true;
    logf("GPU timer ready freq=%llu Hz", (unsigned long long)freq);
}

static void destroy_capture_gpu(reshade::api::device *dev, Capture &c)
{
    if (!dev) return;
    if (c.readback.handle) { dev->destroy_resource(c.readback); c.readback = { 0 }; }
    c.gpuInitialized = false;
}

static void reset_capture_slot(Capture &c)
{
    c.res = { 0 };
    c.desc = {};
    c.rbFmt = reshade::api::format::unknown;
    c.role = UeRole::Unknown;
    c.inFrameBarrier = true;
    c.gpuInitialized = false;
    c.readback = { 0 };
    c.ready = false;
    c.failed = false;
    c.slot = 0;
    c.lastStagedPresent = 0;
    c.copiedPresent = 0;
    c.copiedFrame = 0;
    c.readyToMap = false;
    c.dumpW = 0;
    c.dumpH = 0;
    c.dumpPitch = 0;
    c.dumpFrame = 0;
    c.dumpPresent = 0;
    c.dumpEpochMs = 0;
    c.lastState.store(0, std::memory_order_relaxed);
    c.barrierHits.store(0, std::memory_order_relaxed);
    c.lastBarrierOrder.store(0, std::memory_order_relaxed);
    c.inFlight.store(false, std::memory_order_relaxed);
    c.dumpFile.clear();
    c.rtvSig.clear();
}

// Caller MUST hold unique_lock on g_rwMutex
static bool init_capture_gpu_locked(reshade::api::device *dev, Capture &c)
{
    if (c.gpuInitialized) return true;
    if (c.failed || !dev || !c.res.handle || !is_captured_role(c.role)) return false;

    c.rbFmt = canonical_readback_fmt(c.desc.texture.format);
    reshade::api::resource_desc rd(c.desc.texture.width, c.desc.texture.height, 1, 1,
                                   c.rbFmt, 1,
                                   reshade::api::memory_heap::readback,
                                   reshade::api::resource_usage::copy_dest);
    if (!dev->create_resource(rd, nullptr, reshade::api::resource_usage::copy_dest, &c.readback) || !c.readback.handle)
    {
        logf("ERR readback create role=%s slot=%u %ux%u srcFmt=%u rbFmt=%u",
             role_name(c.role), c.slot, c.desc.texture.width, c.desc.texture.height,
             (unsigned)c.desc.texture.format, (unsigned)c.rbFmt);
        c.failed = true;
        g_failedRes.insert(c.res.handle);
        destroy_capture_gpu(dev, c);
        return false;
    }
    c.gpuInitialized = true;
    logf("gpu-init slot=%u role=%s res=%llu %ux%u srcFmt=%u rbFmt=%u mips=%u",
         c.slot, role_name(c.role), (unsigned long long)c.res.handle,
         c.desc.texture.width, c.desc.texture.height,
         (unsigned)c.desc.texture.format, (unsigned)c.rbFmt, c.desc.texture.levels);
    return true;
}

static UeRole classify_initial_ue(const reshade::api::resource_desc &d, bool &inFrameBarrier)
{
    inFrameBarrier = true;
    if (d.type != reshade::api::resource_type::texture_2d) return UeRole::Unknown;
    if (d.heap != reshade::api::memory_heap::default_) return UeRole::Unknown;
    if (d.texture.samples != 1 || d.texture.depth_or_layers != 1) return UeRole::Unknown;

    const uint32_t w = d.texture.width;
    const uint32_t h = d.texture.height;
    const auto f = d.texture.format;
    const uint16_t mips = d.texture.levels;

    // Never capture depth-stencil resources directly on live D3D12
    if (is_depth_fmt(f)) return UeRole::Unknown;

    bool writable = (d.usage & (reshade::api::resource_usage::render_target |
                                reshade::api::resource_usage::unordered_access)) != 0;
    if (!writable) return UeRole::Unknown;

    // 1. HZB mip pyramid (R16_FLOAT, pow2 >= 512x256, mips >= 9)
    if (f == reshade::api::format::r16_float && mips >= 9 && is_pow2(w) && is_pow2(h) &&
        w >= 512 && h >= 256 && w <= 4096 && h <= 2048)
    {
        inFrameBarrier = true;
        return UeRole::HzbDepth;
    }

    if (mips != 1 || w < 960 || h < 540 || w > 4096 || h > 2304 || w <= h)
        return UeRole::Unknown;

    // 2. Output-resolution combined motion vectors (R16G16_FLOAT)
    if (f == reshade::api::format::r16g16_float)
    {
        if ((g_outW > 0 && w == g_outW && h == g_outH) || (g_fullW > 0 && w == g_fullW && h == g_fullH))
            return UeRole::VelocityComb;
        return UeRole::Candidate2D;
    }

    // 3. Internal-resolution SSAO (R8_UNORM / R8_TYPELESS)
    if (is_r8_like(f))
    {
        if (g_fullW > 0 && w == g_fullW && h == g_fullH)
            return UeRole::Ssao;
        return UeRole::Candidate2D;
    }

    // 4. Track candidate GBuffer / SceneColor / ShadowMask / SSR / VelocityBase / SepTrans lazily
    if (is_hdr_color_like(f) || is_r10g10b10a2_like(f) || is_rgba8_like(f) || is_bgra8_like(f) ||
        f == reshade::api::format::r16g16b16a16_unorm || f == reshade::api::format::r16g16_unorm)
    {
        return UeRole::Candidate2D;
    }

    return UeRole::Unknown;
}

// Caller MUST hold unique_lock on g_rwMutex
static Capture *ensure_capture_locked(reshade::api::device *dev, reshade::api::resource res,
                                      const reshade::api::resource_desc &desc,
                                      reshade::api::resource_usage initial_state = reshade::api::resource_usage::undefined)
{
    auto it = g_resToIdx.find(res.handle);
    if (it != g_resToIdx.end()) return &g_caps[it->second];
    if (g_failedRes.find(res.handle) != g_failedRes.end()) return nullptr;

    bool inFrame = true;
    UeRole role = classify_initial_ue(desc, inFrame);
    if (role == UeRole::Unknown) return nullptr;

    size_t idx = kMaxCaps;
    for (size_t i = 0; i < kMaxCaps; ++i)
    {
        if (!g_caps[i].ready && g_caps[i].res.handle == 0) { idx = i; break; }
    }
    if (idx >= kMaxCaps) return nullptr;

    Capture &c = g_caps[idx];
    reset_capture_slot(c);
    c.res = res;
    c.desc = desc;
    c.role = role;
    c.inFrameBarrier = inFrame;
    c.slot = g_nextSlot++;
    c.lastState.store((uint32_t)initial_state, std::memory_order_relaxed);
    c.ready = true;

    g_resToIdx[res.handle] = idx;
    uint32_t curCount = g_capCount.load(std::memory_order_relaxed);
    if ((uint32_t)(idx + 1) > curCount)
        g_capCount.store((uint32_t)(idx + 1), std::memory_order_relaxed);

    if (is_captured_role(role) && dev)
        init_capture_gpu_locked(dev, c);

    return &c;
}

// Caller MUST hold unique_lock on g_rwMutex
static void promote_candidates_for_res_locked(reshade::api::device *dev)
{
    const uint32_t n = g_capCount.load(std::memory_order_relaxed);
    for (uint32_t i = 0; i < n; ++i)
    {
        Capture &c = g_caps[i];
        if (!c.ready || c.failed || c.role != UeRole::Candidate2D) continue;
        const uint32_t w = c.desc.texture.width;
        const uint32_t h = c.desc.texture.height;
        const auto f = c.desc.texture.format;
        if (is_r8_like(f) && g_fullW > 0 && w == g_fullW && h == g_fullH)
        {
            c.role = UeRole::Ssao;
            c.rtvSig = "internal_r8_uav";
            init_capture_gpu_locked(dev, c);
        }
        else if (f == reshade::api::format::r16g16_float &&
                 ((g_outW > 0 && w == g_outW && h == g_outH) || (g_fullW > 0 && w == g_fullW && h == g_fullH)))
        {
            c.role = UeRole::VelocityComb;
            c.rtvSig = "vel_combine_f16";
            init_capture_gpu_locked(dev, c);
        }
    }
}

// Caller MUST hold unique_lock on g_rwMutex
static void record_rt_inventory_locked(reshade::api::resource res, const reshade::api::resource_desc &d)
{
    if (d.heap != reshade::api::memory_heap::default_) return;
    if (d.type != reshade::api::resource_type::texture_2d && d.type != reshade::api::resource_type::texture_3d)
        return;
    bool is3d = (d.type == reshade::api::resource_type::texture_3d);
    if (!is3d && d.texture.width < 256 && d.texture.height < 256) return;
    bool isRtOrDs = (d.usage & (reshade::api::resource_usage::render_target |
                                reshade::api::resource_usage::depth_stencil |
                                reshade::api::resource_usage::unordered_access)) != 0;
    if (!is3d && !isRtOrDs) return;

    auto f = d.texture.format;
    if ((unsigned)f >= (unsigned)reshade::api::format::bc1_typeless &&
        (unsigned)f <= (unsigned)reshade::api::format::bc7_unorm_srgb)
        return;

    RtInvEntry e;
    e.w = d.texture.width;
    e.h = d.texture.height;
    e.d = is3d ? d.texture.depth_or_layers : 1;
    e.arr = is3d ? 1 : d.texture.depth_or_layers;
    e.mips = d.texture.levels;
    e.samples = d.texture.samples;
    e.fmt = (unsigned)f;
    e.is3d = is3d;
    e.isDepth = is_depth_fmt(f) || ((d.usage & reshade::api::resource_usage::depth_stencil) != 0);
    double bytes = (double)e.w * e.h * e.d * e.arr * fmt_bpp(f) * e.samples;
    if (e.mips > 1) bytes *= (4.0 / 3.0);
    e.bytes = (uint64_t)bytes;
    g_rtInv[res.handle] = e;
}

static void on_init_resource(reshade::api::device *dev, const reshade::api::resource_desc &desc,
                             const reshade::api::subresource_data *, reshade::api::resource_usage initial_state,
                             reshade::api::resource res)
{
    std::unique_lock<std::shared_mutex> lock(g_rwMutex);
    record_rt_inventory_locked(res, desc);
    if (desc.type == reshade::api::resource_type::texture_2d &&
        desc.texture.width >= 960 && desc.texture.height >= 540 && g_resLog < 96)
    {
        ++g_resLog;
        logf("res2D res=%llu %ux%u fmt=%u s=%u mip=%u arr=%u usage=0x%x",
             (unsigned long long)res.handle, desc.texture.width, desc.texture.height,
             (unsigned)desc.texture.format, desc.texture.samples,
             desc.texture.levels, desc.texture.depth_or_layers, (unsigned)desc.usage);
    }
    if (dev)
        ensure_capture_locked(dev, res, desc, initial_state);
}

static void on_destroy_resource(reshade::api::device *dev, reshade::api::resource res)
{
    std::unique_lock<std::shared_mutex> lock(g_rwMutex);
    g_rtInv.erase(res.handle);
    g_failedRes.erase(res.handle);
    if (g_primarySceneColor0 == res.handle) g_primarySceneColor0 = 0;

    for (auto vit = g_viewToRes.begin(); vit != g_viewToRes.end(); )
    {
        if (vit->second == res.handle)
        {
            g_shadowDsvs.erase(vit->first);
            vit = g_viewToRes.erase(vit);
        }
        else
            ++vit;
    }

    auto it = g_resToIdx.find(res.handle);
    if (it != g_resToIdx.end())
    {
        Capture &c = g_caps[it->second];
        destroy_capture_gpu(dev, c);
        reset_capture_slot(c);
        g_resToIdx.erase(it);
    }
}

static uint64_t resolve_view_res_fast(reshade::api::device *dev, reshade::api::resource_view rv)
{
    if (!rv.handle) return 0;
    {
        std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
        auto it = g_viewToRes.find(rv.handle);
        if (it != g_viewToRes.end()) return it->second;
    }
    auto r = dev->get_resource_from_view(rv);
    if (!r.handle) return 0;
    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
    if (g_viewToRes.size() >= 8192) g_viewToRes.clear();
    g_viewToRes[rv.handle] = r.handle;
    return r.handle;
}

static void tag_ue_mrt_signature(reshade::api::device *dev, uint32_t count,
                                 const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    if (!dev) return;

    // 1. Depth-only pass: distinguish square Shadow Map vs rectangular PrePass
    if (count == 0 && dsv.handle)
    {
        bool isShadow = false;
        bool knownDsv = false;
        {
            std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
            if (g_shadowDsvs.find(dsv.handle) != g_shadowDsvs.end())
            {
                isShadow = true;
                knownDsv = true;
            }
            else if (g_viewToRes.find(dsv.handle) != g_viewToRes.end())
            {
                knownDsv = true;
            }
        }
        if (isShadow)
        {
            g_curPhase.store((uint32_t)PhaseTag::Shadow, std::memory_order_relaxed);
            return;
        }
        if (!knownDsv)
        {
            uint64_t dr = resolve_view_res_fast(dev, dsv);
            if (dr)
            {
                auto dd = dev->get_resource_desc({ dr });
                if (dd.texture.width >= 512 && dd.texture.width == dd.texture.height)
                {
                    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
                    if (g_shadowDsvs.size() >= 1024) g_shadowDsvs.clear();
                    g_shadowDsvs.insert(dsv.handle);
                    g_curPhase.store((uint32_t)PhaseTag::Shadow, std::memory_order_relaxed);
                    return;
                }
            }
        }
        g_curPhase.store((uint32_t)PhaseTag::Prepass, std::memory_order_relaxed);
        return;
    }

    uint64_t rHandles[8] = {};
    uint32_t validCount = 0;
    for (uint32_t i = 0; i < count && i < 8; ++i)
    {
        if (!rtvs[i].handle) continue;
        rHandles[i] = resolve_view_res_fast(dev, rtvs[i]);
        if (rHandles[i]) ++validCount;
    }
    if (validCount == 0) return;

    // 2. BasePass 5..7 MRT + DSV signature (frame27288 EID 5511..7770, DF-Wen4 EID 3370..4097)
    if (count >= 5 && validCount >= 5 && dsv.handle && rHandles[0] && rHandles[1] && rHandles[2] && rHandles[3])
    {
        bool needPromote = false;
        {
            std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
            auto it0 = g_resToIdx.find(rHandles[0]);
            auto it1 = g_resToIdx.find(rHandles[1]);
            auto it2 = g_resToIdx.find(rHandles[2]);
            auto it3 = g_resToIdx.find(rHandles[3]);
            if (it0 != g_resToIdx.end() && it1 != g_resToIdx.end() &&
                it2 != g_resToIdx.end() && it3 != g_resToIdx.end())
            {
                const Capture &c0 = g_caps[it0->second];
                const Capture &c1 = g_caps[it1->second];
                const Capture &c2 = g_caps[it2->second];
                const Capture &c3 = g_caps[it3->second];
                if (is_hdr_color_like(c0.desc.texture.format) &&
                    is_r10g10b10a2_like(c1.desc.texture.format) &&
                    is_rgba8_like(c2.desc.texture.format) &&
                    is_rgba8_like(c3.desc.texture.format) &&
                    c0.desc.texture.width == c1.desc.texture.width &&
                    c0.desc.texture.height == c1.desc.texture.height)
                {
                    g_curPhase.store((uint32_t)PhaseTag::BasePass, std::memory_order_relaxed);
                    g_seenBasePassThisFrame.store(true, std::memory_order_relaxed);
                    if (c1.role != UeRole::GBufferA || c2.role != UeRole::GBufferB ||
                        c3.role != UeRole::GBufferC || g_fullW != c0.desc.texture.width)
                    {
                        needPromote = true;
                    }
                    else
                    {
                        return;
                    }
                }
            }
        }
        if (needPromote)
        {
            std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
            auto it0 = g_resToIdx.find(rHandles[0]);
            auto it1 = g_resToIdx.find(rHandles[1]);
            auto it2 = g_resToIdx.find(rHandles[2]);
            auto it3 = g_resToIdx.find(rHandles[3]);
            if (it0 == g_resToIdx.end() || it1 == g_resToIdx.end() ||
                it2 == g_resToIdx.end() || it3 == g_resToIdx.end())
                return;

            Capture &c0 = g_caps[it0->second];
            Capture &c1 = g_caps[it1->second];
            Capture &c2 = g_caps[it2->second];
            Capture &c3 = g_caps[it3->second];

            uint32_t bw = c0.desc.texture.width;
            uint32_t bh = c0.desc.texture.height;
            bool resChanged = (g_fullW != bw || g_fullH != bh);
            if (resChanged)
            {
                g_fullW = bw;
                g_fullH = bh;
                g_primarySceneColor0 = rHandles[0];
                logf("BasePass 7-MRT anchor locked: %ux%u (count=%u, RT0=%llu)", bw, bh, count, (unsigned long long)rHandles[0]);
            }
            else if (g_primarySceneColor0 == 0)
            {
                g_primarySceneColor0 = rHandles[0];
            }

            // Only promote RT0 as primary SceneColor if it matches main opaque BasePass
            if (rHandles[0] == g_primarySceneColor0 && c0.role != UeRole::SceneColor)
            {
                c0.role = UeRole::SceneColor; c0.rtvSig = "bp_rt0_scenecolor";
                init_capture_gpu_locked(dev, c0);
            }
            if (c1.role != UeRole::GBufferA) { c1.role = UeRole::GBufferA; c1.rtvSig = "bp_rt1_gbufa"; init_capture_gpu_locked(dev, c1); }
            if (c2.role != UeRole::GBufferB) { c2.role = UeRole::GBufferB; c2.rtvSig = "bp_rt2_gbufb"; init_capture_gpu_locked(dev, c2); }
            if (c3.role != UeRole::GBufferC) { c3.role = UeRole::GBufferC; c3.rtvSig = "bp_rt3_gbufc"; init_capture_gpu_locked(dev, c3); }

            bool assignedD = false;
            for (uint32_t i = 4; i < count && i < 8; ++i)
            {
                if (!rHandles[i]) continue;
                auto iti = g_resToIdx.find(rHandles[i]);
                if (iti == g_resToIdx.end()) continue;
                Capture &ci = g_caps[iti->second];
                auto fi = ci.desc.texture.format;
                if (fi == reshade::api::format::r16g16b16a16_unorm || fi == reshade::api::format::r16g16_unorm)
                {
                    if (ci.role != UeRole::VelocityBase)
                    {
                        ci.role = UeRole::VelocityBase; ci.rtvSig = "bp_rt4_vel";
                        init_capture_gpu_locked(dev, ci);
                    }
                }
                else if (is_bgra8_like(fi) || is_rgba8_like(fi))
                {
                    if (!assignedD)
                    {
                        assignedD = true;
                        if (ci.role != UeRole::GBufferD)
                        {
                            ci.role = UeRole::GBufferD; ci.rtvSig = "bp_rt5_gbufd";
                            init_capture_gpu_locked(dev, ci);
                        }
                    }
                    else
                    {
                        if (ci.role != UeRole::GBufferE)
                        {
                            ci.role = UeRole::GBufferE; ci.rtvSig = "bp_rt6_gbufe";
                            init_capture_gpu_locked(dev, ci);
                        }
                    }
                }
            }
            if (resChanged)
                promote_candidates_for_res_locked(dev);
            return;
        }
    }

    // 3. Single-RTV post-BasePass classification: Lighting / ShadowMask / SSR / SepTranslucency
    if (validCount == 1 && rHandles[0] && g_seenBasePassThisFrame.load(std::memory_order_relaxed))
    {
        UeRole promoteTo = UeRole::Unknown;
        {
            std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
            auto it0 = g_resToIdx.find(rHandles[0]);
            if (it0 == g_resToIdx.end())
            {
                g_curPhase.store((uint32_t)PhaseTag::Other, std::memory_order_relaxed);
                return;
            }
            const Capture &c0 = g_caps[it0->second];
            if (c0.role == UeRole::SceneColor)
            {
                g_curPhase.store((uint32_t)PhaseTag::Lighting, std::memory_order_relaxed);
                return;
            }
            if (c0.role == UeRole::ShadowMask)
            {
                g_curPhase.store((uint32_t)PhaseTag::Lighting, std::memory_order_relaxed);
                return;
            }
            if (c0.role == UeRole::SepTrans)
            {
                g_curPhase.store((uint32_t)PhaseTag::Trans, std::memory_order_relaxed);
                return;
            }
            if (c0.role == UeRole::Ssr)
            {
                g_curPhase.store((uint32_t)PhaseTag::Lighting, std::memory_order_relaxed);
                return;
            }
            if (c0.role == UeRole::Candidate2D && g_fullW > 0 &&
                c0.desc.texture.width == g_fullW && c0.desc.texture.height == g_fullH)
            {
                if (is_bgra8_like(c0.desc.texture.format) && dsv.handle)
                    promoteTo = UeRole::ShadowMask;
                else if (c0.desc.texture.format == reshade::api::format::r16g16b16a16_float && rHandles[0] != g_primarySceneColor0)
                    promoteTo = dsv.handle ? UeRole::SepTrans : UeRole::Ssr;
            }
        }
        if (promoteTo != UeRole::Unknown)
        {
            std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
            auto it0 = g_resToIdx.find(rHandles[0]);
            if (it0 != g_resToIdx.end() && g_caps[it0->second].role == UeRole::Candidate2D)
            {
                Capture &c0 = g_caps[it0->second];
                c0.role = promoteTo;
                c0.rtvSig = (promoteTo == UeRole::ShadowMask) ? "post_bp_shadowmask" :
                            (promoteTo == UeRole::SepTrans ? "post_bp_septrans" : "post_bp_ssr");
                init_capture_gpu_locked(dev, c0);
                logf("role-tag slot=%u res=%llu -> %s (%ux%u fmt=%u)",
                     c0.slot, (unsigned long long)rHandles[0], role_name(promoteTo),
                     c0.desc.texture.width, c0.desc.texture.height, (unsigned)c0.desc.texture.format);
            }
            g_curPhase.store((uint32_t)(promoteTo == UeRole::SepTrans ? PhaseTag::Trans : PhaseTag::Lighting),
                             std::memory_order_relaxed);
            return;
        }
    }
    g_curPhase.store((uint32_t)PhaseTag::Other, std::memory_order_relaxed);
}

static void bump_phase_draw(uint32_t add)
{
    auto ph = (PhaseTag)g_curPhase.load(std::memory_order_relaxed);
    if (ph == PhaseTag::Shadow) g_cntShadowDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Prepass) g_cntPrepassDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::BasePass) g_cntBasePassDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Lighting) g_cntLightingDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Trans) g_cntTransDraws.fetch_add(add, std::memory_order_relaxed);
}

static bool on_draw(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    g_cntDraw.fetch_add(1, std::memory_order_relaxed);
    bump_phase_draw(1);
    return false;
}

static bool on_draw_indexed(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, int32_t, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    g_cntDrawIndexed.fetch_add(1, std::memory_order_relaxed);
    bump_phase_draw(1);
    return false;
}

static bool on_dispatch(reshade::api::command_list *, uint32_t, uint32_t, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    g_cntDispatch.fetch_add(1, std::memory_order_relaxed);
    return false;
}

static bool on_indirect(reshade::api::command_list *, reshade::api::indirect_command,
                        reshade::api::resource, uint64_t, uint32_t draw_count, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    uint32_t add = draw_count > 0 ? draw_count : 1;
    g_cntIndirect.fetch_add(add, std::memory_order_relaxed);
    bump_phase_draw(add);
    return false;
}

static void on_bind_rt(reshade::api::command_list *cmd_list, uint32_t count,
                       const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    auto dev = cmd_list ? cmd_list->get_device() : nullptr;
    if (dev) tag_ue_mrt_signature(dev, count, rtvs, dsv);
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
    tag_ue_mrt_signature(dev, n, views, ds ? ds->view : reshade::api::resource_view{ 0 });
    return false;
}

static void on_barrier(reshade::api::command_list *cl, uint32_t count,
                       const reshade::api::resource *res,
                       const reshade::api::resource_usage *old_states,
                       const reshade::api::resource_usage *new_states)
{
    if (!cl || !res || !old_states || !new_states || count == 0) return;
    const uint32_t curPresent = g_present.load(std::memory_order_relaxed);

    std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
    for (uint32_t i = 0; i < count; ++i)
    {
        auto cit = g_resToIdx.find(res[i].handle);
        if (cit == g_resToIdx.end()) continue;

        Capture &c = g_caps[cit->second];
        auto old_s = old_states[i];
        auto new_s = new_states[i];
        c.lastState.store((uint32_t)new_s, std::memory_order_relaxed);

        if (!c.ready || c.failed || !c.gpuInitialized || !c.inFrameBarrier || !is_captured_role(c.role))
            continue;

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

        c.barrierHits.fetch_add(1, std::memory_order_relaxed);
        c.lastBarrierOrder.store(g_barrierOrder.fetch_add(1, std::memory_order_relaxed) + 1, std::memory_order_relaxed);

        if (curPresent < 30 || g_frameStageBudget.load(std::memory_order_relaxed) == 0) continue;
        if ((uint32_t)c.role != g_targetRole.load(std::memory_order_relaxed)) continue;
        if (c.inFlight.load(std::memory_order_relaxed)) continue;

        bool expected = false;
        if (!c.inFlight.compare_exchange_strong(expected, true, std::memory_order_acq_rel))
            continue;

        if ((curPresent - c.lastStagedPresent) < kSlotMinInterval || c.readyToMap)
        {
            c.inFlight.store(false, std::memory_order_release);
            continue;
        }
        if (!try_claim_stage_budget())
        {
            c.inFlight.store(false, std::memory_order_release);
            continue;
        }

        cl->barrier(c.res, new_s, reshade::api::resource_usage::copy_source);
        if (c.readback.handle)
            cl->copy_texture_region(c.res, 0, nullptr, c.readback, 0, nullptr);
        cl->barrier(c.res, reshade::api::resource_usage::copy_source, new_s);

        c.copiedPresent = curPresent;
        c.copiedFrame = g_frame.load(std::memory_order_relaxed);
        c.lastStagedPresent = curPresent;
        c.readyToMap = true;
    }
}

static void on_render_technique(reshade::api::effect_runtime *rt, reshade::api::effect_technique,
                                reshade::api::command_list *cl, reshade::api::resource_view,
                                reshade::api::resource_view)
{
    if (!cl) return;
    auto dev = cl->get_device();
    if (!dev) return;

    const uint32_t curFrame = g_frame.fetch_add(1, std::memory_order_relaxed) + 1;
    const uint32_t curPresent = g_present.load(std::memory_order_relaxed);

    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);

    if (rt && (g_outW == 0 || g_outH == 0))
    {
        uint32_t rw = 0, rh = 0;
        rt->get_screenshot_width_and_height(&rw, &rh);
        if (rw > 0 && rh > 0)
        {
            g_outW = rw;
            g_outH = rh;
            logf("swapchain output=%ux%u", g_outW, g_outH);
            promote_candidates_for_res_locked(dev);
        }
    }

    uint32_t tSlot = g_timer.slotIdx;
    bool timingThis = g_timer.ok && !g_timer.hasPending[tSlot];
    if (timingThis)
        cl->end_query(g_timer.heap, reshade::api::query_type::timestamp, tSlot * 2);

    // End-of-frame fallback for any captured role that had 0 barrier hits (e.g. persistent HZB or Velocity)
    const uint32_t n = g_capCount.load(std::memory_order_relaxed);
    int processed = 0;
    for (uint32_t i = 0; i < n; ++i)
    {
        Capture &c = g_caps[i];
        if (!c.ready || c.failed || !c.gpuInitialized || !is_captured_role(c.role)) continue;
        if (c.barrierHits.load(std::memory_order_relaxed) > 0) continue;
        if (c.inFlight.load(std::memory_order_relaxed) || curPresent < 30) continue;
        if ((uint32_t)c.role != g_targetRole.load(std::memory_order_relaxed)) continue;
        if ((curPresent - c.lastStagedPresent) < kSlotMinInterval) continue;

        auto cur = (reshade::api::resource_usage)c.lastState.load(std::memory_order_relaxed);
        if (cur == reshade::api::resource_usage::undefined ||
            (cur & reshade::api::resource_usage::general) != 0)
            continue;
        constexpr auto kSafeRead = reshade::api::resource_usage::shader_resource_pixel |
                                   reshade::api::resource_usage::shader_resource_non_pixel |
                                   reshade::api::resource_usage::copy_source;
        if ((cur & kSafeRead) == 0) continue;
        if (!try_claim_stage_budget()) continue;

        c.inFlight.store(true, std::memory_order_release);
        cl->barrier(c.res, cur, reshade::api::resource_usage::copy_source);
        cl->copy_texture_region(c.res, 0, nullptr, c.readback, 0, nullptr);
        cl->barrier(c.res, reshade::api::resource_usage::copy_source, cur);
        c.lastStagedPresent = curPresent;
        c.copiedPresent = curPresent;
        c.copiedFrame = curFrame;
        c.readyToMap = true;
        ++processed;
    }

    if (timingThis)
    {
        cl->end_query(g_timer.heap, reshade::api::query_type::timestamp, tSlot * 2 + 1);
        cl->copy_query_heap_results(g_timer.heap, reshade::api::query_type::timestamp,
                                    tSlot * 2, 2, g_timer.readback, tSlot * 2 * sizeof(uint64_t),
                                    sizeof(uint64_t));
        g_timer.hasPending[tSlot] = true;
        g_timer.writtenPresent[tSlot] = curPresent;
        g_timer.slotIdx = (tSlot + 1) % 3;
    }

    if ((curFrame % 360) == 1)
        logf("technique frame=%u present=%u caps=%u full=%ux%u out=%ux%u processed=%d addon_gpu=%.3fms",
             curFrame, curPresent, n, g_fullW, g_fullH, g_outW, g_outH, processed, g_timer.lastAddonGpuMs);
}

static void queue_manifest_locked(uint32_t curPresent, uint32_t curFrame)
{
    char tmpPath[MAX_PATH], finalPath[MAX_PATH];
    sprintf_s(tmpPath, "%s\\manifest.json.tmp", g_outDir);
    sprintf_s(finalPath, "%s\\manifest.json", g_outDir);

    std::string s;
    s.reserve(4096);
    char hdr[512];
    sprintf_s(hdr,
              "{\n  \"version\": 4,\n  \"profile\": \"df_ue4\",\n  \"present\": %u,\n  \"frame\": %u,\n  \"full_w\": %u,\n  \"full_h\": %u,\n  \"out_w\": %u,\n  \"out_h\": %u,\n  \"updated_ms\": %llu,\n  \"slots\": [\n",
              curPresent, curFrame, g_fullW, g_fullH, g_outW, g_outH, (unsigned long long)epoch_ms());
    s += hdr;

    const uint32_t n = g_capCount.load(std::memory_order_relaxed);
    bool first = true;
    for (uint32_t i = 0; i < n; ++i)
    {
        const Capture &c = g_caps[i];
        if (!c.ready || c.dumpFile.empty()) continue;
        if (!first) s += ",\n";
        first = false;
        char row[512];
        uint32_t dw = c.dumpW ? c.dumpW : c.desc.texture.width;
        uint32_t dh = c.dumpH ? c.dumpH : c.desc.texture.height;
        sprintf_s(row,
                  "    {\"slot\": %u, \"role\": \"%s\", \"res\": %llu, \"w\": %u, \"h\": %u, "
                  "\"src_w\": %u, \"src_h\": %u, \"fmt\": %u, \"samples\": %u, \"levels\": %u, "
                  "\"layers\": 1, \"layers_dumped\": 1, \"pitch\": %u, "
                  "\"in_frame\": %s, \"frame\": %u, \"present\": %u, \"epoch_ms\": %llu, "
                  "\"barrier_hits\": %u, \"barrier_order\": %u, \"rtv_sig\": \"%s\", \"file\": \"%s\"}",
                  c.slot, role_name(c.role), (unsigned long long)c.res.handle,
                  dw, dh, c.desc.texture.width, c.desc.texture.height,
                  (unsigned)c.rbFmt, c.desc.texture.samples, c.desc.texture.levels,
                  c.dumpPitch, c.inFrameBarrier ? "true" : "false",
                  c.dumpFrame, c.dumpPresent, (unsigned long long)c.dumpEpochMs,
                  c.barrierHits.load(std::memory_order_relaxed),
                  c.lastBarrierOrder.load(std::memory_order_relaxed),
                  c.rtvSig.c_str(), c.dumpFile.c_str());
        s += row;
    }
    s += "\n  ]\n}\n";
    enqueue_text_file(tmpPath, finalPath, s);
}

static void queue_perf_json_locked(uint32_t curPresent)
{
    char tmpPath[MAX_PATH], finalPath[MAX_PATH];
    sprintf_s(tmpPath, "%s\\perf.json.tmp", g_outDir);
    sprintf_s(finalPath, "%s\\perf.json", g_outDir);

    uint64_t totalRtBytes = 0;
    uint64_t shadowPoolBytes = 0;
    uint64_t total3dBytes = 0;
    uint32_t count3d = 0;
    uint32_t csmW = 0, csmH = 0, csmCascades = 0;
    std::vector<RtInvEntry> topRts;
    std::vector<RtInvEntry> vol3d;
    topRts.reserve(g_rtInv.size());
    for (const auto &kv : g_rtInv)
    {
        const auto &e = kv.second;
        if (e.is3d)
        {
            total3dBytes += e.bytes;
            ++count3d;
            vol3d.push_back(e);
        }
        else
        {
            totalRtBytes += e.bytes;
            topRts.push_back(e);
            if (e.isDepth && e.w >= 512 && e.w == e.h)
            {
                shadowPoolBytes += e.bytes;
                if (e.w >= csmW)
                {
                    if (e.w > csmW) { csmW = e.w; csmH = e.h; csmCascades = e.arr; }
                    else { csmCascades += e.arr; }
                }
            }
        }
    }
    std::sort(topRts.begin(), topRts.end(), [](const RtInvEntry &a, const RtInvEntry &b) { return a.bytes > b.bytes; });
    std::sort(vol3d.begin(), vol3d.end(), [](const RtInvEntry &a, const RtInvEntry &b) { return a.bytes > b.bytes; });

    double scalePct = (g_outW > 0 && g_fullW > 0) ? (100.0 * (double)g_fullW / (double)g_outW) : 0.0;
    double pxPct = (g_outW > 0 && g_outH > 0 && g_fullW > 0 && g_fullH > 0)
                       ? (100.0 * (double)(g_fullW * g_fullH) / (double)(g_outW * g_outH))
                       : 0.0;
    double fps = (g_lastFrameMs > 0.01) ? (1000.0 / g_lastFrameMs) : 0.0;

    std::string s;
    s.reserve(4096);
    char buf[1024];
    sprintf_s(buf,
              "{\n  \"version\": 4,\n  \"profile\": \"df_ue4\",\n  \"present\": %u,\n  \"updated_ms\": %llu,\n"
              "  \"full_w\": %u, \"full_h\": %u,\n  \"out_w\": %u, \"out_h\": %u,\n"
              "  \"upscale_pct\": %.1f, \"pixel_ratio_pct\": %.1f,\n  \"frame_ms\": %.2f, \"fps\": %.1f,\n"
              "  \"gpu_timing_enabled\": %s, \"addon_gpu_ms\": %.4f,\n"
              "  \"draws\": %u, \"draws_indexed\": %u, \"dispatches\": %u, \"indirect\": %u,\n"
              "  \"shadow_draws\": %u, \"prepass_draws\": %u, \"basepass_draws\": %u, \"opaque_draws\": %u, \"lighting_draws\": %u, \"trans_draws\": %u,\n"
              "  \"csm_w\": %u, \"csm_h\": %u, \"csm_cascades\": %u,\n"
              "  \"rt_count\": %zu, \"rt_vram_mb\": %.2f, \"shadow_pool_mb\": %.2f,\n"
              "  \"probe_3d_count\": %u, \"probe_3d_vram_mb\": %.2f,\n  \"rt_top\": [\n",
              curPresent, (unsigned long long)epoch_ms(),
              g_fullW, g_fullH, g_outW, g_outH, scalePct, pxPct, g_lastFrameMs, fps,
              g_timer.ok ? "true" : "false", g_timer.lastAddonGpuMs,
              g_lastDraw, g_lastDrawIndexed, g_lastDispatch, g_lastIndirect,
              g_lastShadowDraws, g_lastPrepassDraws, g_lastBasePassDraws, g_lastBasePassDraws, g_lastLightingDraws, g_lastTransDraws,
              csmW, csmH, csmCascades,
              topRts.size(), totalRtBytes / (1024.0 * 1024.0), shadowPoolBytes / (1024.0 * 1024.0),
              count3d, total3dBytes / (1024.0 * 1024.0));
    s += buf;

    size_t nTop = std::min<size_t>(topRts.size(), 12);
    for (size_t i = 0; i < nTop; ++i)
    {
        const auto &e = topRts[i];
        sprintf_s(buf, "    {\"w\": %u, \"h\": %u, \"arr\": %u, \"mips\": %u, \"samples\": %u, \"fmt\": %u, \"depth\": %s, \"mb\": %.2f}%s\n",
                  e.w, e.h, e.arr, e.mips, e.samples, e.fmt, e.isDepth ? "true" : "false",
                  e.bytes / (1024.0 * 1024.0), (i + 1 < nTop) ? "," : "");
        s += buf;
    }
    s += "  ],\n  \"vol_3d_top\": [\n";
    size_t nVol = std::min<size_t>(vol3d.size(), 8);
    for (size_t i = 0; i < nVol; ++i)
    {
        const auto &e = vol3d[i];
        sprintf_s(buf, "    {\"w\": %u, \"h\": %u, \"d\": %u, \"fmt\": %u, \"mb\": %.2f}%s\n",
                  e.w, e.h, e.d, e.fmt, e.bytes / (1024.0 * 1024.0), (i + 1 < nVol) ? "," : "");
        s += buf;
    }
    s += "  ]\n}\n";
    enqueue_text_file(tmpPath, finalPath, s);
}

static void on_present(reshade::api::command_queue *queue, reshade::api::swapchain *,
                       const reshade::api::rect *, const reshade::api::rect *,
                       uint32_t, const reshade::api::rect *)
{
    const uint32_t curPresent = g_present.fetch_add(1, std::memory_order_relaxed) + 1;
    g_barrierOrder.store(0, std::memory_order_relaxed);
    g_seenBasePassThisFrame.store(false, std::memory_order_relaxed);

    if (curPresent >= 30 && (curPresent % kStageEveryNFrames) == 0)
    {
        UeRole target = kCapturedRoles[(curPresent / kStageEveryNFrames) % 13];
        g_targetRole.store((uint32_t)target, std::memory_order_relaxed);
        g_frameStageBudget.store(kMaxCopiesPerBurst, std::memory_order_relaxed);
    }
    else
    {
        g_targetRole.store(0u, std::memory_order_relaxed);
        g_frameStageBudget.store(0u, std::memory_order_relaxed);
    }

    if (g_qpcFreq == 0)
    {
        LARGE_INTEGER fq;
        QueryPerformanceFrequency(&fq);
        g_qpcFreq = (uint64_t)fq.QuadPart;
    }
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    if (g_lastPresentQpc != 0 && g_qpcFreq > 0)
    {
        double rawMs = ((double)((uint64_t)now.QuadPart - g_lastPresentQpc) * 1000.0) / (double)g_qpcFreq;
        if (rawMs > 0.1 && rawMs < 500.0)
        {
            g_emaFrameMs = (g_emaFrameMs <= 0.0) ? rawMs : (0.2 * rawMs + 0.8 * g_emaFrameMs);
            g_lastFrameMs = g_emaFrameMs;
        }
    }
    g_lastPresentQpc = (uint64_t)now.QuadPart;

    if (g_sampleDraws.load(std::memory_order_relaxed))
    {
        g_lastDraw = g_cntDraw.exchange(0, std::memory_order_relaxed);
        g_lastDrawIndexed = g_cntDrawIndexed.exchange(0, std::memory_order_relaxed);
        g_lastDispatch = g_cntDispatch.exchange(0, std::memory_order_relaxed);
        g_lastIndirect = g_cntIndirect.exchange(0, std::memory_order_relaxed);
        g_lastShadowDraws = g_cntShadowDraws.exchange(0, std::memory_order_relaxed);
        g_lastPrepassDraws = g_cntPrepassDraws.exchange(0, std::memory_order_relaxed);
        g_lastBasePassDraws = g_cntBasePassDraws.exchange(0, std::memory_order_relaxed);
        g_lastLightingDraws = g_cntLightingDraws.exchange(0, std::memory_order_relaxed);
        g_lastTransDraws = g_cntTransDraws.exchange(0, std::memory_order_relaxed);
    }
    g_sampleDraws.store((curPresent % 8) == 0, std::memory_order_relaxed);
    g_curPhase.store((uint32_t)PhaseTag::Other, std::memory_order_relaxed);

    if (!g_timer.initAttempted && queue && queue->get_device())
    {
        std::unique_lock<std::shared_mutex> lock(g_rwMutex);
        init_gpu_timer(queue->get_device(), queue->get_timestamp_frequency());
    }
}

static void on_reshade_present(reshade::api::effect_runtime *runtime)
{
    std::unique_lock<std::shared_mutex> lock(g_rwMutex);
    if (!g_techEnabled)
    {
        auto tech = runtime->find_technique("DfLive.fx", "DfLiveNoop");
        if (!tech.handle) tech = runtime->find_technique("CodLive.fx", "CodLiveNoop");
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

    const uint32_t curPresent = g_present.load(std::memory_order_relaxed);

    if (g_timer.ok && g_timer.readback.handle)
    {
        for (uint32_t s = 0; s < 3; ++s)
        {
            if (g_timer.hasPending[s] && curPresent >= g_timer.writtenPresent[s] + 3)
            {
                uint64_t *ts = nullptr;
                if (dev->map_buffer_region(g_timer.readback, s * 2 * sizeof(uint64_t), 2 * sizeof(uint64_t),
                                           reshade::api::map_access::read_only, (void **)&ts) && ts)
                {
                    if (ts[1] >= ts[0] && g_timer.freq > 0)
                    {
                        double rawGpu = ((double)(ts[1] - ts[0]) * 1000.0) / (double)g_timer.freq;
                        g_timer.lastAddonGpuMs = (g_timer.lastAddonGpuMs <= 0.0) ? rawGpu : (0.25 * rawGpu + 0.75 * g_timer.lastAddonGpuMs);
                    }
                    dev->unmap_buffer_region(g_timer.readback);
                }
                g_timer.hasPending[s] = false;
            }
        }
    }

    bool anyDumped = false;
    uint32_t mappedCount = 0;
    static uint32_t dumpLogCount = 0;
    const uint32_t n = g_capCount.load(std::memory_order_relaxed);

    for (uint32_t i = 0; i < n && mappedCount < kMaxMapsPerPresent; ++i)
    {
        Capture &c = g_caps[i];
        if (!c.ready || !c.readyToMap || !c.readback.handle) continue;
        if (curPresent < c.copiedPresent + 3) continue;

        const uint32_t srcW = c.desc.texture.width;
        const uint32_t srcH = c.desc.texture.height;
        const uint32_t bpp = fmt_bpp(c.rbFmt);
        // Point-sampled 2x strided downsample for large textures (preserves bitfields like ShadingModelID/Velocity)
        const bool downsample2x = (srcW >= 1600 && srcH >= 800);
        const uint32_t outW = downsample2x ? (srcW / 2) : srcW;
        const uint32_t outH = downsample2x ? (srcH / 2) : srcH;
        const uint32_t outPitch = outW * bpp;

        std::vector<uint8_t> tightBuf;
        tightBuf.resize((size_t)outPitch * outH);
        bool ok = false;

        reshade::api::subresource_data sd = {};
        if (dev->map_texture_region(c.readback, 0, nullptr, reshade::api::map_access::read_only, &sd) && sd.data)
        {
            const uint8_t *srcBase = static_cast<const uint8_t *>(sd.data);
            uint8_t *dstBase = tightBuf.data();
            if (downsample2x)
            {
                if (bpp == 1)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint8_t *srow = srcBase + (size_t)(y * 2) * sd.row_pitch;
                        uint8_t *drow = dstBase + (size_t)y * outPitch;
                        for (uint32_t x = 0; x < outW; ++x) drow[x] = srow[x * 2];
                    }
                }
                else if (bpp == 2)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint16_t *srow = reinterpret_cast<const uint16_t *>(srcBase + (size_t)(y * 2) * sd.row_pitch);
                        uint16_t *drow = reinterpret_cast<uint16_t *>(dstBase + (size_t)y * outPitch);
                        for (uint32_t x = 0; x < outW; ++x) drow[x] = srow[x * 2];
                    }
                }
                else if (bpp == 4)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint32_t *srow = reinterpret_cast<const uint32_t *>(srcBase + (size_t)(y * 2) * sd.row_pitch);
                        uint32_t *drow = reinterpret_cast<uint32_t *>(dstBase + (size_t)y * outPitch);
                        for (uint32_t x = 0; x < outW; ++x) drow[x] = srow[x * 2];
                    }
                }
                else // bpp == 8 (RGBA16F / RGBA16_UNORM)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint64_t *srow = reinterpret_cast<const uint64_t *>(srcBase + (size_t)(y * 2) * sd.row_pitch);
                        uint64_t *drow = reinterpret_cast<uint64_t *>(dstBase + (size_t)y * outPitch);
                        for (uint32_t x = 0; x < outW; ++x) drow[x] = srow[x * 2];
                    }
                }
            }
            else
            {
                for (uint32_t y = 0; y < outH; ++y)
                    memcpy(dstBase + (size_t)y * outPitch, srcBase + (size_t)y * sd.row_pitch, outPitch);
            }
            dev->unmap_texture_region(c.readback, 0);
            ok = true;
        }

        c.readyToMap = false;
        c.inFlight.store(false, std::memory_order_release);
        ++mappedCount;

        if (ok)
        {
            char fname[128], tmpPath[MAX_PATH], dstPath[MAX_PATH];
            sprintf_s(fname, "slot_%02u_%s_%ux%u_fmt%u.bin",
                      c.slot, role_name(c.role), outW, outH, (unsigned)c.rbFmt);
            sprintf_s(tmpPath, "%s\\%s.tmp", g_outDir, fname);
            sprintf_s(dstPath, "%s\\%s", g_outDir, fname);

            enqueue_write(tmpPath, dstPath, std::move(tightBuf));

            c.dumpFile = fname;
            c.dumpW = outW;
            c.dumpH = outH;
            c.dumpPitch = outPitch;
            c.dumpFrame = c.copiedFrame;
            c.dumpPresent = c.copiedPresent;
            c.dumpEpochMs = epoch_ms();
            anyDumped = true;
            if (dumpLogCount < 64)
            {
                ++dumpLogCount;
                logf("async-dump slot=%u role=%s %ux%u (src %ux%u) fmt=%u bytes=%zu present=%u",
                     c.slot, role_name(c.role), outW, outH, srcW, srcH,
                     (unsigned)c.rbFmt, (size_t)outPitch * outH, c.copiedPresent);
            }
        }
    }

    if (anyDumped)
        queue_manifest_locked(curPresent, g_frame.load(std::memory_order_relaxed));
    if (curPresent >= g_lastPerfWritePresent + kPerfWriteInterval)
    {
        g_lastPerfWritePresent = curPresent;
        queue_perf_json_locked(curPresent);
    }
}

static void on_reloaded(reshade::api::effect_runtime *runtime)
{
    std::unique_lock<std::shared_mutex> lock(g_rwMutex);
    g_techEnabled = false;
    auto tech = runtime->find_technique("DfLive.fx", "DfLiveNoop");
    if (!tech.handle) tech = runtime->find_technique("CodLive.fx", "CodLiveNoop");
    logf("reloaded technique=%llu", (unsigned long long)tech.handle);
    if (tech.handle)
    {
        runtime->set_effects_state(true);
        runtime->set_technique_state(tech, true);
        g_techEnabled = true;
    }
}

extern "C" __declspec(dllexport) const char *NAME = "DF UE4 Live GBuffer & Perf v1.0";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Delta Force / UE4 Deferred 7-MRT GBuffer & screen-space real-time diagnostic capture";
extern "C" __declspec(dllexport) const char *AUTHOR = "DF_Reshade";

extern "C" __declspec(dllexport) BOOL AddonInit(HMODULE self, HMODULE runtime)
{
    char path[MAX_PATH];
    GetModuleFileNameA(nullptr, path, MAX_PATH);
    char *slash = strrchr(path, '\\');
    if (slash) slash[1] = 0;
    strcat_s(path, "df_live_addon.log");
    g_log = _fsopen(path, "a", _SH_DENYNO);
    init_out_dir();
    CreateDirectoryA(g_outDir, nullptr);
    logf("AddonInit DF UE4 v1.0 (7-MRT Signature + 13-Role Round-Robin) out=%s", g_outDir);
    if (!reshade::register_addon(self, runtime)) return FALSE;
    reshade::register_event<reshade::addon_event::init_resource>(on_init_resource);
    reshade::register_event<reshade::addon_event::destroy_resource>(on_destroy_resource);
    reshade::register_event<reshade::addon_event::barrier>(on_barrier);
    reshade::register_event<reshade::addon_event::bind_render_targets_and_depth_stencil>(on_bind_rt);
    reshade::register_event<reshade::addon_event::begin_render_pass>(on_render_pass);
    reshade::register_event<reshade::addon_event::draw>(on_draw);
    reshade::register_event<reshade::addon_event::draw_indexed>(on_draw_indexed);
    reshade::register_event<reshade::addon_event::dispatch>(on_dispatch);
    reshade::register_event<reshade::addon_event::draw_or_dispatch_indirect>(on_indirect);
    reshade::register_event<reshade::addon_event::present>(on_present);
    reshade::register_event<reshade::addon_event::reshade_present>(on_reshade_present);
    reshade::register_event<reshade::addon_event::reshade_reloaded_effects>(on_reloaded);
    reshade::register_event<reshade::addon_event::reshade_render_technique>(on_render_technique);
    return TRUE;
}

extern "C" __declspec(dllexport) void AddonUninit(HMODULE self, HMODULE runtime)
{
    logf("AddonUninit DF UE4 v1.0");
    stop_writer_thread();
    reshade::unregister_addon(self, runtime);
    std::lock_guard<std::mutex> lk(g_logMutex);
    if (g_log) { fclose(g_log); g_log = nullptr; }
}
