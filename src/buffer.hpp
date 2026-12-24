#pragma once
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
struct LabState {
    bool automated=false,ready=false,failed=false;
    int next=-1,current=-1,frame=0,save=-1,saved=-1;
#ifdef STUDIO
    const unsigned *atlas=nullptr;
    unsigned serial=0;
#endif
};
