// Procedural material study. All outputs are display RGB, in the order of the UE menu.
cbuffer Clock : register(b0) { uint serial; float time; };
RWStructuredBuffer<uint> studio : register(u0);
static const uint W=480, H=272;
uint rgba(float3 v) {
    uint3 b = (uint3)round(saturate(v)*255);
    return b.r | (b.g<<8) | (b.b<<16) | 0xff000000;
}
void plane(uint id,uint2 xy,float3 rgb) {
    uint i=id-1;
    studio[(xy.y+H*(i/6))*W*6+xy.x+W*(i%6)]=rgba(rgb);
}
float3 srgb(float3 v){return pow(saturate(v),1.0/2.2);}
float3 mapColor(float3 c){return srgb(c*(2.51*c+.03)/(c*(2.43*c+.59)+.14));}
[numthreads(8,8,1)]
void main(uint3 tid:SV_DispatchThreadID) {
    uint2 xy=tid.xy;
    if(all(xy==0)) studio[W*H*24]=serial;
    float2 p=(float2(xy)+.5-float2(W,H)*.5)/H;
    p.y=-p.y;
    float2 centers[3]={float2(-.50,-.070),float2(.49,-.092),float2(.066*sin(time),.043+.065*cos(time*1.7))};
    float radii[3]={.221,.196,.306};
    float depth=5.3,custom=0,metal=0,rough=.66,aniso=0,ao=1,matAO=1,spec=.28;
    float3 n=float3(0,1,0),t=float3(1,0,0),sub=0,model=float3(.08,.23,.39);
    float2 motion=0;
    float2 coord=float2(p.x*6,(p.y+.32)*15);
    float grout=step(.022,min(frac(coord.x),frac(coord.y)));
    float3 base=lerp(float3(.018,.037,.056),float3(.115,.162,.20),saturate(.4-p.y));
    base*=lerp(.63,1,lerp(grout,1,smoothstep(-.31,.12,p.y)));
    int obj=0;
    [unroll] for(int i=0;i<3;i++){
        float2 q=(p-centers[i])/radii[i];
        float2 shadow=(p-float2(centers[i].x+.055,-.3))/float2(radii[i]*1.4,.064);
        ao*=1-.82*exp(-dot(shadow,shadow)*1.45);
        if(dot(q,q)<=1){
            obj=i+1;
            n=float3(q,sqrt(saturate(1-dot(q,q))));
            t=normalize(float3(n.z+.0001,0,-n.x));
            depth=3.6-i*.52-n.z*radii[i];
            base=i==0?float3(.97,.34,.074):i==1?float3(.82,.68,.47):float3(.028,.455,.47);
            rough=i==0?.26:i==1?.48:.17;
            spec=i==0?.92:i==1?.34:.64;
            metal=i==0?1:0;
            aniso=i==0?.8:0;
            matAO=.74+.26*n.z;
            model=i==1?float3(1,.4,.22):float3(.17,.84,.49);
            sub=i==1?float3(.87,.28,.14):0;
            if(i==2) {
                float band=1-smoothstep(.022,.03,abs(n.y+.38*n.x+.13*sin(time*2+n.x*4)));
                base=lerp(base,float3(.99,.68,.18),band);
                rough+=band*.28;
                custom=depth;
                motion=float2(.066*cos(time),-.1105*sin(time*1.7));
            }
        }
    }
    if(obj!=0)ao=saturate(.72+.28*(n.y+.46));
    float3 light=normalize(float3(-.68+.24*sin(time*1.6),.77,.65));
    float3 h=normalize(light+float3(0,0,1));
    float3 tint=lerp(1,base,metal);
    float diff=saturate(dot(n,light));
    float gloss=pow(saturate(dot(n,h)),lerp(144,6,rough));
    float rim=pow(1-saturate(n.z),3);
    float3 scene=base*(.14+diff*1.25)*ao*matAO*(1-.45*metal)+sub*.14;
    if(obj!=0)scene+=tint*(gloss*(2.4+spec*5)+rim*.33)+float3(.22,.43,.6)*pow(saturate(dot(n,float3(.8,.45,.36))),12);
    else scene=base*ao*.85;
    float2 glass=p-float2(.25+.16*sin(time*1.4),-.137);
    float d=length(glass);
    float alpha=(1-smoothstep(.142,.146,d))*(.18+.64*smoothstep(.126,.144,d));
    float3 trans=float3(.25,.69,1)*alpha;
    float3 pre=trans+scene*(1-alpha);
    float3 post=mapColor(pre);
    plane(1,xy,srgb(base));plane(2,xy,custom>0?1-custom/6:0);
    plane(3,xy,custom>0?float3(.93,.4,.18):0);plane(4,xy,post*(1-.18*dot(p,p)));
    plane(5,xy,model);plane(6,xy,matAO);plane(7,xy,metal);
    plane(8,xy,alpha>0?alpha:1);plane(9,xy,rough);plane(10,xy,aniso);
    plane(11,xy,srgb(scene/(1+scene)));plane(12,xy,1-depth/6);
    plane(13,xy,trans);plane(14,xy,alpha);plane(15,xy,spec);
    plane(16,xy,srgb(sub));plane(17,xy,n*.5+.5);plane(18,xy,t*.5+.5);
    plane(19,xy,ao);plane(20,xy,custom/6);plane(21,xy,depth/6);
    plane(22,xy,float3(.5+motion*4,.5));plane(23,xy,srgb(pre/(1+pre)));plane(24,xy,post);
}
