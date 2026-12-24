// COD HQ live counter feed for the DXGI proxy.
// Wraps the TinecmaTool-wrapped factory/swapchain objects with per-object
// vtable copies and publishes the Present counter (the same frame number the
// TinecmaTool overlay shows) into Local\COD_HQLiveV1. Pixels are NOT read here:
// the external capture host publishes them (see cod_live_host.py). Keeping the
// proxy free of D3D12 work avoids the device-removal seen with an in-process
// readback queue on this build.
#pragma once

#include <dxgi1_4.h>
#include <stdint.h>
#include <string.h>

static const uint32_t kCodMagic = 0x56494C43u; // "CLIV" little-endian 'C','L','I','V'
static const uint32_t kCodVersion = 2;
static const uint32_t kCodHeaderBytes = 128;
static const char *kCodMapping = "Local\\COD_HQLiveV1";
static const char kCodSource[24] = "COD HQ";

#pragma pack(push, 1)
struct CodHeader
{
  uint32_t magic;
  uint32_t version;
  uint32_t serial;       // host pixel seqlock: odd while writing, even when stable
  uint32_t width;        // host published width (480)
  uint32_t height;       // host published height (272)
  uint32_t clientFrame;  // proxy Present counter (matches TinecmaTool overlay frame)
  uint32_t srcWidth;     // host capture source width
  uint32_t srcHeight;
  uint32_t format;       // host capture source format info
  uint32_t pid;          // game process id
  uint32_t flags;
  uint32_t pixelFrame;   // host: proxy clientFrame at capture time
  uint64_t publishTick;  // GetTickCount64 when host published pixels
  uint64_t presentTick;  // GetTickCount64 at last proxy Present
  uint64_t hostTick;     // GetTickCount64 host heartbeat
  char source[24];       // "COD HQ"
  char host[16];         // "CODHOST"
  char padding[16];
};
#pragma pack(pop)
static_assert(sizeof(CodHeader) == 128, "CodHeader must stay 128 bytes");

static CRITICAL_SECTION g_codLock;
static bool g_codLockReady = false;
static bool g_codConfigRead = false;
static bool g_codEnabled = true;
static volatile LONG g_codPresentCount = 0;
static HANDLE g_codSection = nullptr;
static uint8_t *g_codView = nullptr;
static void **g_factoryOrig = nullptr;
static void **g_factoryHook = nullptr;
static void **g_swapOrig = nullptr;
static void **g_swapHook = nullptr;

static void cod_Lock()
{
  if(g_codLockReady)
    EnterCriticalSection(&g_codLock);
}

static void cod_Unlock()
{
  if(g_codLockReady)
    LeaveCriticalSection(&g_codLock);
}

static bool cod_ReadFlag(const char *key, const char *def)
{
  char iniPath[MAX_PATH];
  sprintf_s(iniPath, "%s\\dxgi_proxy.ini", g_desktopDir);
  char buf[16] = "";
  GetPrivateProfileStringA("live", key, def, buf, sizeof(buf), iniPath);
  char liveIni[MAX_PATH];
  sprintf_s(liveIni, "%s\\cod_live.ini", g_desktopDir);
  if(GetFileAttributesA(liveIni) != INVALID_FILE_ATTRIBUTES)
  {
    char b2[16] = "";
    GetPrivateProfileStringA("live", key, buf, b2, sizeof(b2), liveIni);
    strcpy_s(buf, b2);
  }
  return !(buf[0] == '0' && buf[1] == '\0');
}

static bool cod_LiveEnabled()
{
  if(!g_codConfigRead)
  {
    g_codConfigRead = true;
    g_codEnabled = cod_ReadFlag("enable", "1");
    Log("[Live] enabled=%d (counter only; pixels from capture host)", g_codEnabled ? 1 : 0);
  }
  return g_codEnabled;
}

static bool cod_EnsureShared()
{
  if(g_codView)
    return true;
  const DWORD size = kCodHeaderBytes + 2u * 480u * 272u * 4u;
  g_codSection = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, kCodMapping);
  bool fresh = false;
  if(!g_codSection)
  {
    g_codSection = CreateFileMappingA(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, size, kCodMapping);
    fresh = g_codSection && GetLastError() != ERROR_ALREADY_EXISTS;
  }
  if(!g_codSection)
  {
    Log("[Live] shared section creation failed err=%lu", GetLastError());
    return false;
  }
  g_codView = (uint8_t *)MapViewOfFile(g_codSection, FILE_MAP_ALL_ACCESS, 0, 0, size);
  if(!g_codView)
  {
    Log("[Live] MapViewOfFile failed err=%lu", GetLastError());
    CloseHandle(g_codSection);
    g_codSection = nullptr;
    return false;
  }
  CodHeader *h = (CodHeader *)g_codView;
  if(fresh || h->magic != kCodMagic)
  {
    memset(h, 0, sizeof(CodHeader));
    h->magic = kCodMagic;
    h->version = kCodVersion;
    h->width = 480;
    h->height = 272;
    h->pid = g_pid;
    memcpy(h->source, kCodSource, sizeof(h->source));
  }
  return true;
}

// Hot path: no critical section, no OpenFileMapping, no GPU work. The view is
// mapped once in cod_AttachSwapChain (cold path); if that failed, a bounded
// retry every 300 Present calls is the only place that takes the cold lock.

// ---------------------------------------------------------------------------
// Factory / swapchain vtable hooks
// ---------------------------------------------------------------------------
typedef HRESULT(STDMETHODCALLTYPE * PFN_CreateSwapChain_t)(void *, IUnknown *, DXGI_SWAP_CHAIN_DESC *, IDXGISwapChain **);
typedef HRESULT(STDMETHODCALLTYPE * PFN_CreateSwapChainForHwnd_t)(void *, IUnknown *, HWND, const DXGI_SWAP_CHAIN_DESC1 *,
                                                                  const DXGI_SWAP_CHAIN_FULLSCREEN_DESC *, IDXGIOutput *,
                                                                  IDXGISwapChain1 **);
typedef HRESULT(STDMETHODCALLTYPE * PFN_CreateSwapChainForComposition_t)(void *, IUnknown *, const DXGI_SWAP_CHAIN_DESC1 *,
                                                                         IDXGIOutput *, IDXGISwapChain1 **);
typedef HRESULT(STDMETHODCALLTYPE * PFN_Present_t)(void *, UINT, UINT);
typedef HRESULT(STDMETHODCALLTYPE * PFN_Present1_t)(void *, UINT, UINT, const DXGI_PRESENT_PARAMETERS *);

static void cod_OnPresent(void *self);
static void cod_AttachSwapChain(IDXGISwapChain *sc);

static HRESULT STDMETHODCALLTYPE cod_CreateSwapChain(void *self, IUnknown *pDevice, DXGI_SWAP_CHAIN_DESC *pDesc,
                                                     IDXGISwapChain **ppSwapChain)
{
  HRESULT hr = ((PFN_CreateSwapChain_t)g_factoryOrig[10])(self, pDevice, pDesc, ppSwapChain);
  if(SUCCEEDED(hr) && ppSwapChain && *ppSwapChain)
    cod_AttachSwapChain(*ppSwapChain);
  return hr;
}

static HRESULT STDMETHODCALLTYPE cod_CreateSwapChainForHwnd(void *self, IUnknown *pDevice, HWND hwnd,
                                                            const DXGI_SWAP_CHAIN_DESC1 *pDesc,
                                                            const DXGI_SWAP_CHAIN_FULLSCREEN_DESC *pFullscreen,
                                                            IDXGIOutput *pRestrict, IDXGISwapChain1 **ppSwapChain)
{
  HRESULT hr = ((PFN_CreateSwapChainForHwnd_t)g_factoryOrig[15])(self, pDevice, hwnd, pDesc, pFullscreen, pRestrict, ppSwapChain);
  if(SUCCEEDED(hr) && ppSwapChain && *ppSwapChain)
    cod_AttachSwapChain(*ppSwapChain);
  return hr;
}

static HRESULT STDMETHODCALLTYPE cod_CreateSwapChainForComposition(void *self, IUnknown *pDevice,
                                                                   const DXGI_SWAP_CHAIN_DESC1 *pDesc,
                                                                   IDXGIOutput *pRestrict, IDXGISwapChain1 **ppSwapChain)
{
  HRESULT hr = ((PFN_CreateSwapChainForComposition_t)g_factoryOrig[24])(self, pDevice, pDesc, pRestrict, ppSwapChain);
  if(SUCCEEDED(hr) && ppSwapChain && *ppSwapChain)
    cod_AttachSwapChain(*ppSwapChain);
  return hr;
}

static HRESULT STDMETHODCALLTYPE cod_Present(void *self, UINT sync, UINT flags)
{
  HRESULT hr = ((PFN_Present_t)g_swapOrig[8])(self, sync, flags);
  if(!(flags & DXGI_PRESENT_TEST))
    cod_OnPresent(self);
  return hr;
}

static HRESULT STDMETHODCALLTYPE cod_Present1(void *self, UINT sync, UINT flags, const DXGI_PRESENT_PARAMETERS *params)
{
  HRESULT hr = ((PFN_Present1_t)g_swapOrig[22])(self, sync, flags, params);
  if(!(flags & DXGI_PRESENT_TEST))
    cod_OnPresent(self);
  return hr;
}

static void cod_OnPresent(void *self)
{
  (void)self;
  LONG frame = InterlockedIncrement((volatile LONG *)&g_codPresentCount);
  CodHeader *h = (CodHeader *)g_codView;
  if(h && h->magic == kCodMagic)
  {
    InterlockedExchange64((volatile LONG64 *)&h->presentTick, (LONG64)GetTickCount64());
    InterlockedExchange((volatile LONG *)&h->clientFrame, frame);
  }
  else if((frame % 300) == 0)
  {
    cod_Lock();
    cod_EnsureShared();
    cod_Unlock();
  }
  if(frame == 100)
    Log("[Live] present counter reached 100");
}

static void cod_AttachSwapChain(IDXGISwapChain *sc)
{
  if(!cod_LiveEnabled())
    return;
  if(!g_codLockReady)
  {
    InitializeCriticalSection(&g_codLock);
    g_codLockReady = true;
  }
  cod_Lock();
  void **vt = *(void ***)sc;
  if(g_swapHook && vt == g_swapHook)
  {
    cod_Unlock();
    return;
  }
  cod_EnsureShared();
  if(!g_swapOrig)
  {
    g_swapOrig = (void **)malloc(sizeof(void *) * 48);
    g_swapHook = (void **)malloc(sizeof(void *) * 48);
    if(!g_swapOrig || !g_swapHook)
    {
      cod_Unlock();
      return;
    }
    memcpy(g_swapOrig, vt, sizeof(void *) * 48);
    memcpy(g_swapHook, g_swapOrig, sizeof(void *) * 48);
    g_swapHook[8] = (void *)&cod_Present;
    g_swapHook[22] = (void *)&cod_Present1;
  }
  *(void ***)sc = g_swapHook;
  InterlockedExchange((volatile LONG *)&g_codPresentCount, 0);
  Log("[Live] swapchain hooked sc=%p", sc);
  cod_Unlock();
}

static void codlive_HookFactory(void *factory)
{
  if(!factory || !cod_LiveEnabled())
    return;
  if(!g_codLockReady)
  {
    InitializeCriticalSection(&g_codLock);
    g_codLockReady = true;
  }
  cod_Lock();
  void **vt = *(void ***)factory;
  if(g_factoryHook && vt == g_factoryHook)
  {
    cod_Unlock();
    return;
  }
  if(!g_factoryOrig)
  {
    g_factoryOrig = (void **)malloc(sizeof(void *) * 32);
    g_factoryHook = (void **)malloc(sizeof(void *) * 32);
    if(!g_factoryOrig || !g_factoryHook)
    {
      cod_Unlock();
      return;
    }
    memcpy(g_factoryOrig, vt, sizeof(void *) * 32);
    memcpy(g_factoryHook, g_factoryOrig, sizeof(void *) * 32);
    g_factoryHook[10] = (void *)&cod_CreateSwapChain;
    g_factoryHook[15] = (void *)&cod_CreateSwapChainForHwnd;
    g_factoryHook[24] = (void *)&cod_CreateSwapChainForComposition;
  }
  *(void ***)factory = g_factoryHook;
  static bool loggedFactory = false;
  if(!loggedFactory)
  {
    loggedFactory = true;
    Log("[Live] factory hooked factory=%p", factory);
  }
  cod_Unlock();
}
