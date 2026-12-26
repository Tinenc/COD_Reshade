// Empty fullscreen pass used only to get a per-frame ReShade command list
// callback for the Delta Force / UE4 runtime GBuffer addon. It writes nothing,
// leaving the game's back buffer untouched.
void Fullscreen(uint id : SV_VertexID, out float4 pos : SV_Position, out float2 uv : TEXCOORD0)
{
    uv = float2(id == 2 ? 2.0 : 0.0, id == 1 ? 2.0 : 0.0);
    pos = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1);
}

void NoopPS(float4 pos : SV_Position, float2 uv : TEXCOORD0)
{
}

technique DfLiveNoop < ui_label = "DF UE4 GBuffer Live Capture"; >
{
    pass { VertexShader = Fullscreen; PixelShader = NoopPS; }
}
