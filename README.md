# Cane's brmesh project

A Home Assistant integration that controls BRmesh (Broadlink FastCon) Bluetooth bulbs straight from Home Assistant, using the
Bluetooth adapter in your Home Assistant machine. No ESP32 board, hub, cloud or phone app.

> **Early version.** It has been tried on two bulbs in one home. Expect rough edges, and please
> report what works and what doesn't.

## What it does

- On, off, brightness and warm to cool white
- Finds bulbs nearby and adds them to Home Assistant
- Each bulb is an ordinary light, so dashboards, automations and voice assistants can use it

## What you need

- Home Assistant 2026.10 or newer, on Linux (Home Assistant OS is what it was tried on)
- A Bluetooth adapter **in the Home Assistant machine** that can send Bluetooth advertisements.
  ESP32 Bluetooth proxies can't send the commands, but they do help to hear bulbs when you add them.
- At least one bulb within reach of that adapter. Bulbs pass commands on to each other.

### Tried on

| Bulb | Result |
| --- | --- |
| DUSKTEC 12W B22, warm/cool white (type 43051) | Works |
| Colour (RGB) bulbs and strips | Not supported yet: no colour control, and untested |

Tried with Home Assistant 2026.12.4 on Home Assistant OS 18.4, with a built-in Intel adapter.

## Add it to your Home Assistant

You can add this to your own Home Assistant setup. It takes a few minutes.

### Step 1: download it

**With [HACS](https://hacs.xyz)** (easiest, and it tells you about updates):

[![Open this project in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=johnswart&repository=canes-brmesh-project&category=integration)

Press the button, then **Download**. If the button doesn't work, go to HACS > three-dot menu >
**Custom repositories** and add `https://github.com/johnswart/canes-brmesh-project` with type
**Integration**.

**Or by hand:** copy the `custom_components/brmesh_local` folder into `/config/custom_components/`.

### Step 2: restart Home Assistant

### Step 3: set it up

[![Add the integration to Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=brmesh_local)

Press the button, or go to **Settings > Devices & services > Add integration** and search for
**Cane's brmesh project**. Leave the adapter at 0 unless you have more than one. Your own random mesh
key is made at this point.

Next, add your bulbs (below). Each one shows up as an ordinary light. You can put them on dashboards, use them in automations,
and let Alexa or Google control them if you have that set up in Home Assistant.

## Add a bulb

1. **Reset the bulb** the way its maker describes. A bulb that is in another BRmesh set is never
   taken over, so it has to be reset first.
2. In **Developer tools > Actions**, run `brmesh_local.search`. Look for a bulb with the status
   `ready to add` and copy its `device_id`.
3. Run `brmesh_local.adopt`:

   ```yaml
   action: brmesh_local.adopt
   data:
     device_id: "010203040506"
     name: Hall lamp
     seconds: 90
   ```

4. While that runs, switch the bulb off for 5 seconds and on again. Bulbs only listen for a short
   time after they get power.

`confirmed: true` means the bulb answered. If it says `false`, try the light anyway: the bulb may
have joined without being heard. If it doesn't respond, run the action again.

Add bulbs one at a time, so you know which is which.

### Actions

| Action | What it does |
| --- | --- |
| `brmesh_local.search` | Lists the BRmesh bulbs that answer. Changes nothing on them. |
| `brmesh_local.adopt` | Adds a reset bulb. |
| `brmesh_local.forget` | Removes a bulb from Home Assistant by its number. Doesn't reset the bulb. |

## Good to know

- Home Assistant shows the **last command sent**. The bulbs don't report their brightness or color, so
  a change made in another app goes unnoticed.
- A **wall switch** is noticed. Bulbs with power pass on every command under their own Bluetooth
  address, so about every 45 seconds a command is sent for a bulb number that isn't in use. That
  changes no light. A bulb that stays silent is shown as off, usually within a minute or two, or
  longer for one that is hard to hear.
- A bulb that has just been switched on calls out by itself for a minute or two. It is then shown as
  on, also after a quick flick of the switch. This expects the bulb to light up when it gets power.
- **Don't flick the switch five times quickly.** That is how these bulbs are reset.
- Deleting the integration deletes your mesh key. You then have to reset the bulbs to add them again,
  so make a Home Assistant backup first.
- Some of these bulbs can also be paired directly with Alexa. It is not known yet whether a bulb
  obeys both at once.
- BRmesh has only light protection: a 4-byte key and no real authentication. Someone in Bluetooth
  range could work out how to control your bulbs. Don't use them for anything that matters for safety.

## If something goes wrong

- **"This adapter can't broadcast"**: the message gives the reason. The adapter may not support it, or
  Home Assistant may not have access to it. In a container, Home Assistant needs host networking and
  the `NET_ADMIN` and `NET_RAW` capabilities.
- **The search finds nothing**: switch the bulb off and on, then search again straight away. Move the
  bulb closer to the adapter.

When you report a problem, include your bulb's make and model, the `type` that the search shows, your
Home Assistant version and your Bluetooth adapter. **Don't post your mesh key** or your
`.storage` files.

## Remove

Delete the integration in **Settings > Devices & services**, remove it in HACS (or delete the
folder), and restart.

## Credits

The BRmesh protocol was worked out by others, and this would not exist without them:

- [dennispg/esphome-fastcon](https://github.com/dennispg/esphome-fastcon) by Dennis George.
  `protocol.py` is copied from it under the MIT licence.
- [GregoryIvo/brmesh-esphome](https://github.com/GregoryIvo/brmesh-esphome) and
  [Zoft123/ha-esp-ble-bridge](https://github.com/Zoft123/ha-esp-ble-bridge) for protocol notes.

**And the AI.** Claude, an AI assistant, wrote the code, but it was not easy to get it to help! It
first said these bulbs couldn't be controlled directly from Home Assistant. It took being told to dig
deeper, and "could you not build something?", to get here. :-)

This project is not connected with Broadlink, BRmesh, DUSKTEC or Home Assistant.

## Licence

MIT. See [LICENSE](LICENSE), and
[LICENSE-fastcon.txt](custom_components/brmesh_local/LICENSE-fastcon.txt) for `protocol.py`.
