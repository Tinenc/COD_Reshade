"""Package computed frame diagnostics into a standalone, offline inspector."""
from array import array
from pathlib import Path
import base64
import colorsys
import json
import struct
import zlib
from prepare import OUT,ROOT,W,H,read
from labtest import fingerprint

def png(data):
    def chunk(tag,p):
        return struct.pack('>I',len(p))+tag+p+struct.pack('>I',zlib.crc32(tag+p))
    if len(data)!=W*H*4:
        raise ValueError('RGBA size')
    rows=b''.join(b'\0'+data[y*W*4:(y+1)*W*4] for y in range(H))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',W,H,8,6,0,0,0))+
            chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b''))

def build():
    report=json.loads((OUT/'regions.json').read_text())
    events=report['events']
    colors={e['eid']:bytes(round(255*(.095+.88*v)) for v in colorsys.hsv_to_rgb(e['palette']/1536,1,1)) for e in events}
    owners=array('I',(OUT/'owners.u32').read_bytes())
    tags=read(6228,57115)
    rgb=read(8143,57293)
    lookup=[round(255*(v/(1+v))**.5) if v<1e20 else 255 for v in
            (struct.unpack('e',struct.pack('H',n<<4))[0] for n in range(2048))]
    images={k:bytearray() for k in ('ids','interval','edges','color')}
    for i,e in enumerate(owners):
        raw=tags[i]
        color=colors[e] if e else b'\x95\x9b\xa2' if raw else b'\x07\x0b\x12'
        images['ids'].extend((e&255,e>>8,bool(raw),255))
        images['interval'].extend(color+b'\xff')
        edge=raw and ((i%W and tags[i-1]!=raw) or (i>=W and tags[i-W]!=raw))
        if edge and e:
            color=bytes(round(c*.66+v*.34) for c,v in zip(color,[5,6,12]))
        images['edges'].extend(color+b'\xff')
        c=rgb[i]
        images['color'].extend(bytes([lookup[c&2047],lookup[(c>>11)&2047],lookup[(c>>22)*2],255]) if e else b'\x07\x0b\x12\xff')
    if (OUT/'aba.json').exists() and json.loads((OUT/'aba.json').read_text()).get('fingerprint')==fingerprint():
        for label in ('A','B','A2'):
            images[label]=(OUT/f'aba_{label}.rgba').read_bytes()
    def uri(data,kind='png'):
        return 'data:image/'+kind+';base64,'+base64.b64encode(data).decode()
    urls={}
    for label,pixels in images.items():
        data=png(pixels)
        (OUT/(label+'.png')).write_bytes(data)
        urls[label]=uri(data)
    urls['reference']=uri((OUT/'cod2094.jpg').read_bytes(),'jpeg')
    template=(ROOT/'src'/'inspect.html').read_text(encoding='utf8')
    (ROOT/'COD_2094.html').write_text(template.replace('/*DATA*/',json.dumps(report)).replace('/*IMAGES*/',json.dumps(urls)),encoding='utf8')
    print('COD_2094.html',list(images))

if __name__=='__main__':
    build()
