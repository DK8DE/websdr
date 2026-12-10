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
21. [Transcript](#21-transcript)

---

## 1. What is WebSDR?

WebSDR is software for a Raspberry Pi (or Linux PC) that receives amateur radio relays via SDR dongles.

It can:

- **record** (MP3) when someone talks (squelch)
- **live-listen** in the browser or on a local USB speaker / touch display
- store recordings on **USB**, **NAS** and/or **FTP**
- offer a **player** on the web
- optionally produce **transcripts** (text for recordings) – locally on the Pi or remotely with **Transcript** (chapter 21)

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

Works **in principle on any Debian/Ubuntu Linux PC** (apt), not only on a Raspberry Pi. **Recommended: Raspberry Pi 5 with 4 GB RAM** (ramdisk, SD wear reduction); minimum **3B**.

### Requirements (Raspberry Pi)

| | |
|---|---|
| Hardware | **Recommended: Raspberry Pi 5 with 4 GB RAM** – then install sets up a ramdisk and spares the microSD. Minimum: Pi **3B or newer** (with less than 3 GiB RAM, recordings stay on the SD). microSD (8 GB min, 16 GB+ better), PSU, SDR dongle (e.g. RTL-SDR) |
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

On the Pi (SSH or terminal), download and run the bootstrap script – it fetches the latest version, unpacks it and starts the installer:

```bash
wget -O install-websdr.sh https://github.com/DK8DE/websdr/releases/latest/download/install-websdr.sh && chmod +x install-websdr.sh && sudo ./install-websdr.sh
```

Not in the latest release yet? Use `main`:

```bash
wget -O install-websdr.sh https://raw.githubusercontent.com/DK8DE/websdr/main/install/install-websdr.sh && chmod +x install-websdr.sh && sudo ./install-websdr.sh
```

Pin a version (optional, see the [Releases page](https://github.com/DK8DE/websdr/releases)):

```bash
sudo ./install-websdr.sh 1.2.10
```

The installer sets up, among other things:

- apt packages (Python, RTL-SDR, HackRF/SoapySDR, …)
- udev rules and RTL kernel blacklist
- user groups, mount points, journald limit
- swap off; with **≥ 3 GiB RAM** a ramdisk at `/mnt/websdr-ram` for recordings, with **less than 3 GiB** recordings on the SD under `~/websdr/recordings` (set at install/update from `/proc/meminfo`)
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

Status · SDR · Relays · Storage · Web player · Display · Services · Network · Time · Backup · Player · Logs · Update · Account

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
8. optional **Web player** (HTTPS URL, live, password, domain allow-list, embeds), Display, Network, Backup  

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

SD thresholds, free space USB/NAS, last recording, open upload jobs. Delivery order is typically USB → NAS → FTP (depending on enabled targets).

### Transcripts (if service active)

Counters, running jobs with progress, waitlist, errors/skipped; actions retry / discard / junk. Controls under **Services**.

### Connections

| Row | Meaning |
|---|---|
| SDR, USB, NAS, FTP, time server, player | Target/feature: OK / off / error + detail |
| Database | SQLite catalog: size, number of recordings, age of the last backup. **Error** if the check fails, the last backup failed or is older than 3 days (chapter 14) |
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
| **Hardware offset** (kHz) | Coarse LO offset (e.g. upconverter), not crystal error |
| **PPM** | Fine crystal correction – **per receiver/dongle** (see below) |
| **Gain** (dB) | Overall sensitivity (RTL etc.) |
| **LNA / VGA / Amp** | Gain stages on HackRF etc. |
| **Sample rate** (Hz) | IQ rate – usable bandwidth around centre |
| **Block length** (ms) | Processing block |
| **Centre mode** | **Automatic** from this receiver’s relays, or **Manual** |
| **Centre manual** (MHz) | Only in manual mode |
| **Save** | Write config |
| **Auto PPM** | Measures carriers at relay QRGs and sets PPM (RTL-SDR; see below) |
| **Delete receiver** | Remove (with confirm) |

### Frequency correction (PPM)

Each dongle has a slightly different crystal. Relays then look slightly shifted on the waterfall, and audio can sound scratchy or sit at the channel edge.

| Action | Effect |
|---|---|
| **PPM** manually | Enter an integer (typical 0…±100; older DX Patrol often ~26), save, restart reception |
| **Auto PPM** | Reception pauses briefly; known relay frequencies for this receiver are measured; PPM is written and reception restarted |

Notes:

- Correction is **per receiver** – calibrate two dongles separately.
- For **Auto PPM**, at least one relay should be transmitting (clear carrier). Without a signal the measurement aborts.
- Correction is applied softly via the LO frequency (also for tuners without hardware PPM, e.g. FC0013).
- After save or auto-calibration, check the waterfall briefly; nudge PPM by a few units if needed.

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
| **Transcript output** / **Transcript input** | Text via whisper.cpp (scrolling caption in the player). Output on by default, input off (usually the same QSO); global service under Services |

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

See [Backup](#14-backup) (especially “Backup and restore at a glance” and “When storage targets are unreachable”): restore bundle, remount USB/NAS, sync USB↔NAS, rebuild index, re-upload.

---

## 9. Web player

Everything under **Web player** controls the **local** player (`/player/` on the Pi) and the **public** mirror on web space (FTP). Save with **Save player**; branding/embeds appear online after the next site sync (upload service).

### Basic settings

| Element | Effect |
|---|---|
| **Enable local player** | Player at `/player/` on the Pi |
| **Upload full player site via FTP** | `index.html`, search, marks, etc. to web space |
| **Upload single players (iframe) via FTP** | Create and upload archive embeds `RELAY.html` |
| Default language / theme | DE/EN and Auto/Dark/Light for new visitors without a cookie |
| Public HTTPS base URL | Absolute address without trailing slash, e.g. `https://example.org/websdr` – required for embeds, live and password protection |
| Title / copyright | Header and footer (empty copyright → year + callsign from Account) |
| Start zoom | Initial timeline span (15 min … 24 h) |
| Logo dark / light | Upload or delete PNG/JPG |
| **Offer marks publicly** | “Marked” page and mark button on the **full** website |
| **Allow download on the player page** | MP3 download on the **full** website (`index`) only. Embed download is per **domain** (below) |
| **Show transcripts in the player** | Scrolling text on playback (needs transcript service, chapter 11) |
| Hide header / footer | Logo, title, marks, language, theme or copyright off |
| Calendar open at start | Timeline calendar expanded |
| **Day restore in the calendar** | Reload red archive days (PHP `restore.php`, HTTPS recommended; limits: 24 h online, max. 7 days/IP) |
| Transparent background | Good for iframes on other sites |
| Colours (dark/light) | Brand colours; checkbox resets to defaults |
| Save | Config + branding; FTP mirrors the site on the next sync |

### Online access and allowed embed domains (important)

Two separate mechanisms – do not confuse them:

| What | Protects / controls | Login required? |
|---|---|---|
| **Online player access** | The **full** player site: `index`, search, marks, live and archive on web space. Files go through `media.php`. Per-user relay rights | Yes (username + password, browser token) |
| **Allowed embed domains** | Which third-party sites may use **archive iframe**, **live iframe** and optionally **download in embed** | **No** – embeds never ask for the password |

**Access / user management**

| Element | Effect |
|---|---|
| Protect player site with login | Enable (needs ≥1 active user with password) |
| **User management** | Create users: name, password, allowed output relays (inputs follow) |
| All relays | Grants every current output channel |
| Max. failed attempts / lockout | Brute-force protection per IP |
| Apache note | Needs Apache with allowed `.htaccess` (typical shared hosting) |

An existing single password migrates on save to user `admin` with all relays. Deleting a relay also removes it from user lists.

Login attempts (user, IP, browser, OK/fail) are written on the web host and pulled into the Pi database during **FTP upload** – see **Logs → Logins** (last 100; CSV download of all).

The **local** player at `/player/` on the Pi does not use this online access (config UI login is separate, chapter 17).

**Domain allow-list**

| Element | Effect |
|---|---|
| **Allow all domains** | Any site may embed the published players |
| **Allow download in embeds (all domains)** | Only when “Allow all” is on – download button in embeds |
| Domain list (if not “all”) | **Base URL only** per entry (`https://example.org` – paths like `/websdr` are stripped) |
| **Archive player** | Relay `iframe` (`DB0XX.html`) allowed from that origin |
| **Live** | `live.html` embed allowed from that origin |
| **Download** | Download button in embeds from that origin |
| Add / remove | Manage the list |

**Practice:** Set a password for the full public site. Add your homepage (e.g. `https://example.org`) with the hooks you need. Other sites without an entry cannot frame the embeds. Marks are intentionally **not** available in embeds.

After changes: save and wait for site sync (or check the upload service) so `branding.json`, CSP and PHP on web space are current.

### Live listening in the public player

Visitors can **listen live** without opening a router port: the Pi only connects **outbound** (HTTPS) and pushes short MP3 snippets to web space; the browser fetches them there. With no listeners, no encoder runs.

Requirements: **HTTPS base URL**, FTP/web space with **PHP**, live enabled, at least one live channel, site sync (`live-ingest.php`).

| Element | Effect |
|---|---|
| Offer live in the public player | Live card on the website |
| Channels (checkboxes) | Which relays may go public live |
| Offer RF spectrum | Waterfall/spectrum in the live area |
| A/V delay | Align carrier/level UI with audio (0–15 s) |
| MP3 bitrate | 16–64 kbit/s (32 is enough for speech) |
| Segment length | 0.5–2 s; smaller = less delay, more load |
| Max. simultaneous live channels | Encoder limit on the Pi |
| Generate new secret | Renew Pi ↔ web space signature (then sync) |
| Status line | Whether the Pi serves fresh `live/status.json` |
| MP3 stream link per channel | Continuous stream for VLC/apps – host must allow long PHP runtimes |

**Visitors (full site):** Active now · Listen · Mix · Spectrum/waterfall. Typical delay 2–4 s. With **online player access** enabled, the **entire** full site (including Live) stays behind username/password — even if Live is allowed for embeds. Relays shown depend on the user’s rights. Without protection, Live/archive follow the normal config. Calendar = heat map (more recordings → stronger colour).

### Embed live (iframe)

Dedicated live panel without archive timeline, file `live.html`.

| Element | Effect |
|---|---|
| Channels in the live panel | Which **outputs** and **inputs** appear in the embed (and on the site live panel) – selectable separately |
| Embed code / preview | Appears when live is on, channels selected and HTTPS URL set |
| Parent page | The embedding origin needs the **Live** checkbox (or “Allow all domains”) |

The iframe reports its height to the parent via `postMessage` (no scrollbar needed). Audio analysis in the embed needs enough height – the frame grows with the content. The consent banner is not shown in embeds.

### Embed archive player (iframe)

Below the form: **Embed (iframe)** – one snippet per active relay (`RELAY.html`) plus preview link. Requires **Upload single players (iframe) via FTP** and a domain with **Archive player** (or all domains). Input and output of a relay can appear together when input is enabled.

### Transcripts (optional)

Under **Services** (chapter 11) you can choose local on the Pi or **remote** via **Transcript** (chapter 21). Per relay under **Relays → Edit**: separate checkboxes **Transcript output** and **Transcript input** (input off by default). Text as scrolling caption in the player; online search via FTP SQLite (magnifier).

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

Reception ends recordings cleanly (SIGTERM). Stopping web disconnects your config page. The transcript worker runs at low priority and does not disturb reception.

### Transcript

Card below the services table. Two execution modes:

| Mode | Meaning |
|---|---|
| **Local on the Pi (whisper.cpp)** | Whisper service runs on the Raspberry Pi (installer or `install_whisper.sh`) |
| **Remote (Transcript)** | Pi only fills the queue; speech recognition on a Windows/Linux PC with **Transcript** (chapter 21). Ramdisk is freed after NAS/USB; FTP continues and transcript files are backfilled later |

| Element | Effect |
|---|---|
| Transcript enabled (queue) | Enqueue new recordings (relay checkboxes) on/off |
| Execution | Local or remote (see above) |
| Language | Default for local recognition / metadata |
| Model / nice / parallel jobs / dynamic / VAD … | Only relevant for **Local** |
| Minimum duration (s) | Skip shorter clips |
| Backfill archive + batch/order | Enqueue older recordings |
| Publish online search | Search SQLite via FTP for the player magnifier |
| Save / Save & restart service / Backfill now | Apply; restart only for the local worker |

On **Status**: queue; for Local, running jobs (VAD/Whisper %); for Remote, the mode hint; errors and actions (retry / discard / junk).

### Fault alerts via Telegram

Below the services table is the **Fault alerts via Telegram** card: the Pi sends a message to your phone when something fails. It only connects outbound to Telegram – nothing is opened on your router.

**Phone setup (once):**

1. In Telegram search for **@BotFather** (blue check), open the chat and send `/newbot`.
2. Choose a name and a username for the bot (username must end in `bot`). BotFather replies with the **token** (e.g. `123456789:AAH…`) – paste it here.
3. Search for your new bot in Telegram, open it and tap **Start** (or send `/start`). Without this step it may not write to you.
4. Press **Find chat ID** here – the number is filled in automatically. (For a group: add the bot to the group, write something there, then find the ID.)
5. Tick **Enable Telegram alerts**, **Save**, then **Send test message** – it appears on your phone immediately.

| Alert on … | Meaning |
|---|---|
| Reception fault | Reception service stopped or the SDR delivers no data |
| Upload/config web stopped | Service not running |
| Storage target unreachable | USB/NAS/FTP: recordings pile up longer than configured |
| Database | Integrity problem or outdated backup |
| Disk space low | SD guard reports warning/stop |
| Temperature | CPU above the configured limit |

You can set the **delay** (default 3 min – avoids false alarms on restarts), **reminder** (default every 6 h), the **backlog time** for storage targets and the **temperature limit**. When everything is fine again an optional **all-clear** is sent. The token is stored in its own file on the Pi (`telegram.json`, readable only by the user) and is not part of the normal configuration backup.

The table also contains a **Database (SQLite)** row. It is not a separate systemd service but an embedded database running inside the upload service, so there is no start/stop. It shows state, size, recordings and the age of the last backup; buttons: **Check** (full integrity check), **Back up now** (snapshot) and **Manage** (Backup page, chapter 14).

---

## 12. Network

| Element | Effect |
|---|---|
| Save hostname | Device name on the network |
| Wi‑Fi scan / connect | SSID + password |
| Saved networks | Autoconnect, forget |
| Network confirm | After risky changes, confirm within ~120 s or rollback |
| Fallback access point | Hotspot with no LAN/Wi‑Fi uplink; DHCP; default SSID `WebSDR`, password `hamradio`; UI at `http://192.168.4.1:8088/` |
| LAN DHCP rescue | Only when Ethernet has link **without** a real IP: add `192.168.4.2` (direct cable without router DHCP; laptop e.g. `192.168.4.10`). Once DHCP assigns a normal address, `4.2` is removed again. |

The fallback AP starts when enabled and there is no usable uplink: neither LAN with cable and a normal IP (not only `192.168.4.2`) or a statically configured LAN address, nor a **connected** client Wi‑Fi. A saved Wi‑Fi profile that is offline does not block the AP. After boot there is about **20 s** grace, then hotspot `WebSDR` via **hostapd** (2.4 GHz channel 6, password `hamradio`) at `http://192.168.4.1:8088/`. Address `4.1` appears only once the beacon is actually transmitting. If LAN comes back later, the AP **stays up while clients are connected**. Installation also sets the Wi‑Fi country (DE) and hostapd.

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

### Schedule (automatic backup)

At the top of the page: scheduled bundles/DB backups (optional Telegram hint).

| Element | Effect |
|---|---|
| Schedule enabled | Automation on |
| Interval (days) | Every N days |
| Times | Comma-separated, local time |
| Save / Run now | Store the plan or run immediately |
| Now / next / last slot | Orientation |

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

### Backup and restore at a glance

This section summarises **what** is backed up, **how** a restore proceeds and **what happens when storage targets are unreachable**.

#### What is backed up, and how?

| What | Where | When | Retention |
|---|---|---|---|
| Recordings (MP3 + JSON + waveform) | Always written to the **SD** first (`recordings/<relay>/<day>/`), then delivered to every enabled target **USB**, **NAS**, **FTP** | continuously, newest first | SD: `local_days` (default 7 days) and only once all required targets have the file; USB/NAS: by “clean up below … GB free” or retention days; FTP: `remote_days` |
| Database (catalog, delivery state, config history) | **SD** (`~/websdr/db_backups`) and **every enabled USB/NAS** under `backup/db/` | daily; also before every update and via **Back up now** | 7 locally, 14 per drive |
| Config bundle (`config-bundle.json`, branding) | every enabled USB/NAS under `backup/` | refreshed automatically when the copy is older than one hour; immediately with **Mirror now** | latest version only |
| Config versions | in the database (hence in every database snapshot); additionally `~/websdr/config_backups` | on every save | database: 200 versions, `config_backups`: 30 files |
| Passwords (FTP, NAS, login) | only in the bundle, only with **Secrets on disk** ticked or on manual export | – | – |
| Index / player page | regenerated from the recordings; copy on USB/NAS under `data/` | on every new recording (changed files only) | – |

Important: a database backup contains **no audio files**. The recordings themselves are only protected by USB, NAS and FTP – they are the real backup. At least **one** target besides the SD should always be enabled and reachable.

#### Backing up manually

1. **Backup → Recording database → Back up now** takes a snapshot immediately and mirrors it to every reachable drive. The “Last backup” line shows time, file name and errors.
2. **Backup → Mirror now** writes the config bundle to USB/NAS.
3. **Export** (with/without secrets) downloads the bundle to your PC – recommended as an extra copy in case USB and NAS fail at the same time.
4. Command line: `../venv/bin/python db_tools.py backup`.

#### Restore – how it proceeds

| Situation | What to do | Duration (rule of thumb) |
|---|---|---|
| Database damaged or missing (e.g. power loss) | **Nothing.** The upload service notices at startup, restores the newest usable snapshot and reconciles it with the files. The damaged file is kept as `websdr.db.corrupt-…`. | seconds to a few minutes |
| Bring back a specific older state | **Backup → Recording database**: pick a snapshot → **Restore selected snapshot** | about 16 s with 100,000 recordings |
| No usable snapshot | **Rebuild database from files** (or `db_tools.py rebuild`) | about 1 minute per 100,000 recordings |
| `config.json` lost or saved wrongly | **Backup → Config history** → pick a version → restore; then restart services. Alternatively the bundle from USB/NAS (**Restore from disk**) | seconds |
| New SD card | Install WebSDR (chapter 2) → import the bundle → attach USB/NAS → restore the newest database snapshot | chapter 2 + a few minutes |

When a snapshot is restored, this happens in order:

1. The chosen snapshot is unpacked and **verified** (integrity, tables). If it is damaged the process aborts and the current state stays untouched.
2. The **current state is saved first** (snapshot tagged `prerestore`). Such safety copies are never chosen automatically as the “newest state”.
3. The content is replaced – also while services are running; no restart needed.
4. The catalog is **reconciled with the actual files**: recordings made after the snapshot are added; recordings no longer present locally are marked “not local”; the USB/NAS archive catalog is re-read and the index regenerated.
5. If `config.json` is missing it is recreated from the config history.
6. A message states how many recordings were added and how many are no longer local.

A **rebuild from files** determines delivery state anew: recordings older than 24 hours count as done for FTP (the ongoing reconcile fetches missing files); for USB/NAS a recording counts as done if the MP3 exists in the archive, otherwise it stays open and is uploaded. It runs in the background; progress is shown on the **Recording database** card.

#### When storage targets are unreachable

**Basic principle:** recording **always goes to the SD first**. A USB, NAS or FTP outage does not stop recording; files stay in the queue and are delivered automatically once the target is back (newest recordings first). Failed deliveries are retried after about a minute; USB and NAS are checked and remounted if needed on every pass.

**How you notice**

| Where | Sign |
|---|---|
| **Status → Connections** | The target’s row (USB, NAS, FTP) shows **error** with detail (e.g. “not mounted”, login, timeout) |
| **Status → Storage & queue** | Open jobs per target rise; “last errors” names the reason |
| **Status → Operation** | SD guard shows warning or stop |
| **Backup → Recording database** | In the list of saved states, new snapshots lack the USB/NAS entries (LOCAL only); “Last backup” shows an error if the backup itself fails |
| **Logs → Upload** | Lines like “FTP not reachable … USB/NAS still tried” |

**What happens meanwhile**

- Other targets keep working: if only the NAS is down, USB and FTP run normally.
- The SD is **not cleaned up** while a required target does not yet have the file – recordings are never deleted before they are safely elsewhere. The price is that the SD fills up.
- When free space gets low, the **SD guard** warns (default: below 2 GB), **recording stops** below 1 GB and resumes at 3 GB (thresholds under **Storage → SD guard**). Recordings during the stop are missing.
- Database snapshots continue on the SD; a drive attached later receives the newest snapshot. As long as no USB/NAS is reachable, the database backup exists on the SD only.
- **Ignore NAS if FTP ok** (Storage → targets) removes the NAS from the required targets while FTP works – a long NAS outage then does not block SD cleanup.

**What to do**

| Target | Check and fix |
|---|---|
| **USB** | Stick/drive attached and powered? Cable? Read the status under **Storage → USB**, correct **UUID** selected (re-pick after swapping the stick), **Mount**. Damaged filesystem? Check on a PC. |
| **NAS** | NAS on and reachable? Server, share, user, password, SMB version correct? Under **Storage → NAS** use **Test**, then **Mount**. |
| **FTP** | Under **Storage → FTP** use **Save & test**: check host, port, user, password, FTPS/TLS and passive mode; on the server check free space and login lockouts. |
| **All** | Check network (chapter 12) and time (chapter 13) – wrong time breaks FTPS certificates and NAS logins. |

**Afterwards**

1. Wait a moment: the upload service works off the backlog by itself. The open-jobs counter under **Status → Storage & queue** must fall.
2. If a drive was **swapped or reformatted**, the Pi re-reads it once automatically (archive catalog). Fill missing older files with **Backup → Sync NAS→USB / USB→NAS**.
3. If **FTP was down for long** and SD retention (`local_days`) has meanwhile expired, the older days are missing online: **Backup → Re-upload** pushes them again from USB/NAS. If the index does not match, use **Rebuild index on disk**.
4. If the SD stays full and recording is stopped (SD guard **stop**): first restore a reachable target so the SD can empty; adjust thresholds only afterwards.
5. Recording gaps from the outage cannot be reconstructed.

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

| Area | Content |
|---|---|
| SD log / export / recent lines | Service logs as before |
| **Logins** | Online player logins (user, IP, browser, OK/fail) – list max. **100**; **Download all** as CSV. Stored in the Pi database and included in DB backups |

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

Locally often `/player/`, publicly the HTTPS base URL from Web player settings.

| Area | Content |
|---|---|
| Timeline / calendar | Heat map, zoom, day restore (if enabled) |
| Live card | Active now, listen, mix, spectrum – chapter 9 |
| Marks / search | Full site only; marks and download per checkboxes; search if transcript index published |
| Embeds | Archive and live iframes without login – domain allow-list chapter 9 |
| Language / theme | As preset in Web player; visitors can switch (cookie consent) |
| Audio analysis | Button on the player or per live channel (meters/scope) |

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
| Relays slightly shifted on waterfall / scratchy AF at channel edge | SDR → **PPM** manually or **Auto PPM** (while a relay is on air); chapter 6 |
| Live is only noise | Squelch checkbox on the live row |
| No MP3s | Storage target on? Relay “Record”? SD guard stop? Live-only mode? |
| 2 m and 70 cm missing one band | Second SDR + assign relays |
| Display stays on | “Auto power-off” checkbox |
| Display dark | Brightness; LED polarity; service |
| After stick change nothing stored | Re-pick USB UUID, mount, sync |
| USB/NAS/FTP unreachable, queue growing | Chapter 14 → “When storage targets are unreachable”; watch the SD guard and free SD space |
| Database “damaged” message / recordings missing in catalog | Chapter 14 → “Restore – how it proceeds” |
| Live card shows "offline" | Chapter 9 → status line; upload service running? HTTPS base URL, PHP and site sync (`live-ingest.php`) present? |
| Live stutters or drops | Raise segment length to 1.5–2 s; lower bitrate; check the Pi's upstream |
| Embed black / no live in iframe | Domain in “Allowed embed domains” with **Live**? HTTPS base URL? Site sync after save? |
| Embed: archive missing, live works (or vice versa) | Check per-domain **Archive player** / **Live** checkboxes |
| Embed asks for password / login | It should not – password is full site only. Check domain allow-list and site sync |
| Download missing in embed | Global download checkbox is not enough: domain **Download** (or “download for all domains”) |
| No Telegram message | Chapter 11 → test message; did you press "Start" in the bot chat? Chat ID correct? |
| Display black, touch does not wake | Restart display service; on hang the watchdog restarts itself (SPI recover) |
| Local audio stutters, network stream OK | Display service / USB sound; after updates check Status → local audio |
| No network after change | 120 s confirm / rollback |
| Transcript shows no jobs / cannot find MP3s | On the Pi: transcript **Remote** and enabled? Relay transcript checkboxes? NAS/USB mounted? SSH from the PC to the Pi working? |

Deeper technical notes: `DOKU.md`. Short install also in `README.md`.

---

## 21. Transcript

**Transcript** is a standalone app for **Windows** and **Linux**. It runs speech recognition of relay recordings on the PC (CPU or GPU) while the Raspberry Pi only manages the queue and storage.

Release packages ship with the [GitHub releases](https://github.com/DK8DE/websdr/releases) next to the Pi update:
`Transcript-…-windows-x64`, `Transcript-…-linux-x64`, `Transcript-cli-…-linux-x64` / `…-arm64` / `…-armv7`.

### Linux CLI (no GUI)

Same config as the GUI: `~/.config/Transcript/transcript_gui.json`. If the config or valid Pi credentials are missing, `run`/`status` tell you to run `setup` first.

**From the repo:**

```bash
pip install -r tools/transcript_gui/requirements-cli.txt
python -m tools.transcript_gui.cli setup   # Textual TUI: Pis, user/password, engine
python -m tools.transcript_gui.cli run     # live log; Ctrl+C = Stop
python -m tools.transcript_gui.cli status
```

| Command | Purpose |
|---|---|
| `setup` | Console setup (Textual TUI): Pis, user/password, engine/model |
| `run` | Process the queue; live log like the GUI; Ctrl+C = Stop |
| `status` | Show open jobs |

**Release packages** (build: `tools/transcript_gui/build_linux_cli.sh`, CI x64 + ARM64 + ARMv7):

| File | Target |
|---|---|
| `Transcript-cli-…-linux-x64.tar.gz` | Intel/AMD PC (`x86_64`) |
| `Transcript-cli-…-linux-arm64.tar.gz` | Pi with **64-bit** OS (`getconf LONG_BIT` = 64) |
| `Transcript-cli-…-linux-armv7.tar.gz` | Pi with **32-bit** / armhf OS – even if `uname -m` is `aarch64` (Raspbian); portable (venv + optional `./build-whisper.sh`) |

Unpack the matching package and run without `sudo`: `./Transcript-cli.sh setup|run|status`. Wrong architecture → the wrapper exits with a hint. Check `getconf LONG_BIT` and `dpkg --print-architecture`, not only `uname -m`.

### Purpose

- Keep Whisper **off** the Pi (CPU/RAM, free ramdisk).
- Under **Services → Transcript**, set execution to **Remote (Transcript)**; relays can still enable transcript.
- New recordings enter the **database queue**; audio still goes to **NAS/USB** and **FTP** (even before a transcript exists).
- **Transcript** claims jobs, transcribes, and writes results back; sidecars and the player index are updated, and missing transcript files are pushed to FTP.

### What the UI provides

| Area | Function |
|---|---|
| **Pi list** | Several Raspberry Pis: name, IP, user, password, enabled/disabled; connection test; one shared engine for all |
| **Engine** | **faster-whisper** (default, GPU/CPU) or **whisper.cpp**; GPU/CPU shown in the engine label |
| **Model** | tiny / base / small |
| **Transcription language** | German or English (Whisper code), global for all Pis |
| **UI language** | System / Deutsch / English – independent of recognition language |
| **Queue** | Open jobs with **Pi** column, relay, day, duration, start; refresh manually or on a timer |
| **Process / Stop** | Jobs one after another; Stop returns the current job to the queue |
| **Auto** | Start automatically when open jobs reach a threshold |
| **Log** | Connection, download and recognition messages |
| **Status line** | Open jobs, reachable Pis, current stem |

### Flow (remote)

1. Recording ends → queue entry (if relay and transcript are on).
2. Pi delivers audio to **NAS/USB** and frees the ramdisk; **FTP** runs in parallel without waiting for the transcript.
3. Transcript polls the queue over SSH, fetches the MP3 over SFTP (preferring durable storage), runs recognition.
4. Result back to the Pi: database, sidecar next to the file, index/caption; sidecar and search DB on FTP are updated.

Local on the Pi (whisper.cpp) remains available – then the Pi computes itself and Transcript is not required.

### Engines and hardware

| Engine | Note |
|---|---|
| faster-whisper | Models download on first use; NVIDIA GPUs are often much faster (CUDA libs depend on package/install) |
| whisper.cpp | CPU alternative; binaries/models can be fetched by the app when needed |

Without a suitable GPU, recognition runs on the CPU (slower, but works).

### Scope

- Transcript does **not** control reception/SDR and does not replace the Pi config UI.
- Batch archive tools that only write to a share without the Pi DB are separate developer utilities; for normal use the GUI with remote mode on the Pi is enough.
