#include "lab.hpp"
#include <d3d12sdklayers.h>
#include <DirectXPackedVector.h>
#include <algorithm>
#include <cmath>
#include <fstream>
#include <vector>
#include <cstdio>
#include <stdexcept>
#include <string>

using namespace std;
static Lab lab;
extern "C" __declspec(dllexport) Lab *GetMeshLabV1() { return &lab; }
constexpr UINT W=960, H=544, N=W*H;
constexpr DXGI_FORMAT rgba=DXGI_FORMAT_R8G8B8A8_UNORM;
struct Vertex { float x,y; uint32_t color; };
struct Region { UINT eid,count; uint64_t key; };
static_assert(sizeof(Region)==16);
vector<Vertex> vertices;
vector<UINT> indices;
vector<Region> regions;

void checkAt(HRESULT hr, int line) {
    if (FAILED(hr)) {
        char buf[80];
        sprintf_s(buf,"line %d HRESULT %08X",line,unsigned(hr));
        throw runtime_error(buf);
    }
}
#define check(hr) checkAt((hr),__LINE__)
void load() {
    ifstream in("capture.bin",ios::binary);
    in.exceptions(ios::failbit|ios::badbit);
    UINT header[3];
    in.read((char*)header,sizeof header);
    if (header[0]!=W || header[1]!=H || header[2]>256) throw runtime_error("invalid frame");
    vector<DirectX::PackedVector::XMFLOAT3PK> hdr(N);
    vector<UINT> tag(N);
    in.read((char*)hdr.data(),N*4);
    in.read((char*)tag.data(),N*4);
    auto tone=[](float x){return unsigned(255*sqrtf(max(0.f,x)/(1+max(0.f,x))));};
    for (UINT i=0;i<N;++i) {
        DirectX::XMFLOAT3 c;
        DirectX::XMStoreFloat3(&c,DirectX::PackedVector::XMLoadFloat3PK(&hdr[i]));
        // A one-sided discontinuity in the original integer target. It is not a
        // reconstruction of triangle edges and need not correspond to geometry.
        bool edge=(i%W && tag[i]!=tag[i-1]) || (i>=W && tag[i]!=tag[i-W]);
        UINT rgb=tone(c.x) | (tone(c.y)<<8) | (tone(c.z)<<16);
        vertices.push_back({(i%W+.5f)*2/W-1, 1-(i/W+.5f)*2/H,rgb | (edge?0xA8000000u:0xFF000000u)});
    }
    regions.resize(header[2]);
    for (auto &r:regions) {
        in.read((char*)&r,sizeof r);
        size_t start=indices.size();
        if (!r.count || r.count+start>N) throw runtime_error("invalid region");
        indices.resize(start+r.count);
        in.read((char*)(indices.data()+start),r.count*4);
    }
    for (auto i:indices) if (i>=N) throw runtime_error("invalid pixel");
}

ComPtr<ID3DBlob> shader(const char *code, const char *type) {
    ComPtr<ID3DBlob> result,err;
    HRESULT hr=D3DCompile(code,strlen(code),nullptr,nullptr,nullptr,"main",type,0,0,&result,&err);
    if (err) fprintf(stderr,"%s",(char*)err->GetBufferPointer());
    check(hr);
    return result;
}
ComPtr<ID3D12Device> dev;
ComPtr<ID3D12Resource> buffer(UINT bytes,const void *data) {
    D3D12_HEAP_PROPERTIES h{};
    h.Type=data?D3D12_HEAP_TYPE_UPLOAD:D3D12_HEAP_TYPE_READBACK;
    D3D12_RESOURCE_DESC d{};
    d.Dimension=D3D12_RESOURCE_DIMENSION_BUFFER;
    d.Width=bytes; d.Height=d.DepthOrArraySize=d.MipLevels=d.SampleDesc.Count=1;
    d.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    ComPtr<ID3D12Resource> r;
    check(dev->CreateCommittedResource(&h,D3D12_HEAP_FLAG_NONE,&d,
        data?D3D12_RESOURCE_STATE_GENERIC_READ:D3D12_RESOURCE_STATE_COPY_DEST,nullptr,IID_PPV_ARGS(&r)));
    if (data) {
        void *p=nullptr;
        check(r->Map(0,nullptr,&p));
        memcpy(p,data,bytes);
        r->Unmap(0,nullptr);
    }
    return r;
}
bool done=false;
LRESULT CALLBACK window(HWND h,UINT m,WPARAM w,LPARAM l) {
    if (m==WM_CLOSE || (m==WM_KEYDOWN && w==VK_ESCAPE)) { done=true; return 0; }
    return DefWindowProcW(h,m,w,l);
}
int render(string mode) {
    lab.thread=GetCurrentThreadId();
    lab.interactive=mode=="view";
    lab.limit=mode=="observe"?0:mode=="one"?1:256;
    load();
    auto inst=GetModuleHandleW(nullptr);
    WNDCLASSW wc{};
    wc.hInstance=inst; wc.lpfnWndProc=window; wc.lpszClassName=L"LocalMeshWindow";
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);
    RegisterClassW(&wc);
    RECT rect{0,0,W,H};
    DWORD style=WS_OVERLAPPED|WS_CAPTION|WS_SYSMENU|WS_MINIMIZEBOX;
    AdjustWindowRect(&rect,style,FALSE);
    HWND hwnd=CreateWindowW(wc.lpszClassName,L"Mesh Lab  |  COD 2094  |  D3D12 WARP",style,
        CW_USEDEFAULT,CW_USEDEFAULT,rect.right-rect.left,rect.bottom-rect.top,nullptr,nullptr,inst,nullptr);
    if (!hwnd) throw runtime_error("window creation failed");
    if (lab.interactive) ShowWindow(hwnd,SW_SHOW);
    ComPtr<IDXGIFactory4> factory;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)));
    ComPtr<IDXGIAdapter> warp;
    check(factory->EnumWarpAdapter(IID_PPV_ARGS(&warp)));
    check(D3D12CreateDevice(warp.Get(),D3D_FEATURE_LEVEL_11_0,IID_PPV_ARGS(&dev)));
    D3D12_COMMAND_QUEUE_DESC qd{};
    ComPtr<ID3D12CommandQueue> queue;
    check(dev->CreateCommandQueue(&qd,IID_PPV_ARGS(&queue)));
    DXGI_SWAP_CHAIN_DESC1 sc{};
    sc.Width=W;sc.Height=H;sc.Format=rgba;sc.BufferCount=2;sc.BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT;
    sc.SampleDesc.Count=1;sc.SwapEffect=DXGI_SWAP_EFFECT_FLIP_DISCARD;
    ComPtr<IDXGISwapChain1> sw;
    check(factory->CreateSwapChainForHwnd(queue.Get(),hwnd,&sc,nullptr,nullptr,&sw));
    ComPtr<IDXGISwapChain3> swap;
    check(sw.As(&swap));
    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type=D3D12_DESCRIPTOR_HEAP_TYPE_RTV;hd.NumDescriptors=2;
    ComPtr<ID3D12DescriptorHeap> rtv,dsv;
    check(dev->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&rtv)));
    hd.Type=D3D12_DESCRIPTOR_HEAP_TYPE_DSV;hd.NumDescriptors=1;
    check(dev->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&dsv)));
    D3D12_CPU_DESCRIPTOR_HANDLE rt[2],ds=dsv->GetCPUDescriptorHandleForHeapStart();
    ComPtr<ID3D12Resource> back[2],depth;
    for (int i=0;i<2;++i) {
        check(swap->GetBuffer(i,IID_PPV_ARGS(&back[i])));
        rt[i]=rtv->GetCPUDescriptorHandleForHeapStart();
        rt[i].ptr+=i*dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_RTV);
        dev->CreateRenderTargetView(back[i].Get(),nullptr,rt[i]);
    }
    D3D12_HEAP_PROPERTIES hp{}; hp.Type=D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC dd{};
    dd.Dimension=D3D12_RESOURCE_DIMENSION_TEXTURE2D; dd.Width=W;dd.Height=H;
    dd.MipLevels=dd.DepthOrArraySize=dd.SampleDesc.Count=1;
    dd.Flags=D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL;dd.Format=DXGI_FORMAT_D32_FLOAT;
    D3D12_CLEAR_VALUE cv{};cv.Format=dd.Format;cv.DepthStencil.Depth=1;
    check(dev->CreateCommittedResource(&hp,D3D12_HEAP_FLAG_NONE,&dd,D3D12_RESOURCE_STATE_DEPTH_WRITE,&cv,IID_PPV_ARGS(&depth)));
    dev->CreateDepthStencilView(depth.Get(),nullptr,ds);
    D3D12_ROOT_SIGNATURE_DESC rd{};
    rd.Flags=D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT;
    ComPtr<ID3DBlob> blob;
    check(D3D12SerializeRootSignature(&rd,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr));
    ComPtr<ID3D12RootSignature> root;
    check(dev->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)));
    auto vs=shader("float4 main(float2 p:POSITION,float4 c:COLOR0,out float4 v:COLOR0):SV_Position {v=c;return float4(p,.5,1);}","vs_5_0");
    auto ps=shader("float4 main(float4 pos:SV_Position,float4 c:COLOR0):SV_Target0 {return float4(c.rgb,1);}","ps_5_0");
    D3D12_INPUT_ELEMENT_DESC elems[]={{"POSITION",0,DXGI_FORMAT_R32G32_FLOAT,0,0},{"COLOR",0,rgba,0,8}};
    D3D12_GRAPHICS_PIPELINE_STATE_DESC p{};
    p.pRootSignature=root.Get();p.VS={vs->GetBufferPointer(),vs->GetBufferSize()};p.PS={ps->GetBufferPointer(),ps->GetBufferSize()};
    p.InputLayout={elems,2};p.RasterizerState.FillMode=D3D12_FILL_MODE_SOLID;
    p.RasterizerState.CullMode=D3D12_CULL_MODE_NONE;p.RasterizerState.DepthClipEnable=TRUE;
    for (auto &t:p.BlendState.RenderTarget)
        t={FALSE,FALSE,D3D12_BLEND_ONE,D3D12_BLEND_ZERO,D3D12_BLEND_OP_ADD,
           D3D12_BLEND_ONE,D3D12_BLEND_ZERO,D3D12_BLEND_OP_ADD,D3D12_LOGIC_OP_NOOP,D3D12_COLOR_WRITE_ENABLE_ALL};
    p.SampleMask=UINT_MAX;p.PrimitiveTopologyType=D3D12_PRIMITIVE_TOPOLOGY_TYPE_POINT;
    p.NumRenderTargets=1;p.RTVFormats[0]=rgba;p.SampleDesc.Count=1;
    p.DSVFormat=dd.Format;p.DepthStencilState.DepthEnable=TRUE;
    p.DepthStencilState.DepthFunc=D3D12_COMPARISON_FUNC_LESS;p.DepthStencilState.DepthWriteMask=D3D12_DEPTH_WRITE_MASK_ALL;
    p.DepthStencilState.FrontFace=p.DepthStencilState.BackFace={
        D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_STENCIL_OP_KEEP,D3D12_COMPARISON_FUNC_ALWAYS};
    p.DepthStencilState.StencilReadMask=p.DepthStencilState.StencilWriteMask=255;
    ComPtr<ID3D12PipelineState> base;
    lab.creating=&p;
    check(dev->CreateGraphicsPipelineState(&p,IID_PPV_ARGS(&base)));
    lab.creating=nullptr;
    UINT vbSize=UINT(vertices.size()*sizeof(Vertex)), ibSize=UINT(indices.size()*4);
    auto vb=buffer(vbSize,vertices.data()),ib=buffer(ibSize,indices.data()),readback=buffer(N*4,nullptr);
    D3D12_VERTEX_BUFFER_VIEW vv{vb->GetGPUVirtualAddress(),vbSize,sizeof(Vertex)};
    D3D12_INDEX_BUFFER_VIEW iv{ib->GetGPUVirtualAddress(),ibSize,DXGI_FORMAT_R32_UINT};
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    check(dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT,IID_PPV_ARGS(&allocator)));
    check(dev->CreateCommandList(0,D3D12_COMMAND_LIST_TYPE_DIRECT,allocator.Get(),nullptr,IID_PPV_ARGS(&list)));
    check(list->Close());
    ComPtr<ID3D12Fence> fence;
    check(dev->CreateFence(0,D3D12_FENCE_FLAG_NONE,IID_PPV_ARGS(&fence)));
    HANDLE ev=CreateEventW(nullptr,FALSE,FALSE,nullptr);
    D3D12_VIEWPORT vp{0,0,float(W),float(H),0,1};
    D3D12_RECT rect2{0,0,W,H};
    ofstream stats("../output/"+mode+".csv");
    stats<<"frame,registered,panel,enabled,draws,unique,made,failed,swaps\n";
    for (UINT frame=1;!done && frame<=(lab.interactive?9000u:55u);++frame) {
        MSG msg;
        while (PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)) {TranslateMessage(&msg);DispatchMessageW(&msg);}
        if (done) break;
        lab.request=lab.limit && frame>=12 && frame<48;
        unsigned swaps=lab.swaps, draws=lab.draws;
        UINT i=swap->GetCurrentBackBufferIndex();
        check(allocator->Reset());check(list->Reset(allocator.Get(),nullptr));
        auto transition=[&](D3D12_RESOURCE_STATES a,D3D12_RESOURCE_STATES b){
            D3D12_RESOURCE_BARRIER bar{};
            bar.Transition={back[i].Get(),0,a,b};
            list->ResourceBarrier(1,&bar);
        };
        transition(D3D12_RESOURCE_STATE_PRESENT,D3D12_RESOURCE_STATE_RENDER_TARGET);
        list->OMSetRenderTargets(1,&rt[i],FALSE,&ds);
        float clear[]={.027f,.043f,.07f,1};
        list->ClearRenderTargetView(rt[i],clear,0,nullptr);
        list->ClearDepthStencilView(ds,D3D12_CLEAR_FLAG_DEPTH,1,0,0,nullptr);
        list->SetGraphicsRootSignature(root.Get());
        list->RSSetViewports(1,&vp);list->RSSetScissorRects(1,&rect2);
        list->IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY_POINTLIST);
        UINT offset=0;
        lab.recording=true;
        for (auto r:regions) {
            lab.key=r.key;
            list->SetPipelineState(base.Get());
            list->IASetVertexBuffers(0,1,&vv);
            list->IASetIndexBuffer(&iv);
            list->DrawIndexedInstanced(r.count,1,offset,0,0);
            offset+=r.count;
        }
        lab.recording=false;
        string shot=frame==10?"A":frame==46?"B":frame==54?"A2":"";
        if (!shot.empty() && !lab.interactive) {
            transition(D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_COPY_SOURCE);
            D3D12_TEXTURE_COPY_LOCATION dest{},src{};
            dest.pResource=readback.Get();dest.Type=D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
            dest.PlacedFootprint.Footprint={rgba,W,H,1,W*4};
            src.pResource=back[i].Get();
            list->CopyTextureRegion(&dest,0,0,0,&src,nullptr);
            transition(D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_PRESENT);
        } else transition(D3D12_RESOURCE_STATE_RENDER_TARGET,D3D12_RESOURCE_STATE_PRESENT);
        check(list->Close());
        ID3D12CommandList *cmd[]={list.Get()};
        queue->ExecuteCommandLists(1,cmd);
        check(swap->Present(0,0));
        check(queue->Signal(fence.Get(),frame));
        check(fence->SetEventOnCompletion(frame,ev));
        if (WaitForSingleObject(ev,3000)!=WAIT_OBJECT_0) throw runtime_error("fence timeout");
        check(dev->GetDeviceRemovedReason());
        if (!shot.empty() && !lab.interactive) {
            void *bytes=nullptr;
            check(readback->Map(0,nullptr,&bytes));
            ofstream("../output/"+mode+"_"+shot+".rgba",ios::binary).write((char*)bytes,N*4);
            readback->Unmap(0,nullptr);
        }
        stats<<frame<<','<<lab.registered<<','<<lab.panel<<','<<lab.enabled<<','<<lab.draws-draws<<','
             <<lab.unique<<','<<lab.made<<','<<lab.failed<<','<<lab.swaps-swaps<<endl;
        Sleep(lab.interactive?25:16);
    }
    CloseHandle(ev);
    if (lab.release) lab.release();
    return 0;
}
int main(int argc,char **argv) {
    if (argc!=2) return 2;
    for (int n=0;GetFileAttributesW(L"../output/armed.flag")==INVALID_FILE_ATTRIBUTES;++n) {
        if (n==100) return 2;
        Sleep(50);
    }
    try {
        int code=render(argv[1]);
        dev.Reset();
        ofstream("../output/complete.flag")<<code;
        return code;
    } catch (const exception &e) {
        fprintf(stderr,"Mesh Lab failure: %s\n",e.what());
        return 1;
    }
}
