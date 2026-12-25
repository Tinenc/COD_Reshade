// Empty fullscreen pass used only to get a per-frame ReShade command list
// callback for the COD runtime buffer addon.  It writes nothing, so the
// game's back buffer is left untouched.
void Fullscreen(uint id : SV_VertexID, out float4 pos : SV_Position, out float2 uv : TEXCOORD0)
{
    uv = float2(id == 2 ? 2.0 : 0.0, id == 1 ? 2.0 : 0.0);
    pos = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1);
}

void NoopPS(float4 pos : SV_Position, float2 uv : TEXCOORD0)
{
}

technique CodLiveNoop < ui_label = "COD Live Runtime Capture"; >
{
    pass { VertexShader = Fullscreen; PixelShader = NoopPS; }
}
