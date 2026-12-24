#define WIN32_LEAN_AND_MEAN
#include <Windows.h>
#include <string>
#include <fstream>
#include <cstdio>

// Load the matching Python ABI directly from the local replay installation.
int wmain(int argc, wchar_t **argv) {
    if (argc != 4) return 2;
    for (int n=0;GetFileAttributesW(L"output/replay_armed.flag")==INVALID_FILE_ATTRIBUTES;++n) {
        if (n==100) return 2;
        Sleep(50);
    }
    const std::wstring root = argv[1], paths = root + L"\\python36.zip;" + root;
    SetDllDirectoryW(root.c_str());
    HMODULE py = LoadLibraryW((root + L"\\python36.dll").c_str());
    if (!py) return 3;
    auto setpath = reinterpret_cast<void(*)(const wchar_t*)>(GetProcAddress(py,"Py_SetPath"));
    auto start = reinterpret_cast<void(*)()>(GetProcAddress(py,"Py_Initialize"));
    auto run = reinterpret_cast<int(*)(const char*,void*)>(GetProcAddress(py,"PyRun_SimpleStringFlags"));
    auto end = reinterpret_cast<int(*)()>(GetProcAddress(py,"Py_FinalizeEx"));
    if (!setpath || !start || !run || !end) return 4;
    setpath(paths.c_str());
    start();
    auto args = reinterpret_cast<void(*)(int,wchar_t**,int)>(GetProcAddress(py,"PySys_SetArgvEx"));
    if (!args) return 6;
    args(argc, argv, 0);
    int result = run("import os,sys\nsys.stdout = open('output/replay.log','w',encoding='utf8',buffering=1)\nsys.stderr = sys.stdout\nexec(compile(open('replay.py','rb').read(), 'replay.py', 'exec'))", nullptr);
    if (end()) return 5;
    std::ofstream("output/complete.flag") << result;
    return result ? 10 : 0;
}
