#include "buffer.hpp"
#include <reshade.hpp>
#include <fstream>
#include <vector>
#include <string>

static LabState *state=nullptr;
#ifdef STUDIO
static std::vector<unsigned> previous;
static unsigned uploaded=0;
#endif
static void present(reshade::api::effect_runtime *rt) {
    auto tech=rt->find_technique("Overview.fx","BufferOverview");
    auto variable=rt->find_uniform_variable("Overview.fx","Channel");
    if (!tech.handle || !variable.handle) return;
    if(!state->ready){
        rt->set_effects_state(true);
        rt->set_technique_state(tech,true);
        state->ready=true;
    }
    if(state->next>=0) {
        int v=state->next;
        rt->set_uniform_value_int(variable,&v,1);
        state->next=-1;
    }
    rt->get_uniform_value_int(variable,&state->current,1);
    if(state->automated && state->save>=0) {
        unsigned w=0,h=0;
        rt->get_screenshot_width_and_height(&w,&h);
        if(w!=960 || h!=544) {state->failed=true;return;}
        std::vector<unsigned> pixels(w*h);
        if(!rt->capture_screenshot(pixels.data())) {state->failed=true;return;}
        std::ofstream f("reads/"+std::to_string(state->save)+".rgba",std::ios::binary);
        f.write(reinterpret_cast<char*>(pixels.data()),pixels.size()*4);
        if(!f)state->failed=true;
#ifdef STUDIO
        if(previous.empty() || uploaded+1!=state->serial){state->failed=true;return;}
        std::ofstream ref("reads/"+std::to_string(state->save)+".ref",std::ios::binary);
        ref.write((const char*)&uploaded,4);
        if(!state->current)ref.write((const char*)previous.data(),previous.size()*4);
        else {
            int k=state->current-1;
            for(int y=0;y<272;++y)
                ref.write((const char*)&previous[((k/6)*272+y)*2880+(k%6)*480],480*4);
        }
        if(!ref)state->failed=true;
#endif
        state->saved=state->save;
        state->save=-1;
    }
#ifdef STUDIO
    if(state->atlas){
        auto tex=rt->find_texture_variable("Overview.fx","Planes");
        if(!tex.handle){state->failed=true;return;}
        rt->update_texture(tex,2880,1088,state->atlas);
        if(state->automated)previous.assign(state->atlas,state->atlas+2880*1088);
        uploaded=state->serial;
    }
#endif
    ++state->frame;
}
#ifdef STUDIO
extern "C" __declspec(dllexport) const char *NAME="Material Studio Preview";
#else
extern "C" __declspec(dllexport) const char *NAME="Frame 2094 Offline Verification";
#endif
extern "C" __declspec(dllexport) BOOL AddonInit(HMODULE self,HMODULE runtime){
#ifdef STUDIO
    auto get=reinterpret_cast<LabState *(*)()>(GetProcAddress(GetModuleHandleW(nullptr),"GetStudioDemoV1"));
#else
    auto get=reinterpret_cast<LabState *(*)()>(GetProcAddress(GetModuleHandleW(nullptr),"GetLocalBufferLabV2"));
#endif
    if(!get || !(state=get()) || !reshade::register_addon(self,runtime))return FALSE;
    reshade::register_event<reshade::addon_event::reshade_present>(present);
    return TRUE;
}
extern "C" __declspec(dllexport) void AddonUninit(HMODULE self,HMODULE runtime){
    reshade::unregister_addon(self,runtime);
}
