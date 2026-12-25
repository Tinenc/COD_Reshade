// Minimal effect declaring ReShade's DEPTH semantic so ReShade detects a
// depth buffer.  Probe only: technique stays disabled unless a preset enables it.
texture2D DepthTex : DEPTH;
sampler2D DepthSampler { Texture = DepthTex; MinFilter = POINT; MagFilter = POINT; MipFilter = POINT; };

void Fullscreen(uint id : SV_VertexID, out float4 pos : SV_Position, out float2 uv : TEXCOORD0)
{
    uv = float2(id == 2 ? 2.0 : 0.0, id == 1 ? 2.0 : 0.0);
    pos = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1);
}

float4 DepthPS(float4 pos : SV_Position, float2 uv : TEXCOORD0) : SV_Target
{
    float d = tex2D(DepthSampler, uv).r;
    return float4(d, d, d, 1);
}

technique CodProbe < ui_label = "COD Probe Depth"; >
{
    pass { VertexShader = Fullscreen; PixelShader = DepthPS; }
}
