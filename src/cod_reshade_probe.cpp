// Minimal ReShade addon probe for COD HQ.  Logs runtime/device/swapchain
// events to a file; performs no GPU work.
#include <windows.h>
#include <share.h>
#include <reshade.hpp>
#include <cstdio>
#include <cstdarg>

static FILE *g_log = nullptr;
static volatile LONG g_present = 0;
static volatile LONG g_draw = 0, g_bind = 0, g_pass = 0, g_create = 0, g_barrier = 0;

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

static void on_init_device(reshade::api::device *device)
{
    logf("init_device api=%d native=%llu", (int)device->get_api(), (unsigned long long)device->get_native());
}

static void on_init_swapchain(reshade::api::swapchain *sw, bool resize)
{
    logf("init_swapchain resize=%d hwnd=%p bb_count=%u", (int)resize, sw->get_hwnd(),
         sw->get_back_buffer_count());
}

static void on_init_effect_runtime(reshade::api::effect_runtime *runtime)
{
    logf("init_effect_runtime ptr=%p", (void *)runtime);
}

static void on_present(reshade::api::command_queue *queue, reshade::api::swapchain *sw,
                       const reshade::api::rect *, const reshade::api::rect *, uint32_t, const reshade::api::rect *)
{
    LONG n = InterlockedIncrement(&g_present);
    if (n == 1 || (n % 120) == 0)
        logf("present n=%ld queue=%p swapchain=%p draw=%ld bind=%ld pass=%ld create=%ld barrier=%ld",
             n, (void *)queue, (void *)sw, g_draw, g_bind, g_pass, g_create, g_barrier);
}

static void log_depth(reshade::api::effect_runtime *runtime, const char *tag);

static void on_bind_rt(reshade::api::command_list *cmd_list, uint32_t count,
                       const reshade::api::resource_view *rtvs, reshade::api::resource_view dsv)
{
    InterlockedIncrement(&g_bind);
    static uint64_t seen_dsv[64] = {};
    static int n_dsv = 0;
    static uint64_t seen_rtv[128] = {};
    static int n_rtv = 0;
    auto dev = cmd_list->get_device();
    if (!dev) return;
    if (dsv.handle)
    {
        bool known = false;
        for (int i = 0; i < n_dsv; ++i) if (seen_dsv[i] == dsv.handle) { known = true; break; }
        if (!known && n_dsv < 64)
        {
            seen_dsv[n_dsv++] = dsv.handle;
            auto res = dev->get_resource_from_view(dsv);
            if (res.handle)
            {
                auto d = dev->get_resource_desc(res);
                logf("dsv=%llu res=%llu %ux%u layers=%u fmt=%u samples=%u usage=0x%x",
                     (unsigned long long)dsv.handle, (unsigned long long)res.handle,
                     d.texture.width, d.texture.height, d.texture.depth_or_layers,
                     (unsigned) d.texture.format, d.texture.samples, (unsigned) d.usage);
            }
        }
    }
    for (uint32_t i = 0; i < count && i < 8; ++i)
    {
        if (!rtvs[i].handle) continue;
        bool known = false;
        for (int j = 0; j < n_rtv; ++j) if (seen_rtv[j] == rtvs[i].handle) { known = true; break; }
        if (!known && n_rtv < 128)
        {
            seen_rtv[n_rtv++] = rtvs[i].handle;
            auto res = dev->get_resource_from_view(rtvs[i]);
            if (res.handle)
            {
                auto d = dev->get_resource_desc(res);
                logf("rtv[%u]=%llu res=%llu %ux%u layers=%u fmt=%u samples=%u usage=0x%x",
                     i, (unsigned long long)rtvs[i].handle, (unsigned long long)res.handle,
                     d.texture.width, d.texture.height, d.texture.depth_or_layers,
                     (unsigned) d.texture.format, d.texture.samples, (unsigned) d.usage);
            }
        }
    }
}

static void log_views(reshade::api::device *dev, uint32_t count,
                      const reshade::api::resource_view *views, const char *kind)
{
    static uint64_t seen[256] = {};
    static int n_seen = 0;
    if (!dev) return;
    for (uint32_t i = 0; i < count; ++i)
    {
        if (!views[i].handle) continue;
        bool known = false;
        for (int j = 0; j < n_seen; ++j) if (seen[j] == views[i].handle) { known = true; break; }
        if (known || n_seen >= 256) continue;
        seen[n_seen++] = views[i].handle;
        auto res = dev->get_resource_from_view(views[i]);
        if (!res.handle) continue;
        auto d = dev->get_resource_desc(res);
        logf("%s[%u]=%llu res=%llu %ux%u layers=%u fmt=%u samples=%u usage=0x%x",
             kind, i, (unsigned long long)views[i].handle, (unsigned long long)res.handle,
             d.texture.width, d.texture.height, d.texture.depth_or_layers,
             (unsigned) d.texture.format, d.texture.samples, (unsigned) d.usage);
    }
}

static bool on_render_pass(reshade::api::command_list *cmd_list, uint32_t count,
                           const reshade::api::render_pass_render_target_desc *rts,
                           const reshade::api::render_pass_depth_stencil_desc *ds,
                           reshade::api::render_pass_flags)
{
    InterlockedIncrement(&g_pass);
    auto dev = cmd_list ? cmd_list->get_device() : nullptr;
    if (!dev) return false;
    if (ds && ds->view.handle)
    {
        reshade::api::resource_view v = ds->view;
        log_views(dev, 1, &v, "pass_dsv");
    }
    if (rts && count)
    {
        reshade::api::resource_view views[8] = {};
        uint32_t n = count < 8 ? count : 8;
        for (uint32_t i = 0; i < n; ++i) views[i] = rts[i].view;
        log_views(dev, n, views, "pass_rtv");
    }
    return false;
}

static bool on_draw(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, uint32_t)
{
    InterlockedIncrement(&g_draw);
    return false;
}

static bool on_draw_indexed(reshade::api::command_list *, uint32_t, uint32_t, uint32_t, int32_t, uint32_t)
{
    InterlockedIncrement(&g_draw);
    return false;
}

static bool on_create_resource(reshade::api::device *, reshade::api::resource_desc &, reshade::api::subresource_data *, reshade::api::resource_usage)
{
    InterlockedIncrement(&g_create);
    return false;
}

static void on_barrier(reshade::api::command_list *, uint32_t, const reshade::api::resource *, const reshade::api::resource_usage *, const reshade::api::resource_usage *)
{
    InterlockedIncrement(&g_barrier);
}

static bool g_probeEnabled = false;

static void on_reshade_present(reshade::api::effect_runtime *runtime)
{
    if (!g_probeEnabled)
    {
        auto tech = runtime->find_technique("CodProbe.fx", "CodProbe");
        if (tech.handle)
        {
            runtime->set_effects_state(true);
            runtime->set_technique_state(tech, true);
            g_probeEnabled = true;
            logf("enabled probe technique=%llu", (unsigned long long)tech.handle);
        }
    }
    static LONG n = 0;
    LONG c = InterlockedIncrement(&n);
    if (c == 1 || (c % 120) == 0)
    {
        uint32_t w = 0, h = 0;
        runtime->get_screenshot_width_and_height(&w, &h);
        logf("reshade_present n=%ld size=%ux%u", c, w, h);
        log_depth(runtime, "present");
    }
}

static void on_reloaded(reshade::api::effect_runtime *runtime)
{
    g_probeEnabled = false;
    logf("reshade_reloaded_effects runtime=%p", (void *)runtime);
}

static void on_render_technique(reshade::api::effect_runtime *runtime,
                                reshade::api::effect_technique technique,
                                reshade::api::command_list *,
                                reshade::api::resource_view,
                                reshade::api::resource_view)
{
    static LONG n = 0;
    LONG c = InterlockedIncrement(&n);
    if (c == 1 || (c % 240) == 0)
        log_depth(runtime, "technique");
}

static void log_depth(reshade::api::effect_runtime *runtime, const char *tag)
{
    auto var = runtime->find_texture_variable("CodProbe.fx", "DepthTex");
    if (!var.handle)
    {
        logf("%s depth var missing", tag);
        return;
    }
    reshade::api::resource_view srv = { 0 }, srgb = { 0 };
    runtime->get_texture_binding(var, &srv, &srgb);
    logf("%s depth var=%llu srv=%llu srgb=%llu", tag,
         (unsigned long long)var.handle, (unsigned long long)srv.handle,
         (unsigned long long)srgb.handle);
    if (!srv.handle) return;
    auto dev = runtime->get_device();
    if (!dev) { logf("%s no device", tag); return; }
    auto res = dev->get_resource_from_view(srv);
    if (!res.handle) { logf("%s no resource", tag); return; }
    auto desc = dev->get_resource_desc(res);
    logf("%s depth resource=%llu type=%u %ux%u layers=%u levels=%u fmt=%u samples=%u heap=%u usage=0x%x",
         tag, (unsigned long long)res.handle, (unsigned)desc.type,
         desc.texture.width, desc.texture.height, desc.texture.depth_or_layers,
         desc.texture.levels, (unsigned)desc.texture.format, desc.texture.samples,
         (unsigned)desc.heap, (unsigned)desc.usage);
}

extern "C" __declspec(dllexport) const char *NAME = "COD ReShade Probe";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Runtime probe for COD HQ";
extern "C" __declspec(dllexport) const char *AUTHOR = "COD_Reshade";

extern "C" __declspec(dllexport) BOOL AddonInit(HMODULE self, HMODULE runtime)
{
    char path[MAX_PATH];
    GetModuleFileNameA(nullptr, path, MAX_PATH);
    char *slash = strrchr(path, '\\');
    if (slash) slash[1] = 0;
    strcat_s(path, "reshade_probe.log");
    g_log = _fsopen(path, "a", _SH_DENYNO);
    logf("AddonInit self=%p runtime=%p exe=%s", (void *)self, (void *)runtime, path);
    if (!reshade::register_addon(self, runtime))
    {
        logf("register_addon failed");
        return FALSE;
    }
    reshade::register_event<reshade::addon_event::init_device>(on_init_device);
    reshade::register_event<reshade::addon_event::init_swapchain>(on_init_swapchain);
    reshade::register_event<reshade::addon_event::init_effect_runtime>(on_init_effect_runtime);
    reshade::register_event<reshade::addon_event::present>(on_present);
    reshade::register_event<reshade::addon_event::reshade_present>(on_reshade_present);
    reshade::register_event<reshade::addon_event::reshade_reloaded_effects>(on_reloaded);
    reshade::register_event<reshade::addon_event::reshade_render_technique>(on_render_technique);
    reshade::register_event<reshade::addon_event::bind_render_targets_and_depth_stencil>(on_bind_rt);
    reshade::register_event<reshade::addon_event::begin_render_pass>(on_render_pass);
    reshade::register_event<reshade::addon_event::draw>(on_draw);
    reshade::register_event<reshade::addon_event::draw_indexed>(on_draw_indexed);
    reshade::register_event<reshade::addon_event::create_resource>(on_create_resource);
    reshade::register_event<reshade::addon_event::barrier>(on_barrier);
    logf("AddonInit ok");
    return TRUE;
}

extern "C" __declspec(dllexport) void AddonUninit(HMODULE self, HMODULE runtime)
{
    logf("AddonUninit");
    reshade::unregister_addon(self, runtime);
    if (g_log) { fclose(g_log); g_log = nullptr; }
}
