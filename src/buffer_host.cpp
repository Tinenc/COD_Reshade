#include "buffer.hpp"
#include <d3d12.h>
#include <dxgi1_4.h>
#include <wrl/client.h>
#include <fstream>
#include <stdexcept>
#include <string>
#include <cstdio>
using Microsoft::WRL::ComPtr;
static LabState lab;
static bool quit=false;
#ifdef STUDIO
extern "C" __declspec(dllexport) LabState *GetStudioDemoV1(){return &lab;}
#else
extern "C" __declspec(dllexport) LabState *GetLocalBufferLabV2(){return &lab;}
#endif
void check(HRESULT hr){ if(FAILED(hr)){fprintf(stderr,"HRESULT %08x\n",unsigned(hr));throw std::runtime_error("device failure");} }
#ifdef STUDIO
#include "studio.hpp"
#endif
LRESULT CALLBACK window(HWND h,UINT m,WPARAM w,LPARAM l){
    if(m==WM_CLOSE || (m==WM_KEYDOWN && w==VK_ESCAPE)){quit=true;return 0;}
    if(!lab.automated && m==WM_KEYDOWN) {
        if(w==VK_LEFT)lab.next=(lab.current+24)%25;
        if(w==VK_RIGHT)lab.next=(lab.current+1)%25;
        if(w=='0'||w==VK_BACK)lab.next=0;
    }
    if(!lab.automated && m==WM_LBUTTONDBLCLK && lab.current==0){
        constexpr int tiles[]={1,15,16,17,13,0,0,18,14,0,0,8,12,9,7,5};
        int idx=LOWORD(l)/240+(HIWORD(l)/136)*4;
        if(idx<16)lab.next=tiles[idx];
    }
    return DefWindowProcW(h,m,w,l);
}
int render(){
    const auto inst=GetModuleHandleW(nullptr);
    WNDCLASSW wc{};wc.style=CS_DBLCLKS;wc.lpfnWndProc=window;wc.hInstance=inst;
    wc.lpszClassName=L"LocalBufferWindow";wc.hCursor=LoadCursor(nullptr,IDC_ARROW);
    RegisterClassW(&wc);
    DWORD style=WS_OVERLAPPED|WS_CAPTION|WS_SYSMENU|WS_MINIMIZEBOX;
    RECT r{0,0,960,544};AdjustWindowRect(&r,style,FALSE);
#ifdef STUDIO
    const wchar_t *title=L"Material Studio  |  D3D12 WARP  |  Home: ReShade   0: Overview   Esc: Exit";
#else
    const wchar_t *title=L"COD Buffer Lab  |  2094  |  Home: ReShade   0: Overview   Esc: Exit";
#endif
    HWND hwnd=CreateWindowW(wc.lpszClassName,title,style,
        CW_USEDEFAULT,CW_USEDEFAULT,r.right-r.left,r.bottom-r.top,nullptr,nullptr,inst,nullptr);
    if(!hwnd)return 10;
    if(!lab.automated)ShowWindow(hwnd,SW_SHOW);
    ComPtr<IDXGIFactory4> factory; ComPtr<IDXGIAdapter> warp;
    ComPtr<ID3D12Device> dev;ComPtr<ID3D12CommandQueue> q;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    check(factory->EnumWarpAdapter(IID_PPV_ARGS(&warp)));
    check(D3D12CreateDevice(warp.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&dev)));
#ifdef STUDIO
    Studio studio;
    studio.init(dev.Get());
    std::ofstream times("timing.csv");times<<"serial,ms\n";
#endif
    D3D12_COMMAND_QUEUE_DESC qd{};check(dev->CreateCommandQueue(&qd,IID_PPV_ARGS(&q)));
    DXGI_SWAP_CHAIN_DESC1 sc{};sc.Width=960;sc.Height=544;sc.Format=DXGI_FORMAT_R8G8B8A8_UNORM;
    sc.BufferCount=2;sc.BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT;sc.SampleDesc.Count=1;
    sc.SwapEffect=DXGI_SWAP_EFFECT_FLIP_DISCARD;
    ComPtr<IDXGISwapChain1> sw;check(factory->CreateSwapChainForHwnd(q.Get(),hwnd,&sc,nullptr,nullptr,&sw));
    ComPtr<IDXGISwapChain3> swap;check(sw.As(&swap));
    D3D12_DESCRIPTOR_HEAP_DESC hd{};hd.Type=D3D12_DESCRIPTOR_HEAP_TYPE_RTV;hd.NumDescriptors=2;
    ComPtr<ID3D12DescriptorHeap> heap;check(dev->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&heap)));
    D3D12_CPU_DESCRIPTOR_HANDLE rt[2];ComPtr<ID3D12Resource> back[2];
    for(UINT i=0;i<2;++i){
        check(swap->GetBuffer(i,IID_PPV_ARGS(&back[i])));
        rt[i]=heap->GetCPUDescriptorHandleForHeapStart();
        rt[i].ptr+=i*dev->GetDescriptorHandleIncrementSize(hd.Type);
        dev->CreateRenderTargetView(back[i].Get(),nullptr,rt[i]);
    }
    ComPtr<ID3D12CommandAllocator> alloc;ComPtr<ID3D12GraphicsCommandList> list;ComPtr<ID3D12Fence> fence;
    check(dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT,IID_PPV_ARGS(&alloc)));
    check(dev->CreateCommandList(0,D3D12_COMMAND_LIST_TYPE_DIRECT,alloc.Get(),nullptr,IID_PPV_ARGS(&list)));
    check(list->Close());check(dev->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE ev=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    std::ofstream trace("frames.csv");trace<<"sample,channel,frame\n";
    int idx=0,settle=0;
    ULONGLONG start=GetTickCount64();
    for(UINT64 frame=1;!quit;++frame){
        MSG msg;
        while(PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)){TranslateMessage(&msg);DispatchMessageW(&msg);}
        if(quit)break;
        auto elapsed=GetTickCount64()-start;
        if(!lab.ready && elapsed>12500){fprintf(stderr,"Effect not ready. Check ReShade.log\n");return 10;}
        if(!lab.automated && elapsed>590000)break;
        if(lab.automated && lab.ready && elapsed>=6500){
            int choice=idx==25?0:idx;
            if(settle==0)lab.next=choice;
            if(++settle==3)lab.save=idx;
        }
        auto i=swap->GetCurrentBackBufferIndex();
        check(alloc->Reset());check(list->Reset(alloc.Get(),nullptr));
#ifdef STUDIO
        studio.paint(list.Get(),unsigned(frame),elapsed*.001f);
#endif
        D3D12_RESOURCE_BARRIER bar{};bar.Transition={back[i].Get(),0,D3D12_RESOURCE_STATE_PRESENT,D3D12_RESOURCE_STATE_RENDER_TARGET};
        list->ResourceBarrier(1,&bar);const float clear[]={0.027f,.044f,.07f,1};
        list->ClearRenderTargetView(rt[i],clear,0,nullptr);
        std::swap(bar.Transition.StateBefore,bar.Transition.StateAfter);
        list->ResourceBarrier(1,&bar);check(list->Close());
        ID3D12CommandList *commands[]={list.Get()};q->ExecuteCommandLists(1,commands);
        check(swap->Present(0,0));check(q->Signal(fence.Get(),frame));
        check(fence->SetEventOnCompletion(frame,ev));
        if(WaitForSingleObject(ev,5000)!=WAIT_OBJECT_0)throw std::runtime_error("fence timeout");
        check(dev->GetDeviceRemovedReason());
#ifdef STUDIO
        studio.finish(unsigned(frame));
        lab.atlas=studio.image.data();
        lab.serial=unsigned(frame);
        times<<frame<<','<<GetTickCount64()-start<<'\n';
#endif
        if(lab.failed || settle>5)return 10;
        if(lab.automated && lab.saved==idx){
            trace<<idx<<','<<lab.current<<','<<lab.frame<<std::endl;
            if(lab.current!=(idx==25?0:idx))return 10;
            settle=0;
            if(++idx==26)break;
        }
#ifdef STUDIO
        const auto cost=GetTickCount64()-start-elapsed;
        if(cost<33)Sleep(DWORD(33-cost));
#else
        Sleep(lab.automated?(elapsed<6500?88:8):32);
#endif
    }
    CloseHandle(ev);return lab.automated&&idx!=26?10:0;
}
int wmain(int argc,wchar_t **argv){
    if(argc!=3)return 2;
    std::wstring out=argv[2];
    lab.automated=std::wstring(argv[1])==L"verify";
    for(int i=0;GetFileAttributesW((out+L"/buffer.ready").c_str())==INVALID_FILE_ATTRIBUTES;i++){
        if(i>120)return 2;Sleep(50);
    }
    try{
        int status=render();
        std::ofstream((out+L"/complete.flag").c_str())<<status;
        return status;
    }catch(const std::exception& e){fprintf(stderr,"%s\n",e.what());return 1;}
}
