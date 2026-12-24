from channels import *
from test_buffers import SITE,check_destination
import shutil,base64
def main():
    manifest=json.loads((OUT/'manifest.json').read_text(encoding='utf8'))
    results=json.loads((OUT/'verification.json').read_text(encoding='utf8'))
    def images(frames):
        return [base64.b64encode(p.read_bytes()).decode('ascii') for p in frames]
    pics=[images(OUT/f'{i:02}.png' for i in range(25)),images(OUT/'native'/f'{i}.png' for i in range(25))]
    template=(ROOT/'src/buffers.html').read_text(encoding='utf8')
    page=template.replace('/*MANIFEST*/',json.dumps(manifest,ensure_ascii=False)).replace('/*VERIFY*/',json.dumps(results,ensure_ascii=False)).replace('/*IMAGES*/',json.dumps(pics)).replace('/*VALUES*/',(OUT/'samples.json').read_text('ascii'))
    target=ROOT/'COD_Buffers_2094.html'
    target.write_text(page,encoding='utf8')
    check_destination()
    for path in [target,OUT/'verification.json',OUT/'manifest.json',OUT/'UE59.md']:
        shutil.copyfile(path,SITE/path.name)
    launcher='@echo off\r\ncd /d "'+str(ROOT)+'"\r\npython test_buffers.py view\r\nif errorlevel 1 pause\r\n'
    (SITE/'Open_ReShade.cmd').write_bytes(launcher.encode('ascii'))
    (ROOT/'Open_ReShade.cmd').write_bytes(launcher.encode('ascii'))
    print(target, target.stat().st_size)
if __name__=='__main__':main()
