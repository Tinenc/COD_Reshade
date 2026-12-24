#pragma once
#include <d3dcompiler.h>
#include <vector>
#include <cstring>

// Only the private procedural studio's structured output is copied. No input resources.
class Studio {
    static constexpr UINT bytes=480*272*24*4;
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pipeline;
    ComPtr<ID3D12Resource> canvas, result;
    HANDLE mapping=nullptr;
    unsigned char *shared=nullptr;
    unsigned *mapped=nullptr;
    unsigned latest=0;
public:
    std::vector<unsigned> image=std::vector<unsigned>(bytes/4);
    void init(ID3D12Device *device){
        D3D12_ROOT_PARAMETER params[2]{};
        params[0].ParameterType=D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        params[0].Constants.Num32BitValues=2;
        params[1].ParameterType=D3D12_ROOT_PARAMETER_TYPE_UAV;
        D3D12_ROOT_SIGNATURE_DESC desc{2,params};
        ComPtr<ID3DBlob> sig,error,cs;
        check(D3D12SerializeRootSignature(&desc,D3D_ROOT_SIGNATURE_VERSION_1,&sig,&error));
        check(device->CreateRootSignature(0,sig->GetBufferPointer(),sig->GetBufferSize(),IID_PPV_ARGS(&root)));
        check(D3DReadFileToBlob(L"studio.cso",&cs));
        D3D12_COMPUTE_PIPELINE_STATE_DESC pd{};
        pd.pRootSignature=root.Get();
        pd.CS={cs->GetBufferPointer(),cs->GetBufferSize()};
        check(device->CreateComputePipelineState(&pd,IID_PPV_ARGS(&pipeline)));
        D3D12_RESOURCE_DESC buffer{};
        buffer.Dimension=D3D12_RESOURCE_DIMENSION_BUFFER;
        buffer.Width=bytes+4;buffer.Height=buffer.DepthOrArraySize=buffer.MipLevels=1;
        buffer.SampleDesc.Count=1;buffer.Layout=D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        buffer.Flags=D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        D3D12_HEAP_PROPERTIES props{D3D12_HEAP_TYPE_DEFAULT};
        props.CreationNodeMask=props.VisibleNodeMask=1;
        check(device->CreateCommittedResource(&props,D3D12_HEAP_FLAG_NONE,&buffer,
            D3D12_RESOURCE_STATE_UNORDERED_ACCESS,nullptr,IID_PPV_ARGS(&canvas)));
        props.Type=D3D12_HEAP_TYPE_READBACK;
        buffer.Flags=D3D12_RESOURCE_FLAG_NONE;
        check(device->CreateCommittedResource(&props,D3D12_HEAP_FLAG_NONE,&buffer,
            D3D12_RESOURCE_STATE_COPY_DEST,nullptr,IID_PPV_ARGS(&result)));
        check(result->Map(0,nullptr,reinterpret_cast<void**>(&mapped)));
        mapping=CreateFileMappingW(INVALID_HANDLE_VALUE,nullptr,PAGE_READWRITE,0,64+bytes*2,L"Local\\StudioUE59DemoV1");
        if(!mapping)throw std::runtime_error("studio channel creation failed");
        shared=(unsigned char*)MapViewOfFile(mapping,FILE_MAP_WRITE,0,0,64+bytes*2);
        if(!shared)throw std::runtime_error("studio channel size mismatch");
        memset(shared,0,64);
        memcpy(shared+8,"STUDIO59",8);
        DWORD pid=GetCurrentProcessId();memcpy(shared+16,&pid,4);
    }
    void paint(ID3D12GraphicsCommandList *cl,unsigned frame,float seconds){
        cl->SetComputeRootSignature(root.Get());cl->SetPipelineState(pipeline.Get());
        cl->SetComputeRoot32BitConstant(0,frame,0);
        cl->SetComputeRoot32BitConstants(0,1,&seconds,1);
        cl->SetComputeRootUnorderedAccessView(1,canvas->GetGPUVirtualAddress());
        cl->Dispatch(60,34,1);
        D3D12_RESOURCE_BARRIER b{};
        b.Transition={canvas.Get(),0,D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_SOURCE};
        cl->ResourceBarrier(1,&b);
        cl->CopyResource(result.Get(),canvas.Get());
        std::swap(b.Transition.StateBefore,b.Transition.StateAfter);
        cl->ResourceBarrier(1,&b);
    }
    // Called only after the host's frame fence completes.
    void finish(unsigned frame){
        if(mapped[bytes/4]!=frame || latest+1!=frame)throw std::runtime_error("studio frame sequence error");
        memcpy(image.data(),mapped,bytes);
        memcpy(shared+64+(frame%2)*bytes,image.data(),bytes);
        InterlockedExchange((volatile LONG*)shared,frame);
        latest=frame;
    }
    ~Studio(){
        if(shared){InterlockedExchange((volatile LONG*)shared,0);UnmapViewOfFile(shared);}
        if(mapping)CloseHandle(mapping);
        if(mapped){D3D12_RANGE empty{}; result->Unmap(0,&empty);}
    }
};
