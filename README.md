# DSP408 Console · Python

The Python edition opens the shared DSP console in your standard browser. Python
connects directly to the processor over Ethernet or Linux USB HID and serves
the English and German screens on a private loopback port. The installed wheel
includes the console and works offline. [Electron edition for Windows x64](https://github.com/DoctorRemoteControl/dsp408-console-electron)

## Optional chat and MCP

Open **Assistant** on the connected console, enter your OpenAI API key, and select **Start chat**. Ask about the device or review a proposed crossover change before applying it. To share the console with an external MCP client or use a key saved on the companion computer, open **Assistant settings → External MCP connection**. [Companion and MCP setup](https://github.com/DoctorRemoteControl/dsp408-console-ui/blob/main/docs/assistant.md)

## Start on Linux

Use Python 3.11 or later and a modern browser. Clone the repository or use
**Code → Download ZIP** and run
from the extracted source directory. [GitHub source](https://github.com/DoctorRemoteControl/dsp408-console-tkinter)

```sh
git clone https://github.com/DoctorRemoteControl/dsp408-console-tkinter.git
cd dsp408-console-tkinter
python3 -m dsp408_controller
```

You can also install the project into a virtual environment. On Debian or
Ubuntu, install `python3-venv` if needed.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/dsp408-controller
```

The launcher prints the local URL. Open it manually if the browser does not
appear. Tabs at that URL share the open DSP connections and the selected
device. **Disconnect** releases the selected device. Closing the final tab
releases every connection after a three-second reload grace period.
**Quit application** also stops the local service.

## Connect to a DSP

- **LAN**. Enter the DSP's IP address and select **Connect**. The default
  TCP port is `9761`.
- **USB**. Plug in the DSP, choose **USB**, select **Refresh**, then select
  the device and **Connect**. Linux requires read and write access to the
  matching `/dev/hidrawN` node so the app can send requests and receive
  replies. A local administrator can grant temporary access. Replace
  `/dev/hidrawN` with the exact device node shown in the selector, then
  refresh the list.

  ```sh
  sudo setfacl -m "u:$(id -un):rw" /dev/hidrawN
  ```

Use one active controller session per DSP. You can connect multiple DSPs in
the same console, monitor their meters together and select the device whose
settings you want to edit. An optional device name distinguishes DSPs in the
console and lets you open independent simulators for the same firmware.

For a 4x4 Mini or Mini Pro V010, connect in **USB** mode on Linux. The meter
view shows four inputs and four outputs. Open **Device settings → Mini
settings** for reports, **Presets** for the preset directory and
**Channel settings → Channel links** for link groups. To try preset recall and store
offline, disconnect and select **Simulator** under **Device connection**.
[Mini USB settings](#mini-and-mini-pro-over-usb) · [Mini preset simulation](#mini-preset-simulation)

## Firmware support

| Firmware | LAN | Linux USB HID |
| --- | --- | --- |
| DSP408 V0104 | Live meters, settings and preset reads, supported settings edits, channel link edits and preset recall/store | Live meters, settings reads and preset recall/store. Edit PEQ, input gates, output compressors and output limiters on independent channels |
| FIR408 V0113P | Live meters, read-only channel links, supported settings edits and preset recall/store | Live meters, settings reads and preset recall/store. Edit gain, mute, polarity, delay, output crossovers and FIR/IIR mode, PEQ, input gates, input compressors and output limiters on independent channels |
| FIR408 V0115P | Live meters and channel link edits | Live meters, read-only channel links and preset recall/store |
| DSP204 and DSP206 V0104 / V0104P | Live meters and channel link, gain, mute, delay, crossover, PEQ, routing, dynamics and test tone edits | Live meters, read-only crossovers and channel links, and preset recall/store |
| DSP408 V0104P | Live meters, channel link edits and read-only crossovers, dynamics and test tone | Live meters, read-only crossovers, channel links, dynamics and test tone, and preset recall/store |
| `4x4MINI V010` and `4x4MINIPRO V010` | USB HID connection required | Live meters, read-only settings, preset recall/store and checked channel link edits |

### DSP408 V0104P

**Crossovers** shows the stored high-pass and low-pass filters for InA–InD
and Out1–Out8. **Channel settings → Channel links** shows their link groups. On the selected channel, choose **Gate** for an input or **Compressor** or **Limiter**
for an output to read its settings. The
compressor shows threshold, ratio, attack, release and knee. The limiter
shows threshold, attack, release and knee with a fixed ratio. The app reads
the ratio and threshold words used for the panel LIMIT indicator at
connection and refreshes them when it reads output dynamics.

### DSP204 and DSP206

DSP204 displays InA, InB and Out1–4. DSP206 displays InA, InB and Out1–6.
Connecting and reading or editing the output dynamics records refreshes
the ratio and threshold words used for LIMIT.
If the packed meter value straddles the native CLIP threshold, the channel
shows `CLIP?`. **Crossovers** shows the
stored high-pass and low-pass filters over LAN and USB. Over LAN you can
edit either pass on an unlinked channel. Each edit checks the stored
pair and the link settings before the write and verifies them after the
DSP acknowledges it. Over LAN, the channel table provides gain and mute,
and **Channel settings** provides delay. These edits require an unlinked
channel and verify the stored fields after the DSP acknowledgment.
Over LAN, **PEQ** shows eight bands for each input and nine for
each output. Edit individual bands on unlinked channels. The editor
shows the channel-wide bypass state alongside individual band bypass.
PEQ gain is truncated toward zero in 0.1 dB steps.
The LAN routing matrix shows InA and InB and the detected model's physical
outputs. Route and crosspoint gain changes affect the selected output,
including when that output is linked.
Over LAN, the selected channel offers **Gate** for InA and InB and
**Compressor** and **Limiter** for each physical output. Threshold
uses 0.5 dB steps. Each edit requires an unlinked target and checks the full
gate record or both output dynamics records and their bank's link words
before and after the write. The compact limiter has a fixed ratio.

### Test tone

Open **Device settings → Test tone** to read the global source and stored sine frequency or
refresh both values. DSP408 V0104 and V0104P support reads over LAN and USB.
LAN editing is available for DSP408 V0104 and for DSP204 and DSP206 with
either V0104 or V0104P.
Choose **Analog input** to turn off the generator, or select pink noise,
white noise or sine. The sine menu has 31 frequencies from 20 Hz to 20 kHz.
A source-only change preserves the frequency read immediately before the
write. If the stored frequency is unknown, choose analog to reset it to 20 Hz
or choose sine and select a frequency. The app checks both stored values
after the DSP acknowledges the change. Reconnect if confirmation fails.

## Mini and Mini Pro over USB

The Mini and Mini Pro firmware IDs `4x4MINI V010` and `4x4MINIPRO V010`
open the meter view over USB. The view displays four inputs and
four outputs, a shared input signal and CLIP status, and the editor's
compressor/limiter indicator for each output. The two shared input statuses
are read independently. The output indicators use the ratio bytes captured
at connection time. Reconnecting or reading **Mini settings** refreshes
the stored ratios.

In **Device settings → Mini settings**, select a topic and choose **Read settings**.
Python reads the ten configuration blocks for channel names, gains, mute and
polarity, output delays, channel groups, the four-by-four routing matrix,
both output crossovers, seven PEQ bands per output with band and global
bypass, input gates and output compressors. **Test tone** reads the source
and stored sine frequency. Opening **Presets** reads the active slot, live name
and all 30 user slots with their reported names and occupancy. The same view
loads factory or occupied user presets and saves the current settings to a user slot.

## Mini preset simulation

To try Mini preset recall and store offline, choose **Simulator** under **Device connection**, select a firmware
identity and connect, then open **Presets**.
The active slot and live name appear above the directory. F00
recalls factory settings. U01 and U30 start with distinct stored settings.
Select an occupied slot to load it, or select any user slot to save. For an occupied destination,
confirm the displayed slot and previous name. The original editors use the Windows
ANSI code page. The simulation uses Windows-1252 and accepts 0–14 printable
bytes, including accented letters and the euro sign. Short names are padded with spaces.
Toggle **Mute Out1**, save to U02, load F00, then load U02 to compare the
readback. Each named simulation keeps its own presets until the app closes.

The embedded working image and three preset images come from offline runs of
the original Mini V010 build `20230511A` and Mini Pro V010 build `20230106A`.
Both produced the same bytes for these fixtures. Recall restores the first 420
bytes and resets the test source, sine selector and output EQ bypass.
[Preset images](dsp408_controller/mini-preset-images.json) · [Installed console browser test](tests/browser_smoke.cjs)

## Device controls

**Overview** shows Gain and the dynamics, delay, matrix or GEQ pages available for the connection. Gain shows levels, gain and mute.
Choose a channel under **Inputs** or **Outputs** for its basic settings, links, PEQ, crossovers
and available dynamics processors. Each bank remembers its last channel and editor.
The preset button in the header opens the preset directory.
The **Device settings** gear opens reports, test tone and exports. Available
controls depend on the firmware and transport.


### DSP408 V0104 and FIR408 V0113P settings

For DSP408 V0104 and FIR408 V0113P, a complete LAN startup displays the stored
channel names beside the four input and eight output IDs. It also shows the
live configuration name and active preset slot when the DSP reports them.
The app retries unanswered startup reads once on the same LAN connection.
After three consecutive missing metadata replies, it proceeds to the configuration.
An incomplete configuration pass restarts at block zero, with up to three
passes. Three consecutive missing blocks end the attempt. Configuration is
displayed after a complete pass. A damaged frame or invalid block reply
ends the attempt and reports the cause.

On DSP408 V0104 or FIR408 V0113P, move the gain slider under **Overview → Gain** or in the selected channel’s **Channel settings**. Releasing it applies the value. The slider displays all 401 device gain
positions in dB, moving in 0.5 dB steps from −60 to −20 dB and in 0.1 dB
steps up to +12 dB. With the slider focused, the arrow keys move one
position at a time, for example from −20.5 to −20.0 to −19.9 dB.
The mute button shows the channel's current state and toggles it. The app
waits for the DSP acknowledgment and reads the configuration block before
updating the confirmed value. If the readback differs, it displays the actual
value. An unanswered change or failed readback ends the session, so reconnect
to check the stored values.

Over LAN, open **Channel settings** to rename any input or output on both
models. Names accept up to eight printable ASCII characters. Clear the
field and apply to remove a name. The app compares the stored name before
writing, then reads all eight bytes back after the DSP acknowledgment.

### Crossovers and link status

Over LAN, open **Channel settings** to edit delay (0 to 680 ms) and
polarity. Delay input is truncated to the device's 1/96 ms step as in the
manufacturer's editor. High-pass and low-pass filters can be edited
independently on DSP408 V0104 inputs and outputs and FIR408 V0113P outputs.
Filter frequency is quantized to the device's steps.
When saving a filter, the app first reads both filters and checks that
they match the editor's starting values. If the DSP has changed, the
editor displays the current values for review. Each crossover write
verifies both filters from the DSP. DSP408 V0104 and FIR408 V0113P crossover
edits require an unlinked target and verify that every link setting in its
bank is identical after the write. **Channel settings → Channel links** shows link groups for DSP204,
DSP206, DSP408 V0104/V0104P and FIR408 V0113P/V0115P over LAN or USB. Over LAN, DSP408 V0104, DSP204 and DSP206 channels and
FIR408 V0113P outputs show why crossover editing is locked when links are
present or unconfirmed. **Read channel links** refreshes both banks. If
another controller links the channel after opening, the pre-write check
prevents the change and refreshes the displayed group.

The **Output crossovers** table shows both confirmed filter modes and cutoffs
for every physical output. Select a row to open that channel. Switching
channels keeps drafts whose confirmed starting values still match. FIR408
V0113P writes preserve the selected filter's hidden Q index and verify both
indices.

### Channel link edits

Open **Channel settings → Channel links** to edit both banks on DSP204, DSP206 and DSP408
V0104/V0104P or FIR408 V0115P over LAN, and on 4x4 Mini and Mini Pro V010
over USB. Select two or more independent channels in one bank and choose
**Review link edit**. The lowest physical channel leads the group. The DSP
copies its processing settings to the other members, including stored FIR
coefficients on FIR408. To dissolve a group, select **Dissolve link group**, select its leader
and choose **Review link edit**. All members become independent and retain their
current processing settings. FIR408 previews show the projected active tap
count across both banks and enforce the 4096-tap limit.

Choose **Apply or resume saved link edit** after reviewing the preview. If the connection
is lost, reconnect to the same LAN endpoint or Mini USB port and choose
**Apply or resume saved link edit**. The plan persists across application restarts.
The app checks the preset slot, both banks and the configuration before
applying or resuming. In an interrupted bank the groups may read **Unknown**
until verification completes. **Discard saved link plan** clears the local plan.
Any rows already written remain on the DSP.

### Equalizer, routing and dynamics

Open **PEQ** to load the selected channel's eight input or nine
output bands. On DSP408 V0104 and FIR408 V0113P, select an independent
channel to edit frequency, Q, gain, filter type and bypass over Ethernet or USB.
Before writing, the app rereads the band and checks its channel link group.
After the DSP acknowledges the change, it checks the stored band, neighboring
settings in the affected blocks, bypass bits and the channel link bank.
PEQ gain is stored in tenths of a dB. The editor truncates the signed input toward zero,
so −3.19 dB writes −3.1 dB. The console shows the original editor's 101 Q labels.
For example, selector 38 displays as 3.6. Entering that value on another band
selects the same position.

Open **Overview → Matrix** to see the physical inputs feeding each output and
their crosspoint gains. On a writable LAN connection, click **On** or **Off**
to toggle that input for that output. The other input assignments keep their
current state. Edit the gain in the same cell (−60 to 0 dB), including when
the route is off. Crosspoint
gains use the editor’s 0.5 dB steps below −20 dB and 0.1 dB steps above it,
truncated toward zero. For example, entering −20.9 dB stores −20.5 dB.
USB displays the matrix in read-only mode on DSP408 V0104 and FIR408 V0113P.
The matrix shows each known gain even if the route mask or another gain is unknown.
Editing requires a complete row. The app compares the row before writing and
checks it again after the ACK.

Open **Dynamics → Gate** to view threshold, attack, release and hold for
InA through InD on DSP408 V0104 and FIR408 V0113P. The app reads the
records on demand. Over LAN and direct USB, it checks the complete record before
writing and verifies it after the ACK. Gate, compressor and limiter thresholds
use 0.5 dB steps toward zero. For example, a −6.26 dB threshold reads back as −6.0 dB.
Stored release and hold times below 10 ms are displayed as reported.
Set both times to at least 10 ms to apply an edit.

Open **Dynamics → Compressor** and select Out1 through Out8 on DSP408
V0104 or InA through InD on FIR408 V0113P. Both support
threshold, ratio, attack, release and knee. FIR408 adds frequency and
type. The app preserves the device's internal FIR context and compares the
full record before writing and after the ACK on LAN and direct USB.

Open **Dynamics → Limiter** to view threshold, attack, release and knee for all
outputs. FIR408 V0113P also reports a ratio selector. LAN and direct USB edits are
applied one output at a time. The app compares the complete record
before writing and verifies it again after the ACK. Records with unsupported
stored ratio or knee values are read-only.

### Device presets

Open **Presets** for the active preset, factory preset F00 and the user slots.
The DSP204, DSP206 and DSP408 have 20 user slots. The FIR408 has 19, and the
Mini and Mini Pro have 30. Presets are available over USB for every firmware in the
support table. DSP408 V0104 and FIR408 V0113P also support presets over LAN.
Choose a populated slot and select **Load preset** to replace the active
configuration. Before recall, the app rechecks the chosen slot and the active
slot and name shown at confirmation. It then waits for the DSP acknowledgment,
verifies the active slot and name, and
reloads all configuration blocks before displaying the new settings.
It checks the active slot and name again after the full read.
An unconfirmed recall ends the session. Reconnect to verify the active state.

To save the active settings, select a user slot and enter a name of 1 to
14 printable ASCII characters. Confirm overwriting when the slot is
occupied. The app checks the destination and the active preset before naming
and again before writing to flash. It then verifies slot occupancy and the saved name.
Over USB, it also reads the full working configuration and confirms the active slot
and name. Verifying every stored parameter requires loading the preset and reading
its configuration. The USB sequences for Mini, Mini Pro, DSP204, DSP206, DSP408
and FIR408 V0115P were tested against their original firmware with simulated
storage. FIR408 V0113P USB directory reads were checked on hardware. Its writes
were exercised with emulated HID reports.

### Meter behavior

DSP408 V0104 meters use the firmware's CLIP thresholds. A sample at the shared
boundary displays `CLIP?`. `LIM` follows the panel indicator using the
compressor and limiter activity and the stored ratio and threshold. `LIM?`
marks an unavailable setting needed to interpret an active event.

FIR408 V0113P reports CLIP for all twelve channels using the last sample
observed with the front-panel LED off and the first observed with it on.
Samples between those bounds have an unknown CLIP state. FIR408 V0115P
uses its own firmware thresholds. Its three-byte meter samples omit the
lowest byte and leave one ambiguous value at each transition.
The browser meter uses the editor's amplitude scale. The V0113P API also
retains its calibrated relative level in `level_db`. When synchronized
limiter settings are available, the V0113P panel indicator stays off with
ratio zero or the +20 dB bypass threshold, even if the raw activity bit is set.

During live LAN metering, a delayed reply temporarily clears the live values.
The app waits briefly for the outstanding reply, retires it, and requests
a fresh sample before displaying levels again. If either reply is missing
for too long, reconnect. Verified settings and edits in progress stay visible
while the app waits.

### FIR408 V0113P signal path and coefficients

On FIR408 V0113P, select **Out1** through **Out8** under **Outputs**, then open **Crossovers**.
Choose **IIR** or **FIR** in **FIR/IIR mode** and select **Apply**.
In IIR mode you can set the cutoff and slope for the high-pass and
low-pass filters separately. Select **FIR generator** to inspect its stored
settings while IIR stays active. In FIR mode the generator is already visible.
Each change takes effect after the DSP confirms the write and the app verifies
the settings by reading them back.

Direct USB mode changes require an independent output. The app checks the
previous mode and verifies both link banks after the write. Before enabling
FIR, it reads the configuration and checks the 4096-tap total across all
inputs and outputs. Each linked channel uses its group leader's tap count.

On FIR408 V0113P, **FIR generator** shows filter type, window, high-pass
and low-pass frequencies, and tap count for all eight outputs. LAN
editing is available on Out1, Out2 and Out8 for built-in filters. The app
checks the stored record before writing and verifies all eight bytes
after the DSP acknowledgment. The generator and the FIR/IIR selector are
independent. USB and external filters are read-only.

**Device settings → FIR coefficients** reads the first 512 reported values for
InA, InB or Out8 on FIR408 V0113P over LAN. After all 40 replies pass
validation, choose **Download FIR file** or **Download JSON**. The UTF-8 file contains one decimal per line,
with enough precision to recover each original Float32 value. Longer
filters are represented by their first 512 coefficients.

## Linux USB settings

Delay and polarity appear in the channel table on DSP408 V0104 and FIR408
V0113P. Over USB, **Crossovers** shows filters on every physical
channel on DSP204, DSP206 and DSP408 V0104/V0104P, and on FIR408 V0113P
outputs. USB reads the configuration blocks needed for the displayed
settings and uses the device's physical channel IDs.

For DSP408 V0104 and FIR408 V0113P, choose the physical channel and open **PEQ**
to edit its bands. For dynamics, select **Gate**,
**Compressor** or **Limiter**. Gates apply to inputs and limiters to outputs.
Choose an input for the FIR408 compressor and an output for the DSP408
compressor. Change the values and select **Apply**. The host checks the
displayed record and channel links, sends the write, waits for the DSP
acknowledgement and reads back the complete record and link bank.

FIR408 V0113P also supports gain, mute, polarity and delay over USB.
Each edit requires valid input and output link banks and an independent channel.
The host rereads the displayed value before sending and checks all bytes in
the addressed block and link blocks after the acknowledgement.
Use **Crossovers** to switch an independent output between FIR and IIR
or edit its IIR filters. Use LAN for routing and hardware preset edits.

## Updating the shared screens

The wheel bundles a pinned copy of the shared screens in `dsp408_controller/web`.
Edit screens, messages, styles and icons in the shared UI repository. The
Python-specific bridge lives in `dsp408_controller/web/console-adapter.js`.
[Shared UI source](https://github.com/DoctorRemoteControl/dsp408-console-ui)

With the two checkouts side by side, run the exporter from the Python checkout
and replace `COMMIT` with the shared UI revision.

```sh
python3 ../dsp408-console-ui/tools/export_console.py dsp408_controller/web --ref COMMIT
python3 ../dsp408-console-ui/tools/export_console.py dsp408_controller/web --ref COMMIT --check
```

## Verify

Run the unit tests from the project directory. They verify the SHA-256 of every
bundled shared file and exercise the Python host, device sessions, settings
edits, late meter recovery and USB reports with simulated devices.

```sh
python3 -m unittest discover -v
```

The browser smoke test launches the installed console from outside the checkout.
It verifies gain, compressor, limiter, high-pass, low-pass and FIR/IIR mode edits against an emulated FIR408 USB target,
a FIR408 LAN loopback, link edits on a DSP204, Mini preset recall and store,
independent same-firmware simulations, and the connection lifecycle across
browser tabs. With the virtual environment from the Linux setup above, Node.js
and Chromium installed, run the following commands. Set `CHROMIUM_PATH` to
your Chromium executable.

```sh
npm install --prefix .venv --ignore-scripts --no-save playwright-core@1.64.1
NODE_PATH="$PWD/.venv/node_modules" DSP_LAUNCHER="$PWD/.venv/bin/dsp408-controller" CHROMIUM_PATH=/usr/bin/chromium node --test tests/browser_smoke.cjs
```

GitHub Actions runs the unit suite and the installed console browser test on Ubuntu.
[Verification workflow](.github/workflows/verify.yml)

Channel link edits passed offline replays of the original firmware commands
for both banks on every profile listed above that supports edits.
DSP408 V0104P settings reads also passed offline replay of replies
generated by the original ARM firmware. DSP408 V0104 LAN test tone edits and
USB test tone reads passed offline checks with original ARM firmware replies.
DSP204 and DSP206 LAN crossover, dynamics and test tone edits passed
loopbacks against the original V0104 and V0104P ARM firmware.
Mini and Mini Pro settings were compared with 32 archived configuration dumps
from the emulated original firmware. Directory and live names were checked
against four preset fixtures covering all 31 active slot numbers on both models.
The DSP408 V0104 PEQ, gate, compressor and limiter commands were checked
offline against the original ARM firmware, including all 29 configuration
blocks after each edit. Physical LAN reads were tested on a DSP408 V0104.
On FIR408 V0113P, a reversible Linux USB bench test on Out8 verified gain,
mute, polarity, delay, both crossover modes and a PEQ filter type change.
All 32 configuration blocks matched the starting snapshot after restoration.

The firmware layouts, meter calculations and Linux USB checks follow the
OpenWrt controller. [DSP408 on OpenWrt](https://github.com/DoctorRemoteControl/DSP408-on-OpenWrt)

The direct LAN startup follows the DSP408 Desktop controller and its
Java/OSGi protocol references. The Python app runs independently of those
projects.

## License

DSP408 Console is available under the MIT License. [License text](LICENSE)
