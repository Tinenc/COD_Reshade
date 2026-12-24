"""Read a single fixed-size, self-published demo atlas. Python 3.6 compatible."""
import mmap
import struct
import time
import json
import os

with open(os.path.join(os.path.dirname(__file__), 'channels.json'), encoding='utf8') as f:
    meta=json.load(f)
SIZE=2880*1088*4
TAG=r'Local\StudioUE59DemoV1'

class Feed:
    def __init__(self):
        self.mem=None
        self.last=None
        self.last_time=0
        self.online=False

    def close(self):
        if self.mem is not None:
            self.mem.close()
        self.mem=None
        self.online=False
        self.last=None

    def read(self,force=False):
        if self.mem is None:
            try:
                self.mem=mmap.mmap(-1,64+SIZE*2,tagname=TAG,access=mmap.ACCESS_READ)
            except OSError:
                return None
        m=self.mem
        stamp=m[:20]
        frame=struct.unpack_from('<I',stamp)[0]
        if not frame or stamp[8:16]!=b'STUDIO59':
            self.close()
            return None
        if stamp==self.last:
            if time.monotonic()-self.last_time>1.5:
                self.close()
                return None
            if not force:return None
        offset=64+(frame%2)*SIZE
        atlas=m[offset:offset+SIZE]
        if m[:20]!=stamp:return None
        if stamp!=self.last:self.last_time=time.monotonic()
        self.last=stamp
        self.online=True
        return frame,atlas
