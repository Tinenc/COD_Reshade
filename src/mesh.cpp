#include "lab.hpp"
#include <reshade.hpp>
#include <vector>
#include <string>
#include <array>
#include <unordered_map>
#include <cstdio>

using namespace reshade;
namespace {
Lab *lab;
bool ours() { return lab && GetCurrentThreadId() == lab->thread; }

struct Template {
    D3D12_GRAPHICS_PIPELINE_STATE_DESC desc{};
    ComPtr<ID3D12RootSignature> root;
    std::vector<uint8_t> vs, ps;
    std::vector<D3D12_INPUT_ELEMENT_DESC> inputs;
    std::vector<std::string> names;
    uint64_t handle = 0;

    static void copy(D3D12_SHADER_BYTECODE &bc, std::vector<uint8_t> &data) {
        const auto *bytes = static_cast<const uint8_t *>(bc.pShaderBytecode);
        data.assign(bytes, bytes + bc.BytecodeLength);
        bc.pShaderBytecode = data.data();
    }
    void capture(const D3D12_GRAPHICS_PIPELINE_STATE_DESC &d, uint64_t id) {
        // Reject every layout outside our explicit contract, including unsupported
        // pointer-bearing fields, rather than retaining borrowed memory.
        if (handle || !d.VS.BytecodeLength || !d.PS.BytecodeLength ||
            d.GS.BytecodeLength || d.HS.BytecodeLength || d.DS.BytecodeLength ||
            d.StreamOutput.pSODeclaration || d.StreamOutput.pBufferStrides ||
            d.CachedPSO.pCachedBlob || !d.pRootSignature ||
            d.BlendState.RenderTarget[0].BlendEnable || d.BlendState.RenderTarget[0].LogicOpEnable ||
            d.NumRenderTargets != 1 || d.RTVFormats[0] != DXGI_FORMAT_R8G8B8A8_UNORM ||
            !d.DepthStencilState.DepthEnable || d.InputLayout.NumElements != 2) return;
        desc = d;
        root = d.pRootSignature;
        copy(desc.VS, vs);
        copy(desc.PS, ps);
        inputs.assign(d.InputLayout.pInputElementDescs, d.InputLayout.pInputElementDescs + 2);
        names.resize(inputs.size());
        for (size_t i = 0; i < inputs.size(); ++i) {
            names[i] = inputs[i].SemanticName;
            inputs[i].SemanticName = names[i].c_str();
        }
        desc.InputLayout.pInputElementDescs = inputs.data();
        handle = id;
    }
} scene;

struct Binding {
    api::command_list *list = nullptr;
    uint64_t pso = 0, vb = 0, vo = 0, ib = 0, io = 0;
    uint32_t stride = 0, indexSize = 0;
} bound;

struct Variant {
    ComPtr<ID3D12PipelineState> pso;
    unsigned last = 0;
    bool failed = false;
};
std::unordered_map<uint64_t, Variant> variants;

void init(api::device *dev, api::pipeline_layout, uint32_t, const api::pipeline_subobject *, api::pipeline p) {
    if (ours() && lab->creating && dev->get_api() == api::device_api::d3d12)
        scene.capture(*lab->creating, p.handle);
}
void bind(api::command_list *list, api::pipeline_stage, api::pipeline p) {
    if (ours() && lab->recording) bound = { list, p.handle };
}
void vertices(api::command_list *list, uint32_t first, uint32_t count,
              const api::resource *buffers, const uint64_t *offsets, const uint32_t *strides) {
    if (ours() && lab->recording && list == bound.list && first == 0 && count && buffers && strides) {
        bound.vb = buffers[0].handle; bound.vo = offsets ? offsets[0] : 0; bound.stride = strides[0];
    }
}
void indices(api::command_list *list, api::resource buf, uint64_t offset, uint32_t size) {
    if (ours() && lab->recording && list == bound.list) {
        bound.ib = buf.handle; bound.io = offset; bound.indexSize = size;
    }
}

bool draw(api::command_list *list, uint32_t count, uint32_t instances, uint32_t first, int32_t base, uint32_t) {
    if (!ours() || !lab->recording || bound.list != list || bound.pso != scene.handle ||
        !bound.vb || !bound.ib || !bound.stride || !bound.indexSize || !count || !instances) return false;
    ++lab->draws;
    // Local indices are screen pixels. Preserve the *captured* VB/IB range key
    // instead of hashing transient pointers in this offline viewer.
    uint64_t key = lab->key;
    if (!key) return false;
    auto &v = variants[key];
    v.last = lab->frames;
    lab->unique = unsigned(variants.size());
    if (lab->enabled && v.pso) {
        // Host always rebinds the original PSO before the next draw.
        list->bind_pipeline(api::pipeline_stage::all_graphics, {reinterpret_cast<uint64_t>(v.pso.Get())});
        ++lab->swaps;
    }
    return false; // preserve the original DrawIndexedInstanced call
}

bool create(ID3D12Device *dev, uint64_t key, Variant &v) {
    unsigned color = unsigned((key ^ (key >> 32)) % 1536);
    char text[1600];
    sprintf_s(text, R"(
    float4 main(float4 pos:SV_Position,float4 src:COLOR0) : SV_Target0 {
        float3 c = saturate(abs(frac(%u.0/1536.0 + float3(0,2.0/3,1.0/3))*6-3)-1);
        return float4(lerp(float3(.018,.025,.048), .095+.88*c, src.a),1);
    })", color);
    ComPtr<ID3DBlob> ps, err;
    if (FAILED(D3DCompile(text, strlen(text), nullptr, nullptr, nullptr, "main", "ps_5_0",
                          D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &ps, &err))) {
        if (err) log::message(log::level::error, (char*)err->GetBufferPointer());
        return false;
    }
    auto desc = scene.desc;
    desc.PS = {ps->GetBufferPointer(),ps->GetBufferSize()};
    return SUCCEEDED(dev->CreateGraphicsPipelineState(&desc, IID_PPV_ARGS(&v.pso)));
}

void frame(api::effect_runtime *runtime) {
    if (!ours()) return;
    ++lab->frames;
    auto t = runtime->find_technique("MeshLab.fx", "MeshInspector");
    lab->panel = t.handle != 0;
    bool file = GetFileAttributesW(L"mesh.on") != INVALID_FILE_ATTRIBUTES;
    if (lab->panel && !lab->interactive && runtime->get_technique_state(t) != lab->request)
        runtime->set_technique_state(t, lab->request);
    lab->enabled = file && lab->limit && lab->panel && runtime->get_technique_state(t);
    if (!lab->enabled || !scene.handle) return;
    auto dev = reinterpret_cast<ID3D12Device *>(runtime->get_device()->get_native());
    unsigned budget = 2;
    for (auto &[key,v] : variants) {
        if (!budget || lab->made >= lab->limit) break;
        if (v.failed || v.pso || v.last + 1 != lab->frames) continue;
        --budget;
        if (create(dev,key,v)) ++lab->made;
        else { v.failed = true; ++lab->failed; }
    }
}
void release() {
    variants.clear();
    scene = {};
    bound = {};
}
}
extern "C" __declspec(dllexport) const char *NAME = "Local Mesh Inspector";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "MeshLabLocal only / D3D12 WARP";
extern "C" __declspec(dllexport) BOOL AddonInit(HMODULE self, HMODULE runtime) {
    auto fn = reinterpret_cast<Lab *(*)()>(GetProcAddress(GetModuleHandleW(nullptr), "GetMeshLabV1"));
    if (!fn || !(lab = fn()) || !register_addon(self, runtime)) return FALSE;
    lab->registered = true;
    lab->release = release;
    register_event<addon_event::init_pipeline>(init);
    register_event<addon_event::bind_pipeline>(bind);
    register_event<addon_event::bind_vertex_buffers>(vertices);
    register_event<addon_event::bind_index_buffer>(indices);
    register_event<addon_event::draw_indexed>(draw);
    register_event<addon_event::reshade_present>(frame);
    return TRUE;
}
extern "C" __declspec(dllexport) void AddonUninit(HMODULE self, HMODULE runtime) {
    unregister_addon(self, runtime);
}
