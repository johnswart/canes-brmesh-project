import asyncio, time
from unittest.mock import patch
import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache
from homeassistant.core import State
from custom_components.brmesh_local import hub as hubmod, protocol as p, radio as r
from custom_components.brmesh_local.const import DOMAIN
from conftest import Bulb
D=DOMAIN
class Info:
    def __init__(s,frame,rssi,addr): s.manufacturer_data={0xFFF0:frame}; s.rssi=rssi; s.time=time.monotonic()+1e6; s.address=addr

@pytest.fixture
async def ha(hass,kernel):
    kernel.loop=hass.loop; kernel.last={}; cbs=[]; hist={}
    def reg(h,cb,matcher,mode):
        assert matcher['manufacturer_id']==0xFFF0 and matcher['connectable'] is False
        cbs.append(cb)
        for i in hist.values(): cb(i,None)          # HA replays what it knows
        return lambda: cbs.remove(cb)
    def say(bulb,frame):
        def go():
            same=hist.get(bulb.did) and hist[bulb.did].manufacturer_data[0xFFF0]==frame
            hist[bulb.did]=Info(frame,-60,bulb.did.hex())
            if not same:                              # HA is silent about repeats
                for c in list(cbs): c(hist[bulb.did],None)
        hass.loop.call_later(.01,go)
    kernel.say=say; kernel.cbs=cbs
    with (patch('homeassistant.components.bluetooth.async_register_callback',reg),
          patch('homeassistant.components.bluetooth.async_discovered_service_info',lambda h,c=True:list(hist.values())),
          patch('homeassistant.components.bluetooth.async_last_service_info',lambda h,adr,c=True:kernel.last.get(adr)),
          patch('homeassistant.setup.async_process_deps_reqs',return_value=None),
          patch('homeassistant.config_entries.async_process_deps_reqs',return_value=None),
          patch('homeassistant.setup._async_process_dependencies',return_value=[]),
          patch.object(r.Radio.__init__,'__defaults__',(kernel.open,)),
          patch.object(hubmod,'AIRTIME',.01),patch.object(hubmod,'REPEAT_AIRTIME',.01),patch.object(hubmod,'PAIRING_AIRTIME',.02),patch.object(hubmod,'PAIRING_GAP',.02)):
        yield hass
        for e in hass.config_entries.async_entries(D):
            if e.state.name=='LOADED': await hass.config_entries.async_unload(e.entry_id)
        await asyncio.sleep(.02)

async def setup(hass):
    f=await hass.config_entries.flow.async_init(D,context={'source':'user'})
    assert f['type']=='form'
    f=await hass.config_entries.flow.async_configure(f['flow_id'],{'adapter':0}); await hass.async_block_till_done()
    assert f['type']=='create_entry',f
    return hass.config_entries.async_entries(D)[0]
async def call(hass,s,**k): return await hass.services.async_call(D,s,k,blocking=True,return_response=True)
async def light(hass,s,e,**k): await hass.services.async_call('light',s,{'entity_id':e,**k},blocking=True)

async def test_whole_life(ha,kernel):
    e=await setup(ha); assert e.state.name=='LOADED'
    a=Bulb(b'\1\2\3\4\5\6',say=kernel.say); other=Bulb(b'\7\2\3\4\5\6',key=b'abcd',say=kernel.say); kernel.bulbs=[a,other]
    for _ in range(2):   # the second search gets identical answers
        res={b['device_id']:b['status'] for b in (await call(ha,'search',seconds=4))['bulbs']}
        assert res=={'010203040506':'ready to add','070203040506':'in another BRmesh set'}
    assert a.key==p.DEFAULT_ENCRYPT_KEY and other.key==b'abcd'      # searching changes nothing
    with pytest.raises(HomeAssistantError): await call(ha,'adopt',device_id='070203040506',name='x',seconds=4)
    assert other.key==b'abcd'
    res=await call(ha,'adopt',device_id='010203040506',name='Hall lamp',seconds=6); await ha.async_block_till_done()
    assert res=={'number':1,'confirmed':True} and a.id==1 and a.key.hex()==e.data['mesh_key']
    ent='light.hall_lamp'; assert ha.states.get(ent).state=='off'
    await light(ha,'turn_on',ent,brightness=255,color_temp_kelvin=2700); assert a.state==bytes((0xff,0,0,0,255,0))
    await light(ha,'turn_on',ent,color_temp_kelvin=6000,brightness=1); assert a.state==bytes((0x81,0,0,0,0,255))
    await light(ha,'turn_off',ent); assert a.state==b'\0' and ha.states.get(ent).state=='off'
    await light(ha,'turn_on',ent); assert a.state==bytes((0x81,0,0,0,0,255))
    await asyncio.sleep(.1); assert kernel.on_air is None and a.count==4       # repeats are ignored by the bulb
    assert ha.states.get(ent).attributes['assumed_state'] is True
    a.on_until=time.monotonic()+9; a.seen.clear()     # power cycled: it listens again and forgets old message numbers
    assert {b['device_id']:b['status'] for b in (await call(ha,'search',seconds=4))['bulbs']}['010203040506']=='ours'
    await ha.services.async_call(D,'forget',{'number':1.0},blocking=True); await ha.async_block_till_done()
    assert ha.states.get(ent) is None

async def test_second_bulb_and_newest_wins(ha,kernel):
    e=await setup(ha); bs=[Bulb(bytes([i]*6),say=kernel.say) for i in (1,2)]; kernel.bulbs=bs
    for i,b in enumerate(bs): assert (await call(ha,'adopt',device_id=b.did.hex(),name=f'L{i}',seconds=6))['number']==i+1; await ha.async_block_till_done()
    await asyncio.gather(*(light(ha,'turn_on','light.l0',brightness=v) for v in (20,90,200)),light(ha,'turn_off','light.l1'))
    assert bs[0].state[0]==0x80|round(200*127/255) and bs[1].state==b'\0'
    assert bs[0].count<=2

@pytest.mark.parametrize('op,st',[(0x3d,0x14),(0x3d,0x11)])
async def test_no_access(ha,kernel,op,st):
    kernel.status={op:st}
    f=await ha.config_entries.flow.async_init(D,context={'source':'user'})
    f=await ha.config_entries.flow.async_configure(f['flow_id'],{'adapter':0})
    assert f['errors']=={'base':'cannot_broadcast'} and f['description_placeholders']['reason']

async def test_failed_send(ha,kernel):
    await setup(ha); b=Bulb(b'\1'*6,say=kernel.say); kernel.bulbs=[b]
    await call(ha,'adopt',device_id=b.did.hex(),name='L',seconds=6); await ha.async_block_till_done()
    for op in (0x54,0x55):
        kernel.status={op:0x0a}
        with pytest.raises(HomeAssistantError): await light(ha,'turn_on','light.l')
        assert ha.states.get('light.l').state=='off'
    kernel.status={}; kernel.log.clear(); await light(ha,'turn_on','light.l'); assert ha.states.get('light.l').state=='on'
    assert kernel.log[:3]==[0x54,0x55,0x3f]

async def test_unload_and_absent(ha,kernel):
    e=await setup(ha)
    assert (await call(ha,'adopt',device_id='aa'*6,name='x',seconds=4))['confirmed'] is False; await ha.async_block_till_done()
    assert await ha.config_entries.async_unload(e.entry_id)
    with pytest.raises(ServiceValidationError): await call(ha,'search',seconds=4)
    kernel.status={0x3d:0x0f}; await ha.config_entries.async_setup(e.entry_id); assert e.state.name=='SETUP_RETRY'

async def test_busy_slots(ha,kernel):
    kernel.used=list(range(1,7)); f=await ha.config_entries.flow.async_init(D,context={'source':'user'})
    f=await ha.config_entries.flow.async_configure(f['flow_id'],{'adapter':0}); assert f['errors']

def test_published_packets():
    """Our packets match those made by dennispg/esphome-fastcon, which runs on real bulbs."""
    expected = {
        1: "6db64368931ddd04d9219d71cdb14c8401d1832d11b58675",
        50: "6db64368931ddd37d9bf9d42cdb14c8401d1832d11b54d83",
        127: "6db64368931ddd7ad9259d0fcdb14c8401d1832d11b535e9",
        249: "6db64368931dddfcd9319d89cdb14c8401d1832d11b5a545",
    }
    for number, packet in expected.items():
        ours = p.CommandEncoder(b"wxyz", number).single(number, bytes((0x90, 0, 0, 0, 9, 8)))
        assert ours.hex() == packet and len(r.advertisement(ours)) == 31

async def test_switched_on_late(ha,kernel):
    """The case seen on a real bulb: it answered, stopped listening, then was power cycled."""
    await setup(ha); b=Bulb(b'\5'*6,say=kernel.say); kernel.bulbs=[b]
    assert (await call(ha,'search',seconds=4))['bulbs']
    b.on_until=0
    assert (await call(ha,'search',seconds=4))['bulbs']==[]          # the old answer isn't shown as new
    async def power(): await asyncio.sleep(2); b.on_until=time.monotonic()+5
    t=asyncio.create_task(power()); res=await call(ha,'adopt',device_id=b.did.hex(),name='late',seconds=15); await t; await ha.async_block_till_done()
    assert res['confirmed'] and b.id==1
    await light(ha,'turn_on','light.late'); assert b.state[0]==0xff
