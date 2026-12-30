import asyncio, time
from unittest.mock import patch
from test_all import ha, Info, D  # noqa: F401
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.brmesh_local import hub as h, light as l, protocol as p
from conftest import Bulb

class Wall(Bulb):
    """A bulb at a wall switch that passes commands on, and is not always heard."""
    power=True; asked=0; lose=lambda s,n: n%4==0
    def hear(s,payload):
        if not s.power: return
        super().hear(payload); s.asked+=1
        if s.lose(s.asked): return
        i=Info(bytes(payload),-79,':'.join(f'{b:02X}' for b in reversed(s.did))); i.time=time.monotonic()
        s.last[i.address]=i
        for c in list(s.cbs): c(i,None)

import contextlib
@contextlib.contextmanager
def many(ps):
    with contextlib.ExitStack() as e:
        for p_ in ps: e.enter_context(p_)
        yield

async def go(ha,kernel,n=1):
    key=b'\1\2\3\4'; bs=[]
    for i in range(1,n+1):
        b=Wall(bytes([0x55,0x44,0x33,0x22,0x11,i]),key=key); b.id=i; b.cbs=kernel.cbs; b.last=kernel.last; bs.append(b)
    kernel.bulbs=bs
    e=MockConfigEntry(domain=D,title='x',data={'mesh_key':key.hex(),'adapter':0,'bulbs':{str(b.id):{'name':f'b{b.id}','device_id':b.did.hex()} for b in bs}})
    e.add_to_hass(ha); assert await ha.config_entries.async_setup(e.entry_id); await ha.async_block_till_done()
    return bs
st=lambda ha,i=1: ha.states.get(f'light.b{i}').state
call=lambda ha,s,i=1: ha.services.async_call('light',s,{'entity_id':f'light.b{i}'},blocking=True)
fast=lambda: (patch.object(h,'PROBE_EVERY',.1),patch.object(h,'PROBE_WAIT',.04),patch.object(l,'ANSWER_TIME',.1),patch.object(h,'CALL_CHECK',.02),patch.object(h,'CALL_AFTER_SENDING',.02),patch.object(h,'CALLS_OVER',.5),patch.object(l,'OFF_WINS',.2))

async def test_wall_switch(ha,kernel):
    with many(fast()):
        x,y=await go(ha,kernel,2)
        await call(ha,'turn_on',1); await call(ha,'turn_on',2); await asyncio.sleep(1)
        assert st(ha,1)==st(ha,2)=='on'
        n=(x.count,y.count,x.state); await asyncio.sleep(1)
        assert (x.count,y.count,x.state)==n and st(ha)=='on'     # asking changes no light
        x.power=False; await asyncio.sleep(1.5)
        assert st(ha,1)=='off' and st(ha,2)=='on'                # only the one without power
        await call(ha,'turn_on',1); assert st(ha,1)=='off'       # can't come on
        x.power=True; await asyncio.sleep(1.2); assert st(ha,1)=='on'
        await call(ha,'turn_off',1); await asyncio.sleep(1); assert st(ha,1)=='off'   # stays off

async def test_never_heard_changes_nothing(ha,kernel):
    with many(fast()):
        x,=await go(ha,kernel); x.lose=lambda n:True
        await call(ha,'turn_on'); await asyncio.sleep(1.5); assert st(ha)=='on'

async def test_old_news_ignored(ha,kernel):
    with many(fast()):
        x,=await go(ha,kernel); x.lose=lambda n:True
        i=Info(b'x',-70,'01:11:22:33:44:55'); i.time=time.monotonic()-60
        for cb in list(kernel.cbs): cb(i,None)
        hub=ha.config_entries.async_entries(D)[0].runtime_data; assert not hub._power

async def test_weak_bulb_is_not_taken_for_off(ha,kernel):
    import random; rnd=random.Random(5)
    with many(fast()):
        x,y=await go(ha,kernel,2); x.lose=lambda n:rnd.random()>.15; y.lose=lambda n:rnd.random()>.75
        await call(ha,'turn_on',1); await call(ha,'turn_on',2)
        for _ in range(60):
            await asyncio.sleep(.25); assert st(ha,1)==st(ha,2)=='on'
        hub=ha.config_entries.async_entries(D)[0].runtime_data
        lim=[z.limit for z in hub._answers.values()]; print('limits',lim); assert lim[0]>30 and lim[1]<=16
        y.power=False; await asyncio.sleep(2.5); assert st(ha,2)=='off' and st(ha,1)=='on'
        x.power=False; await asyncio.sleep(9); assert st(ha,1)=='off'
        x.power=True; await asyncio.sleep(6); assert st(ha,1)=='on'
        y.power=True; await asyncio.sleep(1); assert st(ha,2)=='on'
        assert [z.limit for z in hub._answers.values()][1]<=20    # a long time off doesn't count

def test_limits():
    import random
    r=random.Random(1)
    for rate in (.15,.25,.5,.75,.95):
        wrong=0; a=h.Answers()
        for _ in range(100000):
            a.ask()
            if r.random()<rate: a.answer()
            elif a.misses+1>=a.limit: wrong+=1; a.answer()
        print(rate,a.limit,wrong); assert wrong<=(3 if rate<.2 else 1)

async def call_out(b,seconds,every=.03):
    """What a bulb does after it is switched on. Home Assistant only notes the time."""
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        i=Info(b'',-75,':'.join(f'{x:02X}' for x in reversed(b.did))); i.time=time.monotonic(); b.last[i.address]=i
        await asyncio.sleep(every)

async def test_quick_flick(ha,kernel):
    with many(fast()):
        x,y=await go(ha,kernel,2)
        for i in (1,2): await call(ha,'turn_off',i)
        await asyncio.sleep(1.5); assert st(ha,1)==st(ha,2)=='off'    # answering is not calling
        t=asyncio.create_task(call_out(x,1.5)); await asyncio.sleep(.6)
        assert st(ha,1)=='on' and st(ha,2)=='off'
        await call(ha,'turn_off',1); await asyncio.sleep(.6); assert st(ha,1)=='off'  # still calling, but told off
        await t; await asyncio.sleep(1); assert st(ha,1)=='off'
        await call_out(x,.5); assert st(ha,1)=='on'                   # the next flick counts again

async def test_one_stray_signal_is_not_enough(ha,kernel):
    with many(fast()):
        x,=await go(ha,kernel); x.lose=lambda n:True
        await call(ha,'turn_off'); await asyncio.sleep(.4)
        for _ in range(3): await call_out(x,.01); await asyncio.sleep(.7)
        assert st(ha)=='off'
