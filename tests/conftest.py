import asyncio, socket, struct, sys, time, pathlib
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
from custom_components.brmesh_local import protocol as p

@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations): yield

class Kernel:
    """Stands in for the kernel's management socket, and passes adverts to bulbs."""
    def __init__(self):
        self.theirs=None; self.status={}; self.on_air=None; self.sent=[]; self.log=[]; self.bulbs=[]; self.max=6; self.used=[1]
    def open(self):
        ours,self.theirs=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        ours.setblocking(False); self.theirs.setblocking(False)
        asyncio.get_event_loop  # noqa
        self.loop.call_soon_threadsafe(self.loop.add_reader,self.theirs,self.read,self.theirs)
        return ours
    def read(self,sock):
        try: f=sock.recv(1024)
        except BlockingIOError: return
        except OSError: f=b''
        if not f: self.loop.remove_reader(sock); sock.close(); return
        op,idx,n=struct.unpack_from('<HHH',f); d=f[6:]; assert len(d)==n
        self.log.append(op)
        # Unrelated traffic must be skipped
        sock.send(struct.pack('<HHH',0x0012,idx,20)+bytes(20)); sock.send(struct.pack('<HHHHB',1,idx,3,0x0015,0))
        st=self.status.get(op,0); out=b''
        if op==0x3d: out=struct.pack('<IBBBB',0x1ffff,31,31,self.max,len(self.used))+bytes(self.used)
        elif op==0x54:
            inst,fl,du,to,mn,mx,tx=struct.unpack('<BIHHIIb',d); assert len(d)==18
            assert inst not in self.used and 1<=inst<=self.max and fl==0x7000 and to==5 and 0x20<=mn<=mx
            self.inst=inst; out=struct.pack('<BbBB',inst,0,31,31)
        elif op==0x55 and not st:
            inst,al,sl=d[:3]; data=d[3:]; assert inst==self.inst and al==len(data)<=31 and sl==0
            self.on_air=data; self.sent.append(data)
            # Parse as a bulb would
            assert data[:3]==b'\x02\x01\x06'
            m=data[3:]; assert m[0]==len(m)-1 and m[1]==0xff and m[2:4]==b'\xf0\xff'
            for b in self.bulbs: b.hear(m[4:])
        elif op==0x3f: self.on_air=None
        sock.send(struct.pack('<HHHHB',1 if not st else 2,idx,3+len(out),op,st)+(out if not st else b''))

class Bulb:
    """Behaves as the bulb in the protocol notes. Written from the notes, not from the add-in."""
    def __init__(self,did,key=p.DEFAULT_ENCRYPT_KEY,say=None):
        self.did=did; self.key=key; self.id=None; self.state=None; self.say=say; self.seen=set(); self.count=0; self.on_until=time.monotonic()+9
    def frame(self,typ,body,key,safe=None):
        b=bytearray(16); b[0]=typ<<4; b[1]=len(self.seen)&255; b[2]=key[3]; b[4:]=body
        b[3]=sum(b)&255
        for i in range(4): b[i]^=p.DEFAULT_ENCRYPT_KEY[i]
        if typ!=1:
            for i in range(12): b[4+i]^=key[i%4]
        return bytes(b)
    def hear(self,payload):
        plain=p._whiten(payload); body=bytearray(plain[6:-2])
        assert int.from_bytes(plain[-2:],'little')==p._crc16(p.DEFAULT_ADDRESS,bytes(body))
        for i in range(4): body[i]^=p.DEFAULT_ENCRYPT_KEY[i]
        typ=(body[0]>>4)&7
        key=p.DEFAULT_ENCRYPT_KEY if typ==0 else self.key
        for i in range(12): body[4+i]^=key[i%4]
        if (sum(body)-body[3])&255!=body[3]: return      # someone else's
        if bytes(body) in self.seen: return
        self.seen.add(bytes(body)); d=body[4:]
        if typ in (0,2) and time.monotonic()>self.on_until: return
        if typ==0:
            self.say(self,self.frame(1,self.did+(43050).to_bytes(2,'little')+self.key,self.key))
        elif typ==2 and bytes(d[:6])==self.did:
            self.id=d[6]; self.key=bytes(d[8:12])
            self.say(self,self.frame(3,bytes([0x44,self.id])+bytes(10),self.key))
        elif typ==5 and self.id and d[0]&15==2 and d[1]==self.id:
            n=(d[0]>>4)-1; self.count+=1; self.state=bytes(d[2:2+n])

@pytest.fixture
def kernel(event_loop=None):
    return Kernel()
