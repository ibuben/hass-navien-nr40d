# Navien NR-40D for Home Assistant

**English** | [Русский](README.ru.md)

[![hacs](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
[![release](https://img.shields.io/github/v/release/ibuben/hass-navien-nr40d?include_prereleases)](https://github.com/ibuben/hass-navien-nr40d/releases)

Local integration for the **Navien NR-40D** room controller (Deluxe ONE and compatible boilers). The **NR-35D** controller is partly supported, see [below](#nr-35d-controller). Home Assistant accepts the controller's connection itself and controls the boiler without the Smart TOK / Sphere cloud.

After installation a Lovelace card `custom:navien-nr40d-card` is available: room temperature, setpoint, heating, away, heating mode, flow temperature and hot water on one screen.

## Card

The card shows up in "Add card" once its JS is loaded. After updating the integration, restart HA and reload the page with Ctrl+F5. If the search finds nothing, add it manually:

```yaml
type: custom:navien-nr40d-card
device: <Navien NR-40D device id>
```

Or **Settings → Dashboards → Resources → Add resource**: `/navien_nr40d/navien-nr40d-card.js`, type JavaScript module. In entity lists the thermostat is called **Boiler**; the device itself is not a climate entity.

```yaml
type: custom:navien-nr40d-card
device: <device id>
entity: climate.navien_nr40d
```

The integration registers the JS module itself. The card finds the related entities (flow temperature, hot water, mode, connection, error) through the device. You can also set them explicitly:

```yaml
type: custom:navien-nr40d-card
entity: climate.navien_nr40d
name: Boiler
water_entity: number.navien_nr40d_water_temp
dhw_entity: number.navien_nr40d_dhw_temp
mode_entity: select.navien_nr40d_heating_mode
away_entity: switch.navien_nr40d_away
```

## Entities

| Entity | Purpose |
|---|---|
| `climate` | On/off, room temperature and setpoint, "Away" preset |
| `select` "Heating mode" | Room temperature / heating water (and "Hot water only" for the Korean boiler) |
| `number` "Heating water temperature" | 40–80 °C |
| `number` "DHW temperature" | 30–60 °C, when the boiler sets hot water by temperature |
| `select` "Hot water level" | Low / medium / high, only for the Korean oil boiler (see below) |
| `switch` "Boiler power", "Away mode" | Same on/off and away mode, handy for automations |
| `sensor` temperature, mode, error | Graphs and the error code explained as in the manual |
| `binary_sensor` controller link, flame, outdoor sensor | Controller connected to the integration, burner on, outdoor sensor present |

The NR-40D accepts setpoints in whole degrees only — that is how the controller works. The NR-35D takes 0.5 °C steps.

## Requirements

- Home Assistant 2024.2 or newer
- An NR-40D controller (or NR-35D, see [below](#nr-35d-controller)) on the same local network as Home Assistant
- The router must send the controller's cloud traffic to the Home Assistant host (see below)

## Router setup

The controller connects to the Navien cloud on its own. Local control starts only once that traffic reaches Home Assistant. On any router with NAT or its own DNS the task is the same: **change the destination, not the protocol**.

**Where the controller connects**

- hosts: `rust2.naviensmartcontrol.com`, `rust.naviensmartcontrol.com` (both currently `178.238.119.229`)
- Navien has servers with the same naming scheme in other regions. That controllers from those regions connect there is not confirmed yet:

  | Region | Names | IP when checked |
  |---|---|---|
  | Korea | `krst.naviensmartcontrol.com`, `krst2.naviensmartcontrol.com` | `43.200.28.247`, `54.116.2.54` |
  | UK / Europe | `ukst.naviensmartcontrol.com` | `52.29.84.244` |
  | China | `cnst.naviensmartcontrol.com` | `54.223.42.154` |

  The exact name your controller uses shows in the router's DNS log. If it is not in this list, please open an issue and we will add it. Cloud IPs can change, so for DNAT it is safer to match the ports than a specific address.
- TCP: `7000` and the range `21000–21010`  
  in practice mostly `7000`, `21001`, `21002`, `21003`. These are fallback entries of the same channel, not different services. If you redirect only some of them, the controller will now and then switch to a missed port and bypass the integration.

**What to do on the router** — any one of:

1. **Destination NAT (DNAT / port forwarding / "virtual server")**  
   TCP from the controller to the cloud addresses and ports above → Home Assistant's IP, same ports. Easiest if the controller resolves DNS itself and connects to the public IP.
2. **Local DNS**  
   Resolve the same names to Home Assistant's IP (static record, hosts, AdGuard, Pi-hole). Works if the controller takes DNS from the router or from that resolver.
3. **Both**  
   More reliable: DNS points to HA, and DNAT catches a controller that has cached the old address.

The menu name depends on the router firmware: Destination NAT, Port Forward, Virtual Server, Address Mapping. What you need is to **rewrite the packet's destination**, not to open the controller's ports to the internet.

While the traffic still goes to the cloud or another host, the integration simply waits and the connection sensor stays off. That is normal.

## Installation

### HACS

1. HACS → Integrations → Custom repositories
2. Add `https://github.com/ibuben/hass-navien-nr40d`, type **Integration**
3. Install **Navien NR-40D** and restart Home Assistant
4. **Settings → Devices & services → Add integration → Navien NR-40D**

### Manual

1. Copy `custom_components/navien_nr40d` to `/config/custom_components/navien_nr40d`
2. Restart Home Assistant
3. Add the integration in the UI

The default listen address is `0.0.0.0` with ports `7000,21001,21002,21003,11001`. Add the rest of `21000–21010` if needed (a range works too: `21000-21010`).

### NR-35D controller

The **NR-35D** (Smart TOK) speaks a different protocol than the NR-40D (frames without the `F7` header). The integration shows its status and can switch the boiler on and off and set the room and flow temperatures (0.5 °C steps). Hot water and away commands are unknown for this controller, so those entities are not created for it. Support is based on a user's capture and has not been verified on this hardware in Home Assistant yet.

**Only the ports differ.** The server is the same: `rust2.naviensmartcontrol.com` (`178.238.119.229`), so the router setup above works as is — both DNAT and local DNS. The ports are different:

- The NR-35D connects to TCP `6000` and the range `11000–11010`. It does not need the NR-40D ports (`7000`, `21000–21010`).
- Redirect **all** of these ports to Home Assistant. If you redirect only some of them, the controller will now and then switch to a missed port and bypass the integration.
- Set the ports `6000,11000-11010` in the integration options (ranges with a hyphen are supported). By default only `11001` is open, and an integration that was set up earlier does not add new ports by itself.

### Docker / HAOS

The Home Assistant container must accept these TCP ports from the host (`host` network mode, or publish `7000` and `21000–21010`; for the NR-35D, `6000` and `11000–11010`). Otherwise the controller cannot reach the integration even if the router already redirects the traffic.

## Limitations of this boiler and controller

On the original temperature-based model these features are not supported:

- summer "hot water only" mode
- quick hot water heating
- half-degree setpoints (25.5 °C)

The boiler's service menu (`S.THE`, DIP switches, outdoor sensor `G.oN`) is not reachable through the controller — only from the boiler panel. The weekly schedule is not written in this version: it is easier to keep it in Home Assistant automations.

### Korean oil boiler profile

For the profile "model 0x55, type 0x00, nation 0x01, room controller 0x0C, main board 0x10 (sub 0), hot water range 1–3" the hot-water-only mode and three hot water levels (instead of a temperature) are supported. Other profiles do not get these commands; temperature-based hot water keeps working on boilers that report temperature bounds.

The exchange of these commands with the official server is confirmed. From Home Assistant, hot-water-only, low and high were checked; the medium level, actual combustion and hot water delivery are not verified. A Korean translation of the integration is included.

## Debugging

Logs: **Settings → System → Logs**, filter `navien_nr40d`.  
Diagnostics: device page → "Download diagnostics".

Want to say thanks? Donations are welcome [USDT ERC20: 0x0e807678C52E1BCAB291233266c7383da7a5f993]
