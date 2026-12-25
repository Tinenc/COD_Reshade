// COD HQ runtime performance buffer capture addon (ReShade 6.9, D3D12, v3.2).
//
// Zero-stutter architecture:
// 1. Fixed-capacity slot table (kMaxCaps=96) + std::shared_mutex fast-path:
//    - on_barrier takes only a shared lock and skips uncaptured resources
//      immediately (zero global tracking map writes, zero allocations).
//    - Per-slot std::atomic<bool> inFlight grants race-free staging ownership
//      across parallel D3D12 worker command-list threads.
// 2. Staggered GPU copy budget & sampled counters:
//    - At most 2 GPU copies on 1 out of 4 frames (0 copies on 3/4 frames).
//    - Per-slot cooldown = 24 presents (~400ms at 60Hz).
//    - Only active diagnostic roles allocate GPU readbacks (ColorX4 lazily
//      allocates only if promoted to MAT_RT1 or FORWARD_X4).
//    - Draw/dispatch counters sample 1 out of 8 frames (87.5% less atomic traffic).
// 3. 4x payload compression + async background disk writer thread:
//    - 4-layer interleaved targets (GTAO_BENT_ARR4, SUNVIS_ARR4) dump slice 0
//      when width >= 800 (4x smaller readback & file).
//    - Full-res persistent targets (FLOATZ_1920, VELOCITY_1920) 2x stride
//      subsample during Present readback copy; row-pitch padding is stripped.
//    - Present maps at most 2 slots, copies to RAM, unmaps (<0.15ms), and hands
//      off all fopen/fwrite/MoveFileExA I/O to a background _beginthreadex thread.
// 4. SAFETY: Depth formats (D16/D32S8) are NEVER copied directly in live D3D12
//    command lists to prevent DXGI_ERROR_DEVICE_REMOVED.
#include <windows.h>
#include <process.h>
#include <share.h>
#include <reshade.hpp>
#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <cstdarg>
#include <cstdint>
#include <cstring>
#include <deque>
#include <mutex>
#include <shared_mutex>
#include <string>
#include <vector>
#include <unordered_map>
#include <unordered_set>
#include <algorithm>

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
static std::mutex g_logMutex;
static char g_outDir[MAX_PATH] = {};
static std::atomic<uint32_t> g_frame{ 0 };
static std::atomic<uint32_t> g_present{ 0 };
static uint32_t g_fullW = 0;
static uint32_t g_fullH = 0;
static uint32_t g_outW = 0;
static uint32_t g_outH = 0;
static std::atomic<uint32_t> g_barrierOrder{ 0 };

// Staggered capture cadence (round-robin target role prevents late-frame starvation)
static constexpr uint32_t kStageEveryNFrames = 4;   // copy only on 1 of 4 frames
static constexpr uint32_t kMaxCopiesPerBurst = 2;   // max 2 copies on a copy frame
static constexpr uint32_t kSlotMinInterval = 24;    // ~400ms per slot at 60Hz
static constexpr uint32_t kMaxMapsPerPresent = 2;   // max 2 readback maps per Present
static constexpr uint32_t kPerfWriteInterval = 24;  // ~2.5Hz perf.json updates
static std::atomic<uint32_t> g_frameStageBudget{ 0 };
static std::atomic<uint32_t> g_targetRole{ 0 };

// Sampled atomic draw/dispatch counters (1 of 8 frames active)
static std::atomic<bool> g_sampleDraws{ true };
static std::atomic<uint32_t> g_cntDraw{ 0 };
static std::atomic<uint32_t> g_cntDrawIndexed{ 0 };
static std::atomic<uint32_t> g_cntDispatch{ 0 };
static std::atomic<uint32_t> g_cntIndirect{ 0 };
static std::atomic<uint32_t> g_cntShadowDraws{ 0 };
static std::atomic<uint32_t> g_cntPrepassDraws{ 0 };
static std::atomic<uint32_t> g_cntOpaqueDraws{ 0 };
static std::atomic<uint32_t> g_cntTransDraws{ 0 };

enum class PhaseTag : uint32_t { Other = 0, Shadow, Prepass, Opaque, Trans };
static std::atomic<uint32_t> g_curPhase{ 0 };

// Snapshot of last sampled frame counters
static uint32_t g_lastDraw = 0, g_lastDrawIndexed = 0, g_lastDispatch = 0, g_lastIndirect = 0;
static uint32_t g_lastShadowDraws = 0, g_lastPrepassDraws = 0, g_lastOpaqueDraws = 0, g_lastTransDraws = 0;
static uint64_t g_lastPresentQpc = 0;
static uint64_t g_qpcFreq = 0;
static double g_emaFrameMs = 0.0;
static double g_lastFrameMs = 0.0;
static uint32_t g_lastPerfWritePresent = 0;

// Primary opaque MAT_RT0/RT1 handles so a second dual/triple MRT bind is tagged FORWARD_X4
static uint64_t g_primaryMatRt0 = 0;
static uint64_t g_primaryMatRt1 = 0;

// Async background writer thread state
struct WriteJob
{
    std::string tmpPath;
    std::string dstPath;
    std::vector<uint8_t> bytes;
};

static std::mutex g_writerMutex;
static std::condition_variable g_writerCv;
static std::deque<WriteJob> g_writeQueue;
static bool g_writerStop = false;
static HANDLE g_writerThreadHandle = nullptr;
static constexpr size_t kMaxWriteQueue = 32;

static unsigned __stdcall writer_thread_proc(void *)
{
    while (true)
    {
        WriteJob job;
        {
            std::unique_lock<std::mutex> lk(g_writerMutex);
            g_writerCv.wait(lk, [] { return g_writerStop || !g_writeQueue.empty(); });
            if (g_writeQueue.empty())
            {
                if (g_writerStop)
                    return 0;
                continue;
            }
            job = std::move(g_writeQueue.front());
            g_writeQueue.pop_front();
        }
        if (job.dstPath.empty())
            continue;
        FILE *f = nullptr;
        if (fopen_s(&f, job.tmpPath.c_str(), "wb") == 0 && f)
        {
            size_t want = job.bytes.size();
            size_t wrote = want ? fwrite(job.bytes.data(), 1, want, f) : 0;
            fclose(f);
            if (wrote == want)
                MoveFileExA(job.tmpPath.c_str(), job.dstPath.c_str(), MOVEFILE_REPLACE_EXISTING);
            else
                DeleteFileA(job.tmpPath.c_str());
        }
    }
}

static void ensure_writer_thread()
{
    std::lock_guard<std::mutex> lk(g_writerMutex);
    if (!g_writerThreadHandle && !g_writerStop)
    {
        g_writerThreadHandle = (HANDLE)_beginthreadex(nullptr, 0, writer_thread_proc, nullptr, 0, nullptr);
    }
}

static void enqueue_write(const std::string &tmpPath, const std::string &dstPath, std::vector<uint8_t> &&bytes)
{
    ensure_writer_thread();
    {
        std::lock_guard<std::mutex> lk(g_writerMutex);
        if (g_writerStop)
            return;
        // Coalesce pending job targeting the exact same destination file
        for (auto &existing : g_writeQueue)
        {
            if (existing.dstPath == dstPath)
            {
                existing.tmpPath = tmpPath;
                existing.bytes = std::move(bytes);
                g_writerCv.notify_one();
                return;
            }
        }
        if (g_writeQueue.size() >= kMaxWriteQueue)
        {
            // Drop oldest non-json job if saturated
            bool dropped = false;
            for (auto it = g_writeQueue.begin(); it != g_writeQueue.end(); ++it)
            {
                if (it->dstPath.find(".json") == std::string::npos)
                {
                    g_writeQueue.erase(it);
                    dropped = true;
                    break;
                }
            }
            if (!dropped)
                g_writeQueue.pop_front();
        }
        WriteJob job;
        job.tmpPath = tmpPath;
        job.dstPath = dstPath;
        job.bytes = std::move(bytes);
        g_writeQueue.push_back(std::move(job));
    }
    g_writerCv.notify_one();
}

static void enqueue_text_file(const char *tmpPath, const char *dstPath, const std::string &text)
{
    std::vector<uint8_t> buf(text.begin(), text.end());
    enqueue_write(tmpPath, dstPath, std::move(buf));
}

static void stop_writer_thread()
{
    HANDLE h = nullptr;
    {
        std::lock_guard<std::mutex> lk(g_writerMutex);
        g_writerStop = true;
        h = g_writerThreadHandle;
        g_writerThreadHandle = nullptr;
    }
    g_writerCv.notify_all();
    if (h)
    {
        WaitForSingleObject(h, 500);
        CloseHandle(h);
    }
}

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

static bool gpu_timing_enabled()
{
    char buf[16] = {};
    DWORD n = GetEnvironmentVariableA("COD_F8_GPU_TIMING", buf, sizeof(buf));
    if (n > 0 && buf[0] == '0')
        return false;
    return true;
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

static bool is_quarter_res(uint32_t w, uint32_t h)
{
    if (g_fullW > 0 && g_fullH > 0)
        return w == (g_fullW / 4) && h == (g_fullH / 4);
    return w >= 240 && w <= 1024 && h >= 135 && h <= 576 && w > h;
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

enum class Role : uint32_t
{
    Unknown = 0,
    FloatZ1920,     // Full-res R16_FLOAT x1 mip>=10 (Native Linear FloatZ anchor)
    VisIdX4,        // Half-res R32_UINT x4 (Visibility PrePass RT0: cluster/tri/pool + MSAA bits)
    GtaoBentArr4,   // Half-res R32_UINT x1 arr=4 (cs_gtao 2x2 interleaved)
    SunVisArr4,     // Half-res R11G11B10 x1 arr=4 (cs_sunvis / fog 2x2 interleaved)
    VrsRate,        // Half-res R8_UINT x1 arr=1 (cs_vrs_with_vbr_batching 3-bit Software VRS)
    VbrQueueArr3,   // Half-res R8_UINT x1 arr=3 (cs_vrs_with_vbr_batching VBR shading queue)
    FogQuarter,     // Quarter-res R11G11B10 x1 arr=1 (cs_fog_raymarching 1/4 res)
    MatRt0,         // Half-res R11G11B10 x4 MRT0 (tracked for tagging only; no readback)
    MatRt1,         // Half-res R11G11B10 x4 MRT1 (Opaque Diffuse/SSS Irradiance)
    ForwardX4,      // Half-res R11G11B10 x4 second MRT pass (Forward / Translucency)
    ColorX4,        // Half-res R11G11B10 x4 unclassified until RTV bind (no readback yet)
    Velocity1920,   // Full-res R16G16_FLOAT x1 (screen-pixel motion vectors, frame-end persistent)
};

static constexpr Role kCapturedRoles[10] = {
    Role::FloatZ1920, Role::VisIdX4, Role::GtaoBentArr4, Role::SunVisArr4,
    Role::VrsRate, Role::VbrQueueArr3, Role::FogQuarter,
    Role::MatRt1, Role::ForwardX4, Role::Velocity1920
};

static bool is_captured_role(Role r)
{
    switch (r)
    {
    case Role::FloatZ1920:
    case Role::VisIdX4:
    case Role::GtaoBentArr4:
    case Role::SunVisArr4:
    case Role::VrsRate:
    case Role::VbrQueueArr3:
    case Role::FogQuarter:
    case Role::MatRt1:
    case Role::ForwardX4:
    case Role::Velocity1920:
        return true;
    default:
        return false;
    }
}

static const char *role_name(Role r)
{
    switch (r)
    {
    case Role::FloatZ1920: return "FLOATZ_1920";
    case Role::VisIdX4: return "VIS_ID_X4";
    case Role::GtaoBentArr4: return "GTAO_BENT_ARR4";
    case Role::SunVisArr4: return "SUNVIS_ARR4";
    case Role::VrsRate: return "VRS_RATE";
    case Role::VbrQueueArr3: return "VBR_QUEUE_ARR3";
    case Role::FogQuarter: return "FOG_QUARTER";
    case Role::MatRt0: return "MAT_RT0";
    case Role::MatRt1: return "MAT_RT1";
    case Role::ForwardX4: return "FORWARD_X4";
    case Role::ColorX4: return "COLOR_X4";
    case Role::Velocity1920: return "VELOCITY_1920";
    default: return "UNKNOWN";
    }
}

static uint32_t fmt_bpp(reshade::api::format f)
{
    switch (f)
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
    case reshade::api::format::r16_typeless:
    case reshade::api::format::d16_unorm:
    case reshade::api::format::r8g8_unorm:
    case reshade::api::format::r8g8_snorm:
    case reshade::api::format::r8g8_uint:
        return 2;
    case reshade::api::format::r32_float:
    case reshade::api::format::r32_uint:
    case reshade::api::format::r32_sint:
    case reshade::api::format::r11g11b10_float:
    case reshade::api::format::r10g10b10a2_unorm:
    case reshade::api::format::r16g16_float:
    case reshade::api::format::r8g8b8a8_unorm:
    case reshade::api::format::r8g8b8a8_unorm_srgb:
    case reshade::api::format::r8g8b8a8_snorm:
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
    Role role = Role::Unknown;
    bool inFrameBarrier = false;
    bool msaa = false;
    bool needVisStatsCs = false;  // R32_UINT x4 (sample 0 + 4-sample MSAA count in bits [3:1])
    bool gpuInitialized = false;

    reshade::api::resource msaaCopy = { 0 };
    reshade::api::resource_view msaaSrv = { 0 };
    reshade::api::resource resolveTex = { 0 };
    reshade::api::resource_view uavView = { 0 };
    uint32_t dumpLayers = 1;
    reshade::api::resource readback[4] = {};

    bool ready = false;
    bool failed = false;
    uint32_t slot = 0;
    uint32_t lastStagedPresent = 0;
    bool hasStaged = false;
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

struct UnpackCs
{
    bool attempted = false;
    bool ok = false;
    reshade::api::pipeline_layout layout = { 0 };
    reshade::api::pipeline pipe = { 0 };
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

static constexpr size_t kMaxCaps = 96;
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
static UnpackCs g_csVis;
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

static void refund_stage_budget()
{
    g_frameStageBudget.fetch_add(1, std::memory_order_relaxed);
}

static bool compile_unpack_cs(reshade::api::device *dev, UnpackCs &out, const char *name, const char *hlsl)
{
    if (out.attempted) return out.ok;
    out.attempted = true;

    HMODULE comp = LoadLibraryA("d3dcompiler_47.dll");
    if (!comp)
    {
        logf("CS %s: failed to load d3dcompiler_47.dll", name);
        return false;
    }
    auto pCompile = reinterpret_cast<PFN_D3DCompile>(GetProcAddress(comp, "D3DCompile"));
    if (!pCompile)
    {
        logf("CS %s: D3DCompile not found", name);
        return false;
    }

    ID3DBlobMinimal *code = nullptr;
    ID3DBlobMinimal *err = nullptr;
    HRESULT hr = pCompile(hlsl, strlen(hlsl), name, nullptr, nullptr, "main", "cs_5_0", 0, 0, &code, &err);
    if (FAILED(hr) || !code)
    {
        const char *msg = err ? (const char *)err->lpVtbl->GetBufferPointer(err) : "unknown";
        logf("CS %s: D3DCompile failed hr=0x%08x msg=%s", name, (unsigned)hr, msg ? msg : "");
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

    if (!dev->create_pipeline_layout(2, params, &out.layout) || !out.layout.handle)
    {
        logf("CS %s: create_pipeline_layout failed", name);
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

    bool ok = dev->create_pipeline(out.layout, 1, &sub, &out.pipe);
    code->lpVtbl->Release(code);
    if (!ok || !out.pipe.handle)
    {
        logf("CS %s: create_pipeline failed", name);
        dev->destroy_pipeline_layout(out.layout);
        out.layout = { 0 };
        return false;
    }
    out.ok = true;
    logf("CS %s: pipeline ready", name);
    return true;
}

static bool init_cs_vis(reshade::api::device *dev)
{
    // Lossless packing verified on EID 11065 VS/PS: bits [3:1] of SV_Target0 are always 000.
    static const char *kHlsl =
        "Texture2DMS<uint> src : register(t0);\n"
        "RWTexture2D<uint> dst : register(u0);\n"
        "[numthreads(8, 8, 1)]\n"
        "void main(uint3 id : SV_DispatchThreadID)\n"
        "{\n"
        "    uint w, h, s;\n"
        "    src.GetDimensions(w, h, s);\n"
        "    if (id.x >= w || id.y >= h) return;\n"
        "    uint v0 = src.Load(int2(id.xy), 0);\n"
        "    uint uniq = 1u;\n"
        "    if (s > 1u)\n"
        "    {\n"
        "        uint v1 = src.Load(int2(id.xy), 1);\n"
        "        uint v2 = src.Load(int2(id.xy), min(2u, s - 1u));\n"
        "        uint v3 = src.Load(int2(id.xy), min(3u, s - 1u));\n"
        "        if (v1 != v0) uniq += 1u;\n"
        "        if (v2 != v0 && v2 != v1) uniq += 1u;\n"
        "        if (v3 != v0 && v3 != v1 && v3 != v2) uniq += 1u;\n"
        "    }\n"
        "    uint packedEdge = (min(uniq, 4u) - 1u) << 1;\n"
        "    dst[id.xy] = (v0 & 0xFFFFFFF1u) | packedEdge;\n"
        "}\n";
    return compile_unpack_cs(dev, g_csVis, "unpack_vis_r32u.hlsl", kHlsl);
}

static void init_gpu_timer(reshade::api::device *dev, uint64_t freq)
{
    if (g_timer.initAttempted) return;
    g_timer.initAttempted = true;
    if (!gpu_timing_enabled() || freq == 0)
    {
        logf("GPU timer disabled (env or zero freq)");
        return;
    }
    if (!dev->check_capability(reshade::api::device_caps::copy_query_heap_results))
    {
        logf("GPU timer skipped: copy_query_heap_results unsupported");
        return;
    }
    if (!dev->create_query_heap(reshade::api::query_type::timestamp, 6, &g_timer.heap) || !g_timer.heap.handle)
    {
        logf("GPU timer skipped: create_query_heap failed");
        return;
    }
    reshade::api::resource_desc bd(6 * sizeof(uint64_t), reshade::api::memory_heap::readback,
                                   reshade::api::resource_usage::copy_dest);
    if (!dev->create_resource(bd, nullptr, reshade::api::resource_usage::copy_dest, &g_timer.readback) ||
        !g_timer.readback.handle)
    {
        logf("GPU timer skipped: readback buffer create failed");
        dev->destroy_query_heap(g_timer.heap);
        g_timer.heap = { 0 };
        return;
    }
    g_timer.freq = freq;
    g_timer.ok = true;
    logf("GPU timer ready freq=%llu Hz", (unsigned long long)freq);
}

static Role classify_resource(const reshade::api::resource_desc &d, bool &inFrameBarrier, bool &needVisStatsCs)
{
    inFrameBarrier = false;
    needVisStatsCs = false;
    if (d.type != reshade::api::resource_type::texture_2d) return Role::Unknown;
    const uint32_t w = d.texture.width;
    const uint32_t h = d.texture.height;
    const auto f = d.texture.format;
    const uint16_t s = d.texture.samples;
    const uint16_t mip = d.texture.levels;
    const uint16_t arr = d.texture.depth_or_layers;

    // 1. Primary FloatZ linear depth pyramid anchor (persistent at frame-end)
    if (f == reshade::api::format::r16_float && s == 1 && mip >= 10 && arr == 1 &&
        w >= 960 && w <= 4096 && h >= 540 && h <= 2304 && w > h)
    {
        if (g_fullW != w || g_fullH != h)
        {
            g_fullW = w;
            g_fullH = h;
            logf("anchor full-res FloatZ = %ux%u (half=%ux%u qtr=%ux%u)",
                 g_fullW, g_fullH, g_fullW / 2, g_fullH / 2, g_fullW / 4, g_fullH / 4);
        }
        inFrameBarrier = false;
        return Role::FloatZ1920;
    }

    if (is_full_res(w, h))
    {
        // Full-res resolved screen-pixel motion vectors (prefer in-frame barrier; end-of-frame fallback if 0 barrier hits)
        if (f == reshade::api::format::r16g16_float && s == 1 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::Velocity1920;
        }
    }

    if (is_half_res(w, h))
    {
        // Visibility PrePass RT0 (4x MSAA R32_UINT -> CS unpack sample 0 + MSAA edge count)
        if (f == reshade::api::format::r32_uint && s == 4 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            needVisStatsCs = true;
            return Role::VisIdX4;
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
        // Software VRS 3-bit rate map (cs_vrs_with_vbr_batching)
        if (f == reshade::api::format::r8_uint && s == 1 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::VrsRate;
        }
        // VBR shading work-item queue (cs_vrs_with_vbr_batching, arr=3)
        if (f == reshade::api::format::r8_uint && s == 1 && mip == 1 && arr == 3)
        {
            inFrameBarrier = true;
            return Role::VbrQueueArr3;
        }
        // 4x MSAA R11G11B10 targets (tracked lazily; GPU resources allocated only for MAT_RT1 / FORWARD_X4)
        if (f == reshade::api::format::r11g11b10_float && s == 4 && mip == 1 && arr == 1)
        {
            inFrameBarrier = true;
            return Role::ColorX4;
        }
    }

    if (is_quarter_res(w, h) && f == reshade::api::format::r11g11b10_float && s == 1 && mip == 1 && arr == 1)
    {
        inFrameBarrier = true;
        return Role::FogQuarter;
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
    c.gpuInitialized = false;
}

static void reset_capture_slot(Capture &c)
{
    c.res = { 0 };
    c.desc = {};
    c.role = Role::Unknown;
    c.inFrameBarrier = false;
    c.msaa = false;
    c.needVisStatsCs = false;
    c.gpuInitialized = false;
    c.msaaCopy = { 0 };
    c.msaaSrv = { 0 };
    c.resolveTex = { 0 };
    c.uavView = { 0 };
    c.dumpLayers = 1;
    for (int i = 0; i < 4; ++i) c.readback[i] = { 0 };
    c.ready = false;
    c.failed = false;
    c.slot = 0;
    c.lastStagedPresent = 0;
    c.hasStaged = false;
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
    if (c.failed || !dev || !c.res.handle) return false;
    if (!is_captured_role(c.role)) return false;

    const auto &desc = c.desc;
    // Compress 4-layer 2x2 interleaved half-res targets (width >= 800) to slice 0 (4x smaller)
    if (!c.msaa && desc.texture.depth_or_layers == 4)
        c.dumpLayers = (desc.texture.width >= 800) ? 1u : 4u;
    else if (!c.msaa && desc.texture.depth_or_layers == 3)
        c.dumpLayers = 3u;
    else
        c.dumpLayers = 1u;

    reshade::api::resource_desc rd(desc.texture.width, desc.texture.height, 1, 1,
                                   desc.texture.format, 1,
                                   reshade::api::memory_heap::readback,
                                   reshade::api::resource_usage::copy_dest);
    for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
    {
        if (!dev->create_resource(rd, nullptr, reshade::api::resource_usage::copy_dest, &c.readback[sl]) || !c.readback[sl].handle)
        {
            logf("ERR readback[%u] create role=%s slot=%u %ux%u fmt=%u", sl, role_name(c.role), c.slot,
                 desc.texture.width, desc.texture.height, (unsigned)desc.texture.format);
            c.failed = true;
            g_failedRes.insert(c.res.handle);
            destroy_capture_gpu(dev, c);
            return false;
        }
    }

    if (c.msaa)
    {
        bool useCs = c.needVisStatsCs;
        auto msUsage = reshade::api::resource_usage::render_target |
                       reshade::api::resource_usage::copy_dest |
                       (useCs ? reshade::api::resource_usage::shader_resource
                              : reshade::api::resource_usage::resolve_source);
        reshade::api::resource_desc md(desc.texture.width, desc.texture.height, 1, 1,
                                       desc.texture.format, desc.texture.samples,
                                       reshade::api::memory_heap::default_, msUsage);
        if (!dev->create_resource(md, nullptr, reshade::api::resource_usage::copy_dest, &c.msaaCopy) || !c.msaaCopy.handle)
        {
            logf("ERR msaaCopy create role=%s slot=%u fmt=%u s=%u", role_name(c.role), c.slot,
                 (unsigned)desc.texture.format, desc.texture.samples);
            c.failed = true;
            g_failedRes.insert(c.res.handle);
            destroy_capture_gpu(dev, c);
            return false;
        }

        auto rUsage = useCs
            ? (reshade::api::resource_usage::unordered_access | reshade::api::resource_usage::copy_source)
            : (reshade::api::resource_usage::resolve_dest | reshade::api::resource_usage::render_target | reshade::api::resource_usage::copy_source);
        auto rInit = useCs ? reshade::api::resource_usage::unordered_access : reshade::api::resource_usage::resolve_dest;
        reshade::api::resource_desc rtd(desc.texture.width, desc.texture.height, 1, 1,
                                        desc.texture.format, 1,
                                        reshade::api::memory_heap::default_, rUsage);
        if (!dev->create_resource(rtd, nullptr, rInit, &c.resolveTex) || !c.resolveTex.handle)
        {
            logf("ERR resolveTex create role=%s slot=%u", role_name(c.role), c.slot);
            c.failed = true;
            g_failedRes.insert(c.res.handle);
            destroy_capture_gpu(dev, c);
            return false;
        }

        if (useCs)
        {
            reshade::api::resource_view_desc srvd(reshade::api::resource_view_type::texture_2d_multisample,
                                                  desc.texture.format, 0, 1, 0, 1);
            if (!dev->create_resource_view(c.msaaCopy, reshade::api::resource_usage::shader_resource, srvd, &c.msaaSrv) || !c.msaaSrv.handle)
            {
                logf("ERR msaaSrv create role=%s slot=%u", role_name(c.role), c.slot);
                c.failed = true;
                g_failedRes.insert(c.res.handle);
                destroy_capture_gpu(dev, c);
                return false;
            }
            reshade::api::resource_view_desc uavd(reshade::api::resource_view_type::texture_2d,
                                                  desc.texture.format, 0, 1, 0, 1);
            if (!dev->create_resource_view(c.resolveTex, reshade::api::resource_usage::unordered_access, uavd, &c.uavView) || !c.uavView.handle)
            {
                logf("ERR uavView create role=%s slot=%u", role_name(c.role), c.slot);
                c.failed = true;
                g_failedRes.insert(c.res.handle);
                destroy_capture_gpu(dev, c);
                return false;
            }
        }
    }

    c.gpuInitialized = true;
    logf("gpu-init slot=%u role=%s res=%llu %ux%u fmt=%u s=%u layers=%u",
         c.slot, role_name(c.role), (unsigned long long)c.res.handle,
         desc.texture.width, desc.texture.height, (unsigned)desc.texture.format,
         desc.texture.samples, c.dumpLayers);
    return true;
}

// Caller MUST hold unique_lock on g_rwMutex
static Capture *ensure_capture_locked(reshade::api::device *dev, reshade::api::resource res,
                                      const reshade::api::resource_desc &desc,
                                      reshade::api::resource_usage initial_state = reshade::api::resource_usage::undefined)
{
    auto it = g_resToIdx.find(res.handle);
    if (it != g_resToIdx.end())
        return &g_caps[it->second];
    if (g_failedRes.find(res.handle) != g_failedRes.end())
        return nullptr;

    bool inFrame = false, needVis = false;
    Role role = classify_resource(desc, inFrame, needVis);
    if (role == Role::Unknown) return nullptr;

    size_t idx = kMaxCaps;
    for (size_t i = 0; i < kMaxCaps; ++i)
    {
        if (!g_caps[i].ready && g_caps[i].res.handle == 0)
        {
            idx = i;
            break;
        }
    }
    if (idx >= kMaxCaps) return nullptr;

    Capture &c = g_caps[idx];
    reset_capture_slot(c);
    c.res = res;
    c.desc = desc;
    c.role = role;
    c.inFrameBarrier = inFrame;
    c.msaa = desc.texture.samples > 1;
    c.needVisStatsCs = needVis;
    c.dumpLayers = (!c.msaa && desc.texture.depth_or_layers == 3) ? 3u : 1u;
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

static bool is_depth_fmt(reshade::api::format f)
{
    return f == reshade::api::format::d16_unorm ||
           f == reshade::api::format::d24_unorm_s8_uint ||
           f == reshade::api::format::d32_float ||
           f == reshade::api::format::d32_float_s8_uint ||
           f == reshade::api::format::r16_typeless ||
           f == reshade::api::format::r32_g8_typeless;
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
    e.isDepth = is_depth_fmt(f);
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
        (is_half_res(desc.texture.width, desc.texture.height) ||
         is_full_res(desc.texture.width, desc.texture.height)) &&
        g_resLog < 120)
    {
        ++g_resLog;
        logf("resScene res=%llu %ux%u fmt=%u s=%u mip=%u arr=%u init=0x%x",
             (unsigned long long)res.handle, desc.texture.width, desc.texture.height,
             (unsigned)desc.texture.format, desc.texture.samples,
             desc.texture.levels, desc.texture.depth_or_layers, (unsigned)initial_state);
    }
    if (dev)
        ensure_capture_locked(dev, res, desc, initial_state);
}

static void on_destroy_resource(reshade::api::device *dev, reshade::api::resource res)
{
    std::unique_lock<std::shared_mutex> lock(g_rwMutex);
    g_rtInv.erase(res.handle);
    g_failedRes.erase(res.handle);
    if (g_primaryMatRt0 == res.handle) g_primaryMatRt0 = 0;
    if (g_primaryMatRt1 == res.handle) g_primaryMatRt1 = 0;

    // Remove stale view-cache entries pointing to this resource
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
        if (it != g_viewToRes.end())
            return it->second;
    }
    auto r = dev->get_resource_from_view(rv);
    if (!r.handle) return 0;
    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
    if (g_viewToRes.size() >= 4096)
        g_viewToRes.clear();
    g_viewToRes[rv.handle] = r.handle;
    return r.handle;
}

static void tag_mrt_signature(reshade::api::device *dev, uint32_t count, const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    if (!dev) return;

    // Fast Shadow DSV check (no desc query once cached)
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
                if (dd.texture.width >= 1024 && dd.texture.width == dd.texture.height)
                {
                    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
                    if (g_shadowDsvs.size() >= 512) g_shadowDsvs.clear();
                    g_shadowDsvs.insert(dsv.handle);
                    g_curPhase.store((uint32_t)PhaseTag::Shadow, std::memory_order_relaxed);
                }
            }
        }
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

    // Fast read-only phase & promotion check under shared lock
    bool needPromote = false;
    {
        std::shared_lock<std::shared_mutex> rlock(g_rwMutex);
        auto it0 = rHandles[0] ? g_resToIdx.find(rHandles[0]) : g_resToIdx.end();
        auto it1 = (count >= 2 && rHandles[1]) ? g_resToIdx.find(rHandles[1]) : g_resToIdx.end();

        if (it0 == g_resToIdx.end() && it1 == g_resToIdx.end())
        {
            g_curPhase.store((uint32_t)PhaseTag::Other, std::memory_order_relaxed);
            return;
        }

        if (count >= 2 && validCount >= 2 && it0 != g_resToIdx.end() && it1 != g_resToIdx.end() && rHandles[0] != rHandles[1])
        {
            const Capture &c0 = g_caps[it0->second];
            const Capture &c1 = g_caps[it1->second];
            if (c0.role == Role::VisIdX4)
            {
                g_curPhase.store((uint32_t)PhaseTag::Prepass, std::memory_order_relaxed);
                return;
            }
            if (c0.desc.texture.format == reshade::api::format::r11g11b10_float && c0.msaa &&
                c1.desc.texture.format == reshade::api::format::r11g11b10_float && c1.msaa &&
                c0.desc.texture.width == c1.desc.texture.width && c0.desc.texture.height == c1.desc.texture.height &&
                is_half_res(c0.desc.texture.width, c0.desc.texture.height))
            {
                if (c0.role == Role::MatRt0 && c1.role == Role::MatRt1)
                {
                    g_curPhase.store((uint32_t)PhaseTag::Opaque, std::memory_order_relaxed);
                    return;
                }
                if (c0.role == Role::ForwardX4)
                {
                    g_curPhase.store((uint32_t)PhaseTag::Trans, std::memory_order_relaxed);
                    return;
                }
                needPromote = true;
            }
        }
        else if (validCount == 1 && it0 != g_resToIdx.end())
        {
            g_curPhase.store((uint32_t)PhaseTag::Other, std::memory_order_relaxed);
            return;
        }
    }

    if (!needPromote) return;

    // Rare first-time promotion path under unique lock
    std::unique_lock<std::shared_mutex> wlock(g_rwMutex);
    auto it0 = g_resToIdx.find(rHandles[0]);
    auto it1 = g_resToIdx.find(rHandles[1]);
    if (it0 == g_resToIdx.end() || it1 == g_resToIdx.end()) return;
    Capture &c0 = g_caps[it0->second];
    Capture &c1 = g_caps[it1->second];

    if (validCount == 2 && (g_primaryMatRt0 == 0 || g_primaryMatRt0 == rHandles[0]))
    {
        g_primaryMatRt0 = rHandles[0];
        g_primaryMatRt1 = rHandles[1];
        g_curPhase.store((uint32_t)PhaseTag::Opaque, std::memory_order_relaxed);
        if (c0.role != Role::MatRt0)
        {
            c0.role = Role::MatRt0;
            c0.rtvSig = "dual_mrt_rt0";
            logf("role-tag slot=%u res=%llu -> MAT_RT0 (no readback)", c0.slot, (unsigned long long)rHandles[0]);
        }
        if (c1.role != Role::MatRt1)
        {
            c1.role = Role::MatRt1;
            c1.rtvSig = "dual_mrt_rt1";
            init_capture_gpu_locked(dev, c1);
            logf("role-tag slot=%u res=%llu -> MAT_RT1", c1.slot, (unsigned long long)rHandles[1]);
        }
    }
    else if (rHandles[0] != g_primaryMatRt0 && g_primaryMatRt0 != 0)
    {
        g_curPhase.store((uint32_t)PhaseTag::Trans, std::memory_order_relaxed);
        if (c0.role != Role::ForwardX4 && c0.role != Role::MatRt0)
        {
            c0.role = Role::ForwardX4;
            c0.rtvSig = "forward_mrt_rt0";
            init_capture_gpu_locked(dev, c0);
            logf("role-tag slot=%u res=%llu -> FORWARD_X4", c0.slot, (unsigned long long)rHandles[0]);
        }
    }
}

static bool on_draw(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    g_cntDraw.fetch_add(1, std::memory_order_relaxed);
    auto ph = (PhaseTag)g_curPhase.load(std::memory_order_relaxed);
    if (ph == PhaseTag::Shadow) g_cntShadowDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Prepass) g_cntPrepassDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Opaque) g_cntOpaqueDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Trans) g_cntTransDraws.fetch_add(1, std::memory_order_relaxed);
    return false;
}

static bool on_draw_indexed(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, int32_t, uint32_t)
{
    if (!g_sampleDraws.load(std::memory_order_relaxed)) return false;
    g_cntDrawIndexed.fetch_add(1, std::memory_order_relaxed);
    auto ph = (PhaseTag)g_curPhase.load(std::memory_order_relaxed);
    if (ph == PhaseTag::Shadow) g_cntShadowDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Prepass) g_cntPrepassDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Opaque) g_cntOpaqueDraws.fetch_add(1, std::memory_order_relaxed);
    else if (ph == PhaseTag::Trans) g_cntTransDraws.fetch_add(1, std::memory_order_relaxed);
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
    auto ph = (PhaseTag)g_curPhase.load(std::memory_order_relaxed);
    if (ph == PhaseTag::Shadow) g_cntShadowDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Prepass) g_cntPrepassDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Opaque) g_cntOpaqueDraws.fetch_add(add, std::memory_order_relaxed);
    else if (ph == PhaseTag::Trans) g_cntTransDraws.fetch_add(add, std::memory_order_relaxed);
    return false;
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

        if ((curPresent - c.lastStagedPresent) < kSlotMinInterval || c.readyToMap || c.hasStaged)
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
        if (c.msaa)
        {
            if (c.msaaCopy.handle)
            {
                cl->copy_resource(c.res, c.msaaCopy);
                c.hasStaged = true;
                c.lastStagedPresent = curPresent;
                cl->barrier(c.res, reshade::api::resource_usage::copy_source, new_s);
                // keep inFlight = true until on_render_technique + on_reshade_present finish
                continue;
            }
            refund_stage_budget();
            cl->barrier(c.res, reshade::api::resource_usage::copy_source, new_s);
            c.inFlight.store(false, std::memory_order_release);
        }
        else
        {
            const uint32_t mipCount = c.desc.texture.levels > 0 ? c.desc.texture.levels : 1;
            for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
            {
                if (c.readback[sl].handle)
                    cl->copy_texture_region(c.res, sl * mipCount, nullptr, c.readback[sl], 0, nullptr);
            }
            c.copiedPresent = curPresent;
            c.copiedFrame = g_frame.load(std::memory_order_relaxed);
            c.lastStagedPresent = curPresent;
            c.readyToMap = true;
            cl->barrier(c.res, reshade::api::resource_usage::copy_source, new_s);
            // keep inFlight = true until on_reshade_present retires the map
        }
    }
}

static void dispatch_unpack_cs(reshade::api::command_list *cl, const UnpackCs &cs, Capture &c, uint32_t curPresent, uint32_t curFrame)
{
    cl->barrier(c.msaaCopy, reshade::api::resource_usage::copy_dest,
                reshade::api::resource_usage::shader_resource_non_pixel);
    cl->bind_pipeline(reshade::api::pipeline_stage::compute_shader, cs.pipe);

    reshade::api::descriptor_table_update u0 = {};
    u0.binding = 0;
    u0.count = 1;
    u0.type = reshade::api::descriptor_type::shader_resource_view;
    u0.descriptors = &c.msaaSrv;
    cl->push_descriptors(reshade::api::shader_stage::compute, cs.layout, 0, u0);

    reshade::api::descriptor_table_update u1 = {};
    u1.binding = 1;
    u1.count = 1;
    u1.type = reshade::api::descriptor_type::unordered_access_view;
    u1.descriptors = &c.uavView;
    cl->push_descriptors(reshade::api::shader_stage::compute, cs.layout, 1, u1);

    cl->dispatch((c.desc.texture.width + 7) / 8, (c.desc.texture.height + 7) / 8, 1);

    cl->barrier(c.msaaCopy, reshade::api::resource_usage::shader_resource_non_pixel,
                reshade::api::resource_usage::copy_dest);
    cl->barrier(c.resolveTex, reshade::api::resource_usage::unordered_access,
                reshade::api::resource_usage::copy_source);
    cl->copy_texture_region(c.resolveTex, 0, nullptr, c.readback[0], 0, nullptr);
    cl->barrier(c.resolveTex, reshade::api::resource_usage::copy_source,
                reshade::api::resource_usage::unordered_access);

    c.hasStaged = false;
    c.copiedPresent = curPresent;
    c.copiedFrame = curFrame;
    c.readyToMap = true;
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
        if (rw > 0 && rh > 0) { g_outW = rw; g_outH = rh; }
    }

    uint32_t tSlot = g_timer.slotIdx;
    bool timingThis = g_timer.ok && !g_timer.hasPending[tSlot];
    if (timingThis)
        cl->end_query(g_timer.heap, reshade::api::query_type::timestamp, tSlot * 2);

    const uint32_t n = g_capCount.load(std::memory_order_relaxed);
    int processed = 0;
    for (uint32_t i = 0; i < n; ++i)
    {
        Capture &c = g_caps[i];
        if (!c.ready || c.failed || !c.gpuInitialized || !is_captured_role(c.role)) continue;

        if (c.msaa && c.hasStaged && !c.readyToMap)
        {
            if (c.needVisStatsCs)
            {
                if (!init_cs_vis(dev))
                {
                    c.hasStaged = false;
                    c.inFlight.store(false, std::memory_order_release);
                    continue;
                }
                dispatch_unpack_cs(cl, g_csVis, c, curPresent, curFrame);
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
                c.copiedPresent = curPresent;
                c.copiedFrame = curFrame;
                c.readyToMap = true;
                ++processed;
            }
            else
            {
                c.hasStaged = false;
                c.inFlight.store(false, std::memory_order_release);
            }
            continue;
        }

        // End-of-frame persistent targets (FloatZ1920, and Velocity1920 fallback if 0 barrier hits) obey round-robin target role
        bool allowEndFrame = !c.inFrameBarrier || (c.role == Role::Velocity1920 && c.barrierHits.load(std::memory_order_relaxed) == 0);
        if (allowEndFrame && !c.inFlight.load(std::memory_order_relaxed) &&
            curPresent >= 30 && (uint32_t)c.role == g_targetRole.load(std::memory_order_relaxed) &&
            (curPresent - c.lastStagedPresent) >= kSlotMinInterval)
        {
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
            cl->copy_texture_region(c.res, 0, nullptr, c.readback[0], 0, nullptr);
            cl->barrier(c.res, reshade::api::resource_usage::copy_source, cur);
            c.lastStagedPresent = curPresent;
            c.copiedPresent = curPresent;
            c.copiedFrame = curFrame;
            c.readyToMap = true;
            ++processed;
        }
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
        logf("technique frame=%u present=%u caps=%u processed=%d addon_gpu=%.3fms",
             curFrame, curPresent, n, processed, g_timer.lastAddonGpuMs);
}

// Caller MUST hold shared/unique lock on g_rwMutex
static void queue_manifest_locked(uint32_t curPresent, uint32_t curFrame)
{
    char tmpPath[MAX_PATH];
    char finalPath[MAX_PATH];
    sprintf_s(tmpPath, "%s\\manifest.json.tmp", g_outDir);
    sprintf_s(finalPath, "%s\\manifest.json", g_outDir);

    std::string s;
    s.reserve(4096);
    char hdr[512];
    sprintf_s(hdr,
              "{\n  \"version\": 3,\n  \"present\": %u,\n  \"frame\": %u,\n  \"full_w\": %u,\n  \"full_h\": %u,\n  \"out_w\": %u,\n  \"out_h\": %u,\n  \"updated_ms\": %llu,\n  \"slots\": [\n",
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
                  "\"layers\": %u, \"layers_dumped\": %u, \"pitch\": %u, "
                  "\"in_frame\": %s, \"frame\": %u, \"present\": %u, \"epoch_ms\": %llu, "
                  "\"barrier_hits\": %u, \"barrier_order\": %u, \"rtv_sig\": \"%s\", \"file\": \"%s\"}",
                  c.slot, role_name(c.role), (unsigned long long)c.res.handle,
                  dw, dh, c.desc.texture.width, c.desc.texture.height,
                  (unsigned)c.desc.texture.format, c.desc.texture.samples,
                  c.desc.texture.levels, c.desc.texture.depth_or_layers,
                  c.dumpLayers, c.dumpPitch, c.inFrameBarrier ? "true" : "false",
                  c.dumpFrame, c.dumpPresent, (unsigned long long)c.dumpEpochMs,
                  c.barrierHits.load(std::memory_order_relaxed),
                  c.lastBarrierOrder.load(std::memory_order_relaxed),
                  c.rtvSig.c_str(), c.dumpFile.c_str());
        s += row;
    }
    s += "\n  ]\n}\n";
    enqueue_text_file(tmpPath, finalPath, s);
}

// Caller MUST hold shared/unique lock on g_rwMutex
static void queue_perf_json_locked(uint32_t curPresent)
{
    char tmpPath[MAX_PATH];
    char finalPath[MAX_PATH];
    sprintf_s(tmpPath, "%s\\perf.json.tmp", g_outDir);
    sprintf_s(finalPath, "%s\\perf.json", g_outDir);

    uint64_t totalRtBytes = 0;
    uint64_t total3dBytes = 0;
    uint32_t count3d = 0;
    uint32_t csmCascades = 0, csmW = 0, csmH = 0;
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
            if (e.isDepth && e.w >= 1024 && e.w == e.h && e.arr >= 3)
            {
                csmW = e.w; csmH = e.h; csmCascades = e.arr;
            }
        }
    }
    std::sort(topRts.begin(), topRts.end(), [](const RtInvEntry &a, const RtInvEntry &b) { return a.bytes > b.bytes; });
    std::sort(vol3d.begin(), vol3d.end(), [](const RtInvEntry &a, const RtInvEntry &b) { return a.bytes > b.bytes; });

    double scalePct = (g_outW > 0 && g_fullW > 0) ? (100.0 * (double)g_fullW / (double)g_outW) : 0.0;
    double fps = (g_lastFrameMs > 0.01) ? (1000.0 / g_lastFrameMs) : 0.0;

    std::string s;
    s.reserve(4096);
    char buf[1024];
    sprintf_s(buf,
              "{\n  \"version\": 3,\n  \"present\": %u,\n  \"updated_ms\": %llu,\n"
              "  \"full_w\": %u, \"full_h\": %u,\n  \"out_w\": %u, \"out_h\": %u,\n"
              "  \"upscale_pct\": %.1f,\n  \"frame_ms\": %.2f, \"fps\": %.1f,\n"
              "  \"gpu_timing_enabled\": %s, \"addon_gpu_ms\": %.4f,\n"
              "  \"draws\": %u, \"draws_indexed\": %u, \"dispatches\": %u, \"indirect\": %u,\n"
              "  \"shadow_draws\": %u, \"prepass_draws\": %u, \"opaque_draws\": %u, \"trans_draws\": %u,\n"
              "  \"csm_w\": %u, \"csm_h\": %u, \"csm_cascades\": %u,\n"
              "  \"rt_count\": %zu, \"rt_vram_mb\": %.2f,\n"
              "  \"probe_3d_count\": %u, \"probe_3d_vram_mb\": %.2f,\n  \"rt_top\": [\n",
              curPresent, (unsigned long long)epoch_ms(),
              g_fullW, g_fullH, g_outW, g_outH, scalePct, g_lastFrameMs, fps,
              g_timer.ok ? "true" : "false", g_timer.lastAddonGpuMs,
              g_lastDraw, g_lastDrawIndexed, g_lastDispatch, g_lastIndirect,
              g_lastShadowDraws, g_lastPrepassDraws, g_lastOpaqueDraws, g_lastTransDraws,
              csmW, csmH, csmCascades,
              topRts.size(), totalRtBytes / (1024.0 * 1024.0),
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

    // Reset staggered GPU copy budget with round-robin target role (2 copies on 1 out of 4 frames)
    if (curPresent >= 30 && (curPresent % kStageEveryNFrames) == 0)
    {
        Role target = kCapturedRoles[(curPresent / kStageEveryNFrames) % 10];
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

    // Only latch counters if the just-completed frame was sampled
    if (g_sampleDraws.load(std::memory_order_relaxed))
    {
        g_lastDraw = g_cntDraw.exchange(0, std::memory_order_relaxed);
        g_lastDrawIndexed = g_cntDrawIndexed.exchange(0, std::memory_order_relaxed);
        g_lastDispatch = g_cntDispatch.exchange(0, std::memory_order_relaxed);
        g_lastIndirect = g_cntIndirect.exchange(0, std::memory_order_relaxed);
        g_lastShadowDraws = g_cntShadowDraws.exchange(0, std::memory_order_relaxed);
        g_lastPrepassDraws = g_cntPrepassDraws.exchange(0, std::memory_order_relaxed);
        g_lastOpaqueDraws = g_cntOpaqueDraws.exchange(0, std::memory_order_relaxed);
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

    const uint32_t curPresent = g_present.load(std::memory_order_relaxed);

    // Retire completed GPU timestamp queries (>=3 presents old)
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
        if (!c.ready || !c.readyToMap || !c.readback[0].handle) continue;
        if (curPresent < c.copiedPresent + 3) continue;

        const uint32_t srcW = c.desc.texture.width;
        const uint32_t srcH = c.desc.texture.height;
        const uint32_t bpp = fmt_bpp(c.desc.texture.format);
        const bool downsample2x = ((c.role == Role::FloatZ1920 || c.role == Role::Velocity1920) &&
                                   srcW >= 1600 && srcH >= 800 && c.dumpLayers == 1);
        const uint32_t outW = downsample2x ? (srcW / 2) : srcW;
        const uint32_t outH = downsample2x ? (srcH / 2) : srcH;
        const uint32_t outPitch = outW * bpp;
        const size_t sliceBytes = (size_t)outPitch * outH;

        std::vector<uint8_t> tightBuf;
        tightBuf.resize(sliceBytes * c.dumpLayers);
        bool allOk = true;

        for (uint32_t sl = 0; sl < c.dumpLayers; ++sl)
        {
            reshade::api::subresource_data sd = {};
            if (!c.readback[sl].handle ||
                !dev->map_texture_region(c.readback[sl], 0, nullptr, reshade::api::map_access::read_only, &sd) ||
                !sd.data)
            {
                allOk = false;
                break;
            }
            const uint8_t *srcBase = static_cast<const uint8_t *>(sd.data);
            uint8_t *dstBase = tightBuf.data() + sliceBytes * sl;

            if (downsample2x)
            {
                if (bpp == 2)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint16_t *srow = reinterpret_cast<const uint16_t *>(srcBase + (size_t)(y * 2) * sd.row_pitch);
                        uint16_t *drow = reinterpret_cast<uint16_t *>(dstBase + (size_t)y * outPitch);
                        for (uint32_t x = 0; x < outW; ++x)
                            drow[x] = srow[x * 2];
                    }
                }
                else // bpp == 4 (R16G16_FLOAT)
                {
                    for (uint32_t y = 0; y < outH; ++y)
                    {
                        const uint32_t *srow = reinterpret_cast<const uint32_t *>(srcBase + (size_t)(y * 2) * sd.row_pitch);
                        uint32_t *drow = reinterpret_cast<uint32_t *>(dstBase + (size_t)y * outPitch);
                        for (uint32_t x = 0; x < outW; ++x)
                            drow[x] = srow[x * 2];
                    }
                }
            }
            else
            {
                for (uint32_t y = 0; y < outH; ++y)
                {
                    memcpy(dstBase + (size_t)y * outPitch,
                           srcBase + (size_t)y * sd.row_pitch,
                           outPitch);
                }
            }
            dev->unmap_texture_region(c.readback[sl], 0);
        }

        c.readyToMap = false;
        c.inFlight.store(false, std::memory_order_release);
        ++mappedCount;

        if (allOk)
        {
            char fname[128];
            sprintf_s(fname, "slot_%02u_%s_%ux%u_fmt%u.bin",
                      c.slot, role_name(c.role), outW, outH, (unsigned)c.desc.texture.format);
            char tmpPath[MAX_PATH];
            char dstPath[MAX_PATH];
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
            if (dumpLogCount < 48)
            {
                ++dumpLogCount;
                logf("async-dump slot=%u role=%s %ux%u (src %ux%u) fmt=%u layers=%u bytes=%zu present=%u",
                     c.slot, role_name(c.role), outW, outH, srcW, srcH,
                     (unsigned)c.desc.texture.format, c.dumpLayers, sliceBytes * c.dumpLayers, c.copiedPresent);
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
    auto tech = runtime->find_technique("CodLive.fx", "CodLiveNoop");
    logf("reloaded technique=%llu", (unsigned long long)tech.handle);
    if (tech.handle)
    {
        runtime->set_effects_state(true);
        runtime->set_technique_state(tech, true);
        g_techEnabled = true;
    }
}

extern "C" __declspec(dllexport) const char *NAME = "COD Live Performance Buffers v3.3";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Zero-stutter round-robin TA/Engine perf diagnostics: shared_mutex, target-role scheduler, 4x compress, async writer";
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
    logf("AddonInit v3.3 (Zero-Stutter + Round-Robin Role Scheduler) out=%s", g_outDir);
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
    logf("AddonUninit v3.3");
    stop_writer_thread();
    reshade::unregister_addon(self, runtime);
    std::lock_guard<std::mutex> lk(g_logMutex);
    if (g_log) { fclose(g_log); g_log = nullptr; }
}
