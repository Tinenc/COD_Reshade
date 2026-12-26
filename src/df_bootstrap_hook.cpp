// DF_Reshade Bootstrap Child-Process Hook (x64)
// Injected into the unprotected stage-1 DeltaForceClient-Win64-Shipping.exe bootstrap process.
// Installs a 14-byte x64 inline hook on kernelbase!CreateProcessInternalW so that when the
// stage-1 bootstrap spawns the stage-2 protected DeltaForceClient-Win64-Shipping.exe, we add
// CREATE_SUSPENDED and inject ReShade64.dll using the creator's native pi.hProcess handle
// before the main thread runs a single instruction (and before InitD3DDevice).

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <cstdio>
#include <cstdarg>
#include <cstdint>
#include <cstring>
#include <cwctype>
#include <share.h>
#include <mutex>

namespace {

typedef BOOL(WINAPI *PFN_CREATE_PROCESS_INTERNAL_W)(
    HANDLE hUserToken,
    LPCWSTR lpApplicationName,
    LPWSTR lpCommandLine,
    LPSECURITY_ATTRIBUTES lpProcessAttributes,
    LPSECURITY_ATTRIBUTES lpThreadAttributes,
    BOOL bInheritHandles,
    DWORD dwCreationFlags,
    LPVOID lpEnvironment,
    LPCWSTR lpCurrentDirectory,
    LPSTARTUPINFOW lpStartupInfo,
    LPPROCESS_INFORMATION lpProcessInformation,
    PHANDLE hNewToken);

HMODULE g_self = nullptr;
FILE *g_log = nullptr;
std::mutex g_logMutex;

uint8_t *g_target = nullptr;
uint8_t g_origBytes[32] = {};
size_t g_patchLen = 0;
PFN_CREATE_PROCESS_INTERNAL_W g_trampoline = nullptr;

wchar_t g_reshadeDllPath[MAX_PATH] = {};

void logf(const char *fmt, ...)
{
    std::lock_guard<std::mutex> lk(g_logMutex);
    if (!g_log) return;
    SYSTEMTIME st;
    GetLocalTime(&st);
    fprintf(g_log, "[%02u:%02u:%02u.%03u pid=%lu] ",
            st.wHour, st.wMinute, st.wSecond, st.wMilliseconds, GetCurrentProcessId());
    va_list ap;
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

bool contains_ci(const wchar_t *haystack, const wchar_t *needle)
{
    if (!haystack || !needle || !*needle) return false;
    size_t nlen = wcslen(needle);
    for (const wchar_t *p = haystack; *p; ++p)
    {
        size_t i = 0;
        while (i < nlen && p[i] && towlower(p[i]) == towlower(needle[i])) ++i;
        if (i == nlen) return true;
    }
    return false;
}

bool is_target_game_process(LPCWSTR app, LPCWSTR cmd)
{
    const wchar_t *targets[] = {
        L"deltaforceclient-win64-shipping.exe",
        L"bhdclient-win64-shipping.exe",
    };
    for (const wchar_t *t : targets)
    {
        if (contains_ci(app, t) || contains_ci(cmd, t))
            return true;
    }
    return false;
}

size_t measure_safe_x64_prologue(const uint8_t *code, size_t minBytes, size_t maxBytes)
{
    size_t off = 0;
    while (off < minBytes && off < maxBytes)
    {
        uint8_t b0 = code[off];
        size_t len = 0;
        if (b0 >= 0x50 && b0 <= 0x57) {
            len = 1; // push r64
        } else if ((b0 == 0x40 || b0 == 0x41) && off + 1 < maxBytes &&
                   code[off + 1] >= 0x50 && code[off + 1] <= 0x57) {
            len = 2; // REX push r64
        } else if (b0 == 0xB8 && off + 5 <= maxBytes) {
            len = 5; // mov eax, imm32
        } else if (((b0 == 0x4C || b0 == 0x48) && off + 3 <= maxBytes &&
                    code[off + 1] == 0x8B && (code[off + 2] == 0xDC || code[off + 2] == 0xC4))) {
            len = 3; // mov r11/rax, rsp
        } else if (b0 == 0x48 && off + 4 <= maxBytes && code[off + 1] == 0x83 && code[off + 2] == 0xEC) {
            len = 4; // sub rsp, imm8
        } else if (b0 == 0x48 && off + 7 <= maxBytes && code[off + 1] == 0x81 && code[off + 2] == 0xEC) {
            len = 7; // sub rsp, imm32
        } else if (b0 == 0x48 && off + 5 <= maxBytes && code[off + 1] == 0x89 &&
                   (code[off + 2] == 0x5C || code[off + 2] == 0x74 || code[off + 2] == 0x7C ||
                    code[off + 2] == 0x4C || code[off + 2] == 0x54) && code[off + 3] == 0x24) {
            len = 5; // mov [rsp+disp8], r64
        } else if (b0 == 0x49 && off + 5 <= maxBytes && code[off + 1] == 0x83 && code[off + 2] == 0x63) {
            len = 5; // and qword ptr [r11+disp8], imm8
        } else {
            return 0;
        }
        if (off + len > maxBytes) return 0;
        off += len;
    }
    return off >= minBytes ? off : 0;
}

bool inject_dll_via_handle(HANDLE hProcess, HANDLE hThread, DWORD pid, const wchar_t *dllPath, const char *tag)
{
    size_t bytes = (wcslen(dllPath) + 1) * sizeof(wchar_t);
    LPVOID remoteMem = VirtualAllocEx(hProcess, nullptr, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remoteMem)
    {
        logf("[%s] VirtualAllocEx(pid=%lu) FAIL err=%lu", tag, pid, GetLastError());
        return false;
    }
    SIZE_T written = 0;
    if (!WriteProcessMemory(hProcess, remoteMem, dllPath, bytes, &written) || written != bytes)
    {
        logf("[%s] WriteProcessMemory(pid=%lu) FAIL err=%lu written=%zu/%zu", tag, pid, GetLastError(), written, bytes);
        VirtualFreeEx(hProcess, remoteMem, 0, MEM_RELEASE);
        return false;
    }
    HMODULE k32 = GetModuleHandleW(L"kernel32.dll");
    FARPROC loadLib = GetProcAddress(k32, "LoadLibraryW");
    if (!loadLib)
    {
        logf("[%s] GetProcAddress(LoadLibraryW) FAIL", tag);
        return false;
    }

    // Try CreateRemoteThread first (executes immediately while main thread is still suspended)
    DWORD tid = 0;
    HANDLE hRt = CreateRemoteThread(hProcess, nullptr, 0,
                                    reinterpret_cast<LPTHREAD_START_ROUTINE>(loadLib),
                                    remoteMem, 0, &tid);
    if (hRt)
    {
        DWORD wr = WaitForSingleObject(hRt, 15000);
        DWORD exitCode = 0;
        GetExitCodeThread(hRt, &exitCode);
        CloseHandle(hRt);
        logf("[%s] CreateRemoteThread(pid=%lu) OK tid=%lu wait=%lu hmod_low32=0x%08lX",
             tag, pid, tid, wr, exitCode);
        return (wr == WAIT_OBJECT_0 && exitCode != 0);
    }
    DWORD crtErr = GetLastError();
    logf("[%s] CreateRemoteThread(pid=%lu) FAIL err=%lu; trying QueueUserAPC...", tag, pid, crtErr);

    // Fallback: QueueUserAPC on suspended main thread (runs before entry point in LdrInitializeThunk)
    if (hThread)
    {
        DWORD apcOk = QueueUserAPC(reinterpret_cast<PAPCFUNC>(loadLib), hThread,
                                   reinterpret_cast<ULONG_PTR>(remoteMem));
        logf("[%s] QueueUserAPC(pid=%lu) ret=%lu err=%lu", tag, pid, apcOk, GetLastError());
        return apcOk != 0;
    }
    return false;
}

BOOL WINAPI CreateProcessInternalW_hook(
    HANDLE hUserToken,
    LPCWSTR lpApplicationName,
    LPWSTR lpCommandLine,
    LPSECURITY_ATTRIBUTES lpProcessAttributes,
    LPSECURITY_ATTRIBUTES lpThreadAttributes,
    BOOL bInheritHandles,
    DWORD dwCreationFlags,
    LPVOID lpEnvironment,
    LPCWSTR lpCurrentDirectory,
    LPSTARTUPINFOW lpStartupInfo,
    LPPROCESS_INFORMATION lpProcessInformation,
    PHANDLE hNewToken)
{
    if (!g_trampoline) return FALSE;

    static thread_local bool s_inHook = false;
    if (s_inHook)
    {
        return g_trampoline(hUserToken, lpApplicationName, lpCommandLine,
                            lpProcessAttributes, lpThreadAttributes, bInheritHandles,
                            dwCreationFlags, lpEnvironment, lpCurrentDirectory,
                            lpStartupInfo, lpProcessInformation, hNewToken);
    }

    s_inHook = true;
    bool target = is_target_game_process(lpApplicationName, lpCommandLine);

    char appA[260] = {};
    char cmdA[260] = {};
    if (lpApplicationName) WideCharToMultiByte(CP_UTF8, 0, lpApplicationName, -1, appA, sizeof(appA) - 1, nullptr, nullptr);
    if (lpCommandLine) WideCharToMultiByte(CP_UTF8, 0, lpCommandLine, -1, cmdA, sizeof(cmdA) - 1, nullptr, nullptr);
    logf("CreateProcessInternalW target=%d flags=0x%lX app='%s' cmd='%.180s'",
         target ? 1 : 0, dwCreationFlags, appA, cmdA);

    PROCESS_INFORMATION localPi = {};
    LPPROCESS_INFORMATION usePi = lpProcessInformation ? lpProcessInformation : &localPi;
    bool callerWantedSuspended = (dwCreationFlags & CREATE_SUSPENDED) != 0;
    DWORD callFlags = target ? (dwCreationFlags | CREATE_SUSPENDED) : dwCreationFlags;

    BOOL ok = g_trampoline(hUserToken, lpApplicationName, lpCommandLine,
                           lpProcessAttributes, lpThreadAttributes, bInheritHandles,
                           callFlags, lpEnvironment, lpCurrentDirectory,
                           lpStartupInfo, usePi, hNewToken);
    DWORD savedErr = GetLastError();

    if (ok && target)
    {
        logf("Spawned target child pid=%lu tid=%lu hProc=%p hThr=%p",
             usePi->dwProcessId, usePi->dwThreadId, usePi->hProcess, usePi->hThread);

        bool injected = false;
        if (g_reshadeDllPath[0] && GetFileAttributesW(g_reshadeDllPath) != INVALID_FILE_ATTRIBUTES)
        {
            injected = inject_dll_via_handle(usePi->hProcess, usePi->hThread, usePi->dwProcessId,
                                             g_reshadeDllPath, "native-handle");
            if (!injected)
            {
                HANDLE hOpen = OpenProcess(PROCESS_CREATE_THREAD | PROCESS_VM_OPERATION |
                                           PROCESS_VM_WRITE | PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
                                           FALSE, usePi->dwProcessId);
                if (hOpen)
                {
                    injected = inject_dll_via_handle(hOpen, usePi->hThread, usePi->dwProcessId,
                                                     g_reshadeDllPath, "open-process");
                    CloseHandle(hOpen);
                }
                else
                {
                    logf("[open-process] OpenProcess(pid=%lu) FAIL err=%lu", usePi->dwProcessId, GetLastError());
                }
            }
        }
        else
        {
            logf("ReShade64.dll missing!");
        }
        logf("Injection summary pid=%lu injected=%d", usePi->dwProcessId, injected ? 1 : 0);

        if (!callerWantedSuspended && usePi->hThread)
        {
            DWORD prevSuspend = ResumeThread(usePi->hThread);
            logf("ResumeThread(pid=%lu) prevCount=%lu", usePi->dwProcessId, prevSuspend);
        }
    }

    if (!lpProcessInformation && ok)
    {
        if (localPi.hProcess) CloseHandle(localPi.hProcess);
        if (localPi.hThread) CloseHandle(localPi.hThread);
    }

    SetLastError(savedErr);
    s_inHook = false;
    return ok;
}

void install_hook()
{
    HMODULE kbase = GetModuleHandleW(L"kernelbase.dll");
    if (!kbase) { logf("kernelbase.dll not loaded"); return; }
    uint8_t *target = reinterpret_cast<uint8_t *>(GetProcAddress(kbase, "CreateProcessInternalW"));
    if (!target) { logf("CreateProcessInternalW not found"); return; }

    const size_t kJumpSize = 14;
    size_t patchLen = measure_safe_x64_prologue(target, kJumpSize, sizeof(g_origBytes));
    if (patchLen < kJumpSize)
    {
        logf("Unrecognized prologue at %p: %02X %02X %02X %02X %02X %02X %02X %02X",
             target, target[0], target[1], target[2], target[3], target[4], target[5], target[6], target[7]);
        return;
    }

    uint8_t *tramp = reinterpret_cast<uint8_t *>(
        VirtualAlloc(nullptr, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE));
    if (!tramp) { logf("VirtualAlloc trampoline failed"); return; }

    memcpy(g_origBytes, target, patchLen);
    memcpy(tramp, target, patchLen);
    tramp[patchLen + 0] = 0xFF;
    tramp[patchLen + 1] = 0x25;
    tramp[patchLen + 2] = 0x00;
    tramp[patchLen + 3] = 0x00;
    tramp[patchLen + 4] = 0x00;
    tramp[patchLen + 5] = 0x00;
    uint64_t retAddr = reinterpret_cast<uint64_t>(target + patchLen);
    memcpy(tramp + patchLen + 6, &retAddr, sizeof(retAddr));

    DWORD oldProt = 0;
    if (!VirtualProtect(target, patchLen, PAGE_EXECUTE_READWRITE, &oldProt))
    {
        logf("VirtualProtect target failed err=%lu", GetLastError());
        VirtualFree(tramp, 0, MEM_RELEASE);
        return;
    }

    g_trampoline = reinterpret_cast<PFN_CREATE_PROCESS_INTERNAL_W>(tramp);
    g_patchLen = patchLen;
    g_target = target;

    uint8_t patch[32] = {};
    patch[0] = 0xFF;
    patch[1] = 0x25;
    patch[2] = 0x00;
    patch[3] = 0x00;
    patch[4] = 0x00;
    patch[5] = 0x00;
    uint64_t hookAddr = reinterpret_cast<uint64_t>(&CreateProcessInternalW_hook);
    memcpy(patch + 6, &hookAddr, sizeof(hookAddr));
    for (size_t i = kJumpSize; i < patchLen; ++i) patch[i] = 0x90;

    memcpy(target, patch, patchLen);
    DWORD dummy = 0;
    VirtualProtect(target, patchLen, oldProt, &dummy);
    FlushInstructionCache(GetCurrentProcess(), tramp, 64);
    FlushInstructionCache(GetCurrentProcess(), target, patchLen);

    logf("Hook installed on kernelbase!CreateProcessInternalW target=%p patchLen=%zu tramp=%p",
         target, patchLen, tramp);
}

void remove_hook()
{
    if (!g_target || g_patchLen == 0) return;
    DWORD oldProt = 0;
    if (VirtualProtect(g_target, g_patchLen, PAGE_EXECUTE_READWRITE, &oldProt))
    {
        memcpy(g_target, g_origBytes, g_patchLen);
        DWORD dummy = 0;
        VirtualProtect(g_target, g_patchLen, oldProt, &dummy);
        FlushInstructionCache(GetCurrentProcess(), g_target, g_patchLen);
    }
    g_target = nullptr;
    g_patchLen = 0;
}

void init_paths()
{
    wchar_t dir[MAX_PATH] = {};
    GetModuleFileNameW(g_self, dir, MAX_PATH);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) slash[1] = 0;

    // Log file next to DLL
    char logPath[MAX_PATH] = {};
    WideCharToMultiByte(CP_ACP, 0, dir, -1, logPath, MAX_PATH - 32, nullptr, nullptr);
    strcat_s(logPath, "df_bootstrap_hook.log");
    g_log = _fsopen(logPath, "a", _SH_DENYNO);

    // ReShade64.dll next to DLL
    wcscpy_s(g_reshadeDllPath, dir);
    wcscat_s(g_reshadeDllPath, L"ReShade64.dll");

    char rsA[MAX_PATH] = {};
    WideCharToMultiByte(CP_UTF8, 0, g_reshadeDllPath, -1, rsA, sizeof(rsA) - 1, nullptr, nullptr);
    logf("DfBootstrapHook64 attached; reshade='%s'", rsA);
}

} // namespace

BOOL WINAPI DllMain(HMODULE hMod, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH)
    {
        g_self = hMod;
        DisableThreadLibraryCalls(hMod);
        init_paths();
        install_hook();
    }
    else if (reason == DLL_PROCESS_DETACH)
    {
        remove_hook();
        logf("DfBootstrapHook64 detached");
        std::lock_guard<std::mutex> lk(g_logMutex);
        if (g_log) { fclose(g_log); g_log = nullptr; }
    }
    return TRUE;
}
