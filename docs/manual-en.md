# WebSDR – User Manual

For first-time users: from first boot to daily use. Every config page, checkbox and field is explained.

Copyright © DK8DE and contributors · Apache License 2.0

---

## Table of contents

1. [What is WebSDR?](#1-what-is-websdr)
2. [Setup (installation)](#2-setup-installation)
3. [First login and UI](#3-first-login-and-ui)
4. [Recommended first-time order](#4-recommended-first-time-order)
5. [Status](#5-status)
6. [SDR](#6-sdr)
7. [Relays](#7-relays)
8. [Storage](#8-storage)
9. [Web player](#9-web-player)
10. [Display](#10-display) (incl. [hardware / purchase links](#recommended-display-hardware))
11. [Services](#11-services)
12. [Network](#12-network)
13. [Time](#13-time)
14. [Backup](#14-backup)
15. [Update](#15-update)
16. [Logs](#16-logs)
17. [Account](#17-account)
18. [Public player](#18-public-player)
19. [Using the touch display](#19-using-the-touch-display)
20. [Tips & troubleshooting](#20-tips--troubleshooting)

---

## 1. What is WebSDR?

WebSDR is software for a Raspberry Pi (or Linux PC) that receives amateur radio relays via SDR dongles.

It can:

- **record** (MP3) when someone talks (squelch)
- **live-listen** in the browser or on a local USB speaker / touch display
- store recordings on **USB**, **NAS** and/or **FTP**
- offer a **player** on the web

### Important for beginners: listen without a storage target

You do **not** need USB, NAS or FTP to listen live.

- With no storage target, reception runs in **live-only mode**: web and display can listen, but **no recordings** are kept.
- As soon as you enable at least one storage target, recordings are stored and forwarded again.

The **Storage** page shows a warning banner when no target is active.

### Why use multiple SDR dongles?

A single RTL-SDR only covers a limited band around its centre frequency (depending on sample rate).

Examples:

| Situation | Approach |
|---|---|
| Record **2 m and 70 cm at the same time** | Two dongles: one near ~145 MHz, one near ~430 MHz |
| Many channels far apart | Multiple receivers; assign each relay to the matching stick |
| Two identical RTL sticks | Supported – binding uses driver and device index |

Create receivers under **SDR**, assign them per channel under **Relays**.

---

## 2. Setup (installation)

This section matches the installation guide in `README.md`.

Works **in principle on any Debian/Ubuntu Linux PC** (apt), not only on a Raspberry Pi. Recommended and tested: **Raspberry Pi 3B or newer** with Raspberry Pi OS.

### Requirements (Raspberry Pi)

| | |
|---|---|
| Hardware | Raspberry Pi **3B or newer** (4 / 5 fine), microSD (8 GB min, 16 GB+ better), PSU, SDR dongle (e.g. RTL-SDR) |
| OS | **Raspberry Pi OS (Legacy) Lite** (64-bit or 32-bit), no desktop |
| Network | LAN and/or Wi‑Fi so the Pi is reachable |
| Setup PC | Windows/macOS/Linux to write the SD card |

On a normal Debian/Ubuntu PC, skip the image/Rufus steps – use a current system with `apt`, then continue at [Install the software](#24-install-the-software).

### 2.1 Download the operating system

1. Open the official download page:  
   [https://www.raspberrypi.com/software/operating-systems/](https://www.raspberrypi.com/software/operating-systems/)
2. Choose **Raspberry Pi OS (Legacy) Lite** (no desktop – lean and stable for 24/7 use).
3. Download the image (`.img.xz` / `.zip`).

### 2.2 Write the image to the microSD card

1. Download **Rufus** (Windows): [https://rufus.ie/](https://rufus.ie/)  
   (Alternatives: Raspberry Pi Imager, balenaEtcher.)
2. Insert the microSD into the PC.
3. Start Rufus:
   - **Device:** your microSD
   - **Boot selection / image:** the downloaded Raspberry Pi OS file
4. Start → write the image (all data on the card is erased).
5. Eject the card and insert it into the Raspberry Pi.

### 2.3 Set up the Raspberry Pi (network & access)

1. Power on the Pi (PSU + Ethernet if used).
2. On **first boot**, create a user if the image asks for it.
3. Use a monitor/keyboard **or** SSH.
4. Configure networking with:

```bash
sudo raspi-config
```

Under **System Options** / **Network Options**:

- **LAN (Ethernet):** often works by plugging in the cable; set hostname if you want.
- **Wi‑Fi:** enter SSID and password.

Show / remember the IP address:

```bash
hostname -I
```

Example: `192.168.0.41` – you need this later in the browser.

Optional: fixed IP via router DHCP reservation or NetworkManager so the address stays stable.

### 2.4 Install the software

On the Pi (SSH or terminal), download the **latest release**, unpack and run the installer:

```bash
# Fetch latest version number from GitHub
VER=$(curl -sL https://api.github.com/repos/DK8DE/websdr/releases/latest | grep -o '"tag_name": *"v[^"]*"' | head -1 | sed 's/.*"v//;s/"//')
echo "Installing WebSDR ${VER} …"

# Download package
wget "https://github.com/DK8DE/websdr/releases/latest/download/websdr-${VER}.tar.gz"

# Unpack
tar xzf "websdr-${VER}.tar.gz"
cd "websdr-${VER}"

# Make installer executable and run
chmod +x install/install.sh
sudo ./install/install.sh
```

Manual version (check the [Releases page](https://github.com/DK8DE/websdr/releases)):

```bash
wget https://github.com/DK8DE/websdr/releases/latest/download/websdr-1.2.10.tar.gz
tar xzf websdr-1.2.10.tar.gz
cd websdr-1.2.10
chmod +x install/install.sh
sudo ./install/install.sh
```

The installer sets up, among other things:

- apt packages (Python, RTL-SDR, HackRF/SoapySDR, …)
- udev rules and RTL kernel blacklist
- user groups, mount points, journald limit
- Python venv under `~/websdr/`
- systemd units and sudoers
- `ftp.json` / `nas.json` from examples if needed

At the end it prints the config UI URL, e.g. `http://192.168.0.41:8088/`.

### 2.5 Open the website and configure

1. In the browser open: **`http://<pi-ip>:8088/`**  
   (HTTP, not HTTPS.)
2. Initial login: **Admin** / **Admin** – **change the password immediately** (Account).
3. Configure in order (details in the chapters below):

| Tab | What to do |
|-----|------------|
| **SDR** | Select attached receivers, set gain etc., save |
| **Storage** | USB and/or NAS/FTP – or deliberately none for live-only |
| **Relays** | Create relay/channels |
| **Account** | Callsign, password, language |

Then keep services running; check Status and the player.

---

## 3. First login and UI

### Login

| Element | Effect |
|---|---|
| Username / password | Default after install: **Admin** / **Admin** |
| Sign in | Opens the config UI |

### Header (signed in)

| Element | Effect |
|---|---|
| Logo / brand | Back to Status |
| **DE \| EN** | UI language |
| Sun/moon icon | Theme: Auto → Light → Dark |
| Power button | Dialog: Cancel / Reboot / Shut down the Pi |
| Menu button (phone) | Opens/closes the main menu |

### Main menu

Status · SDR · Relays · Storage · Web player · Display · Services · Network · Time · Backup · Update · Player · Logs · Account

**Player** opens the player in a new tab.

Yellow “restart needed” banner: reception still uses old settings – the button restarts the reception service.

---

## 4. Recommended first-time order

1. **Account** – change password, set callsign  
2. **Time** – time zone + NTP (correct filenames)  
3. **SDR** – add and enable dongle(s)  
4. **Relays** – create channels, assign receivers  
5. **Storage** – target(s) or live-only on purpose  
6. **Services** – start reception, check autostart  
7. **Status** – test live listen  
8. optional Display, Web player, Network, Backup  

---

## 5. Status

The page refreshes by itself (no reload).

### Operations (tiles)

| Display | Meaning |
|---|---|
| Multi-RX / reception | Reception service state (`active` = running) |
| Active relays | Number of inputs/outputs |
| Recordings total / today | MP3 counts |
| SD free | Free / total space on the system SD |
| USB / NAS free | Only if that target is enabled |
| SD guard | OK, warn, or storage stop |
| Display | **Active**, **Standby**, or off |
| Centre / sample rate | Current receive parameters |

### Live listen

One row per relay:

| Element | Effect |
|---|---|
| Name / frequency / id | Which channel |
| OPEN/CLOSE badge | Carrier present? (live has no hang) |
| Level bar | Signal vs threshold |
| **Squelch** checkbox | **On:** audible only with open carrier (mutes immediately when carrier drops). **Off:** noise continuously |
| **Listen** / **Stop** | Start/stop browser stream |

Live works **without** USB/NAS/FTP.

### Raspberry Pi

| Display | Meaning |
|---|---|
| Load 1/5/15 min | CPU load |
| CPU temperature | °C |
| RAM | Free / total and usage |
| Uptime | Since boot |
| PSU | OK / not OK (undervoltage) |
| Time sync | OK badge or “no” – link to Time |
| IP / OS / software | Identification |

### Storage & queue

SD thresholds, free space USB/NAS, last recording, open upload jobs.

### Connections

| Row | Meaning |
|---|---|
| SDR, USB, NAS, FTP, time server, player | Target/feature: OK / off / error + detail |
| Display | Touch display attached? Active/Standby/error |
| Local audio | USB sound card ready? |
| Service reception / upload / web / display | systemd running? Autostart on/off? |

---

## 6. SDR

Manage receiver hardware here.

### Why multiple receivers?

See [section 1](#1-what-is-websdr): e.g. **2 m and 70 cm at once**. Each stick has a centre frequency and bandwidth; relays far outside are missed. With two sticks you split the bands.

### Per receiver

| Element | Effect |
|---|---|
| **Enabled** checkbox | Receiver is used |
| **Device** | Pick from detected sticks (driver, index, serial) |
| **Hardware offset** (kHz) | Correction if the device is frequency-shifted |
| **PPM** | Fine crystal correction |
| **Gain** (dB) | Overall sensitivity (RTL etc.) |
| **LNA / VGA / Amp** | Gain stages on HackRF etc. |
| **Sample rate** (Hz) | IQ rate – usable bandwidth around centre |
| **Block length** (ms) | Processing block |
| **Centre mode** | **Automatic** from this receiver’s relays, or **Manual** |
| **Centre manual** (MHz) | Only in manual mode |
| **Save** | Write config |
| **Delete receiver** | Remove (with confirm) |

### Add receiver

| Element | Effect |
|---|---|
| Device pick | Only free/detected devices |
| Add | Create a new receiver block |

If reception is running, adding may be locked – stop reception briefly.

### Audio / recording quality (bottom)

| Element | Effect |
|---|---|
| Audio sample rate | AF rate (typically 16000) |
| MP3 bitrate | Quality/size of recordings |
| **Split file after (minutes)** | Long openings without squelch close are split into new MP3s (appear sooner in the player). Default **5**, **0** = off |
| **Discard noise-only** checkbox | Do not keep clips without real signal |
| Save / Save & restart reception | Write config; second button applies immediately |

---

## 7. Relays

List of channels; **New** opens the editor.

### Edit relay – basics

| Element | Effect |
|---|---|
| **ID** | Technical id (fixed after create) |
| **Name** | Display name |
| **Frequency** (MHz) | Receive frequency |
| **Receiver** | Which SDR – empty = first active. Assign 70 cm channels to the 70 cm stick here |
| **Modulation** | NFM (typical for relays), WFM, USB, LSB |
| **Bandwidth** (kHz) | Channel filter; empty = automatic |
| **Comment** | Free text |
| **Enabled** | Channel is received |
| **Record** | On squelch open, write an MP3 (needs a storage target) |

### Input (optional)

| Element | Effect |
|---|---|
| **Record input** | Second virtual channel (shift) |
| **Shift** (kHz) | Offset of input vs relay frequency |

### Squelch (recording)

| Element | Effect |
|---|---|
| **Threshold** | 0 = automatic via idle level; else fixed |
| **Open ratio** | How far from idle to open |
| **Hang** (s) | How long recording stays “open” after signal ends |
| **Tail** (s) | Extra trailing audio at the end |
| **Prebuffer** (s) | Audio just before open included in the file |

**Note:** Hang/tail apply to **recording**. Live listen (Status/Display) mutes **immediately** when the carrier ends – no tail.

### Filter

| Element | Effect |
|---|---|
| Highpass / lowpass (Hz) | Limit AF band |
| Notch (Hz, comma-separated) | Notch tones |

### Buttons

| Button | Effect |
|---|---|
| Save | Write config |
| Save & restart reception | Apply immediately |
| Delete | Remove relay |
| Back | To list |

---

## 8. Storage

### Targets (checkboxes at top)

| Checkbox | Effect |
|---|---|
| **FTP** | Upload recordings/index via FTP/FTPS |
| **USB** | Write to USB media |
| **NAS** | Write to network share (CIFS) |
| **Ignore NAS if FTP OK** | Ease NAS queue when FTP works |
| **Save targets** | Apply checkboxes |

**None checked:** live-only mode – listen yes, recordings no. Yellow banner on the page.

### FTP

| Element | Effect |
|---|---|
| Host, port, user, password | Credentials |
| Remote directory | Folder on the server |
| **FTPS** | Encryption |
| **Verify TLS** | Strict certificate check |
| **Passive** | Passiveive FTP (usually needed behind NAT) |
| Max files / days remote | Server cleanup |
| Save / Test / Save & test | Store and verify |

### USB

| Element | Effect |
|---|---|
| Status line | Mounted? Filesystem? Free space? |
| UUID | Stick partition |
| Mount point / subdir | Where files go |
| Cleanup below … GB free | Delete old files when space is low |
| Save / Mount | Settings; mount the stick |

### NAS

| Element | Effect |
|---|---|
| Server, share, subdir | UNC path |
| User, domain, password, SMB version | Login |
| Mount point, min free | Local path and cleanup |
| Save / Mount / Test | As USB |

### SD guard

| Element | Effect |
|---|---|
| Warn / stop / resume (GB free) | Warn, stop recordings, later allow again when SD is low |
| Save | Apply thresholds |

### After a failure: refill targets

See [Backup](#14-backup): restore bundle, remount USB/NAS, sync USB↔NAS, rebuild index, re-upload.

---

## 9. Web player

| Element | Effect |
|---|---|
| Enable player | Local player at `/player/` |
| Publish embeds | Generate embed code |
| Default language / theme | For new visitors without a cookie |
| Public HTTPS base URL | Absolute links/embeds (needed behind HTTPS) |
| Title / copyright | Header and footer |
| Start zoom | Initial timeline span |
| Colours | Appearance |
| Save | Apply |

---

## 10. Display

Optional: touch display + USB speakers. Without hardware you can ignore this page.

### Recommended display (hardware)

WebSDR targets a **3.5″ IPS touch display** over SPI:

| Part | Chip (for comparison) |
|---|---|
| LCD driver | **ST7796** (often ST7796S) |
| Touch controller | **FT6336U** (capacitive, I²C) |
| Resolution | **320×480** |
| Connection | SPI + I²C, typically a 14–16-pin header/FPC |

**Purchase examples** (AliExpress; listings may disappear):

- https://de.aliexpress.com/item/1005013301088338.html
- https://de.aliexpress.com/item/1005012619618051.html
- https://de.aliexpress.com/item/1005008177865509.html

If the links are dead: search for **SPI IPS 3.5" 320x480 Touchscreen** and check the listing for **ST7796** and **FT6336U**. Other controllers (e.g. ILI9488 + XPT2046) will not work without software changes.

**Adapter board:** The program repository includes (or will include) an adapter board that connects the Raspberry Pi **40-pin GPIO** to the display (SPI/I²C/backlight/touch wired). That avoids free-hand wiring on the pin-header module.

**Audio:** On newer Raspberry Pis **without a headphone jack**, a **USB sound card** (speakers/headphones) is recommended for local listening. Older models with a 3.5 mm jack can often use that directly.

**More displays:** Support for additional display types is planned. If you need a specific module (SPI, touch over I²C, or other controllers), get in touch – matching drivers can be added.

### Live status

| Display | Meaning |
|---|---|
| Service | Display service active? |
| SPI / I2C | Buses/hardware seen? |
| Display | Active / Standby / off |
| USB audio | Sound card OK? |
| Error | Last message |

### Local audio

| Element | Effect |
|---|---|
| **Enable** | ALSA playback from LiveHub |
| Output device | Specific card or automatic |
| Volume 0–100 | Start volume (display can change it) |
| Default relay | Fallback if none selected |
| Latency | Buffer: low = faster, safe = more robust |
| **Start playback with service** | Autostart monitoring |
| Test tone | Short tone to check the card |
| Live: relay + Start/Stop/Mute | Immediate control |

**Restored after restart:** Everything you set on the display (or via live controls) is kept – selected listen stations, volume and mute. After a Pi, display-service or reception restart, the same values come back.

### Touch display

| Element | Effect |
|---|---|
| **Enable** | GUI on the SPI display |
| Controller / touch | ST7796 / FT6336U |
| Width / height | Resolution (typically 480×320) |
| SPI clock | Higher = faster redraw |
| Rotation | 0 / 90 / 180 / 270° |
| Brightness 0–100 | LED pin **on/off only** (PWM flickers on these modules). 0 = off, otherwise on. Value is also sent to the display chip; intermediate levels only if the panel supports it |
| Theme | Colour scheme |
| Callsign | Text next to “WebSDR” in the header |
| Start view | Relay list |
| Power-off after seconds | Idle time |
| **Auto power-off** | Standby after idle – **must be checked**, or the display stays on |
| **Wake on touch** | Touch ends standby |
| **Invert LED polarity** | Only if display stays dark despite brightness (default unchecked: HIGH = on) |
| **Invert colours** | For some IPS panels |
| Save | Service applies values |

---

## 11. Services

Table per service (reception, upload, web, display):

| Element | Effect |
|---|---|
| State | active / inactive / … |
| Autostart on/off | After boot? |
| Start / Stop / Restart | Immediate control |

Reception ends recordings cleanly (SIGTERM). Stopping web disconnects your config page.

---

## 12. Network

| Element | Effect |
|---|---|
| Save hostname | Device name on the network |
| Wi‑Fi scan / connect | SSID + password |
| Saved networks | Autoconnect, forget |
| Network confirm | After risky changes, confirm within ~120 s or rollback |

---

## 13. Time

| Element | Effect |
|---|---|
| Save time zone | Local display |
| NTP on/off + servers | Keep clock in sync |
| Sync display | Also as a badge on Status |

Without NTP, recording timestamps can be wrong.

---

## 14. Backup

### What is in a bundle?

- full config including SDR, relays, storage, display, local audio, player
- optional FTP/NAS passwords and login
- local audio state (listen stations, volume, mute)  
**Not** included: NetworkManager profiles, the MP3 files themselves (those live on USB/NAS/FTP).

### Typical controls

| Element | Effect |
|---|---|
| Export without / with secrets | Download JSON |
| Secrets on disk checkbox | Whether USB/NAS mirror includes passwords |
| Mirror now | Write bundle (+ branding) to mounted targets |
| Restore from disk | Restore bundle from USB/NAS |
| Replace relays checkbox | Import overwrites the full relay list |
| Sync NAS→USB / USB→NAS | Align archives between disks |
| Rebuild index on disk | Regenerate player index |
| Re-upload | Push the queue again |
| Upload import file | Apply a bundle from your PC |
| Factory reset | Reset config (recordings kept), phrase `RESET` |

### Recovery after failure (step by step)

**A) Config lost / Pi reinstalled**

1. Reinstall WebSDR (chapter 2).  
2. Under **Backup**, import the bundle (download or from USB/NAS).  
3. Enable secrets if passwords were included.  
4. **Services** → start reception/upload/display.  
5. Check **Status**.

**B) USB stick was missing, now back**

1. **Storage → USB**: correct UUID, save & mount.  
2. Status “mounted”?  
3. Optional **Backup → Sync** NAS→USB if NAS has the newer copy.  
4. Upload service running? Check open jobs on Status.

**C) NAS was offline**

1. Check network and NAS credentials, mount.  
2. Sync USB→NAS or re-upload, depending on where files are.  
3. If FTP is authoritative and NAS is only a mirror: note “Ignore NAS if FTP OK”.

**D) Everything gone except the FTP server**

1. Import a previously exported config bundle.  
2. Enable FTP, test.  
3. Rebuild index / restore from a disk mirror if available.  
4. Check the player URL.

Rule: **export or mirror to USB/NAS regularly** before something breaks.

### Recording database (SQLite)

From version 2 the Pi keeps a **catalog** of all recordings and their delivery state (USB/NAS/FTP) in a SQLite database (`~/websdr/db/websdr.db`). Load stays small even with hundreds of thousands of recordings: queues, counters and index changes come from indexed queries instead of directory scans.

- **The files remain the source of truth.** MP3 + JSON stay on SD/USB/NAS (the SD now uses `recordings/<relay>/<day>/`; old flat files are sorted in the background). The database can always be rebuilt from them.
- **Daily backup:** a verified, compressed snapshot is kept locally (`~/websdr/db_backups`, last 7) and on **every enabled USB/NAS** under `backup/db/` (last 14). A drive attached later receives the latest snapshot. A snapshot is also taken before each update (tag `preupdate`).
- **Self-healing:** if the database is missing or damaged (e.g. after a power loss), the upload service restores the latest usable snapshot at startup and reconciles it with the files; without a snapshot it rebuilds the catalog from the files. The damaged file is kept as `websdr.db.corrupt-…`.
- **Config history:** every save of `config.json` is also recorded in the database (last 200 versions), so it is part of every snapshot on SD, USB and NAS. Passwords are not included (FTP, NAS and login are separate files). If `config.json` is missing after a restore it is recreated automatically from the history; fetch an older version under **Backup → Config history** or with `db_tools.py config-restore [ID]`. Existing config bundles are unchanged.

Under **Backup → Recording database**: back up now, full check, restore a saved snapshot (the current state is saved first, then reconciled with the files) and rebuild from files.

Command line (on the Pi, in `~/websdr/bin`):

| Command | Effect |
|---|---|
| `../venv/bin/python db_tools.py status` | size, integrity, counters, snapshots |
| `... db_tools.py backup` | take a snapshot now |
| `... db_tools.py list` | list snapshots |
| `... db_tools.py restore [name]` | restore (default: newest) |
| `... db_tools.py rebuild` | rebuild the catalog from the files |

**E) Database damaged / SD card replaced:** install WebSDR, import the config bundle, attach the USB/NAS holding `backup/db/` and restore the newest snapshot under **Backup → Recording database** (or rebuild). The upload service then keeps verifying delivery state by itself.

---

## 15. Update

| Element | Effect |
|---|---|
| Check again | Ask GitHub for a newer version |
| Changelog | What changed |
| Apply | Download and install the release `tar.gz` (config/passwords/recordings kept) |

**Updating to version 2 (SQLite):** on first start the upload service imports the existing recordings and the previous upload state (`upload_state.json`, kept as `upload_state.json.pre-sqlite`) into the database. This takes roughly one minute per 20,000 recordings, during which the queue waits. Afterwards old recordings are sorted into `relay/day` folders in the background.

Also shown on the Status page. CLI: see README.

---

## 16. Logs

View/export service journals – useful for reception, upload or display faults.

---

## 17. Account

| Element | Effect |
|---|---|
| Callsign + save | Player title and display header |
| Username / new password / repeat | Change login |
| Save account | Apply |
| Log out | End session |
| Save UI language | Default DE/EN for config |

---

## 18. Public player

Timeline, marks, live if enabled, language/theme. Locally often `/player/`, publicly via the HTTPS base URL from Web player settings.

---

## 19. Using the touch display

Compatible hardware and purchase links: [Recommended display](#recommended-display-hardware).

| Action | Effect |
|---|---|
| Tap a relay | Add/remove from monitor list |
| Play / Stop / volume / mute | Control playback |
| Swipe list | Scroll |
| Someone talks (monitored) | List centres that station; display wakes from standby |
| During speech | Display stays on |
| Afterwards idle | Auto-off (if checkbox enabled) |

Listen selection, volume and mute are saved and restored automatically after every restart – you do not need to tap the stations again.

---

## 20. Tips & troubleshooting

| Symptom | Check |
|---|---|
| No reception | Status → reception service; SDR enabled; relays enabled |
| Live is only noise | Squelch checkbox on the live row |
| No MP3s | Storage target on? Relay “Record”? SD guard stop? Live-only mode? |
| 2 m and 70 cm missing one band | Second SDR + assign relays |
| Display stays on | “Auto power-off” checkbox |
| Display dark | Brightness; LED polarity; service |
| After stick change nothing stored | Re-pick USB UUID, mount, sync |
| No network after change | 120 s confirm / rollback |

Deeper technical notes: `DOKU.md`. Short install also in `README.md`.
