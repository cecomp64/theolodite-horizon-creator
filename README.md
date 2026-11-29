# theodolite2hrz

Converts CSV exports from the Theodolite app into a horizon file (`.ghrz` / `.hrz`)
for N.I.N.A., Stellarium (polygonal landscape) and other tools that read
`azimuth altitude` pairs.

Python 3.10+ and the standard library only. Nothing to install.

## Quick start

```sh
# One sweep, with a chart to check the result
python3 theodolite2hrz.py "outdoor.csv" -o outdoor.ghrz --plot outdoor.html

# Several sweeps merged into one horizon (keeps the highest reading at each azimuth)
python3 theodolite2hrz.py sweep1.csv sweep2.csv -o horizon.ghrz

# Telescope inside an observatory: interior obstructions plus the outdoor horizon
python3 theodolite2hrz.py "CDK14 Interior Obstructions.csv" "outdoor.csv" \
    -o CDK14-effective.ghrz --plot CDK14-effective.html
```

Always pass `--plot` the first time you convert a recording. Most problems
described below are obvious in the chart and hard to see in the numbers.

## Options

| Option | Default | Meaning |
|---|---|---|
| `-o, --output FILE` | `horizon.ghrz` | Output file; `-` writes to stdout |
| `-p, --plot FILE.html` | off | Also write an interactive chart: samples, horizon, rejected samples and gaps, plus a polar sky view. Hover to read values; point at a sample to see its time and file. Legend checkboxes show or hide the sample and rejected points |
| `--hide-samples` | | Open the `--plot` chart with the sample points hidden |
| `-m, --merge {max,min}` | `max` | Which altitude to keep when several readings fall in the same azimuth bin |
| `-r, --resolution DEG` | `1.0` | Azimuth bin width |
| `-b, --bridge DEG` | `15` | Interpolate along each sweep between consecutive samples up to DEG apart; `0` disables |
| `--fill-gaps DEG` | `10` | Within each file, interpolate across gaps up to DEG wide before merging. Wider gaps are left for other files to fill; `0` disables |
| `--max-heading-step DEG` | off | Drop samples whose heading jumps more than DEG from the previous sample |
| `-x, --exclude [FILE@]START-END` | | Drop samples recorded between two times of day, e.g. `10:24:46-10:24:49`. Prefix `FILE@` to apply it to one input only. Repeatable |
| `-s, --smooth DEG` | off | Moving-window width for removing hand-held jitter |
| `--smooth-method {median,mean}` | `median` | Median keeps edges sharper; mean is softer |
| `--no-close` | | Don't add wrap-around points at 0° and 360° |
| `--decimals N` | `2` | Output precision |
| `-q, --quiet` | | Hide the summary on stderr (warnings are still shown) |

## Recommended workflow

1. **Record outdoors first,** standing at or near the observatory, away from metal.
   Sweep slowly along the skyline in a full circle. This gives you the distant
   horizon (trees, hills, buildings).
2. **Record the interior from each telescope,** with the phone at roughly the height
   of the telescope's optics. Sweep only the obstructions above the outdoor
   horizon (walls, roof, the other telescope). You don't need a full circle.
3. **Convert each file on its own with `--plot`** and check the chart against what
   you can see. Fix anything odd using the [gotchas](#gotchas-and-corner-cases) below.
4. **Merge each interior file with the outdoor file.** Load the merged file into
   N.I.N.A. or Stellarium.

## How it works

1. **Read.** The azimuth comes from `HDG_MILS`, or `HDG_DEG` if that is missing.
   Current exports compute mils from whole degrees, so both give 1° steps. The
   altitude is `VERT`. The roll column (`HORIZ`) is not used.
2. **Filter (optional).** Samples inside `--exclude` windows are dropped, then
   compass spikes if `--max-heading-step` is set.
3. **Bin each file.** Samples are grouped into azimuth bins, and each bin keeps
   the max (or min). This removes the identical rows Theodolite writes while the
   phone is still. Each recording is treated as a continuous path, so bins skipped
   during a fast pan get interpolated values (`--bridge`).
4. **Fill short gaps per file.** Gaps up to `--fill-gaps` degrees inside one file
   (for example where you paused) are joined with a straight line.
5. **Merge files.** The per-file bins are combined, keeping the max (or min).
6. **Smooth (optional).** A circular moving median or mean runs over the bins
   that have data. It wraps around north and does not invent values for gaps.
7. **Write.** Points are sorted by azimuth. Points at 0° and 360° are added,
   interpolated across north, so the horizon closes. N.I.N.A. and Stellarium
   draw straight lines between points, so any gap left in the file is
   effectively joined by a straight line.

The tool prints warnings for:
- azimuth gaps wider than 10°;
- GPS fixes spread more than 25 m from their average;
- headings that are not `TRUE`.

## Gotchas and corner cases

### 1. The phone's compass is unreliable indoors

Steel piers, mounts, rebar and motors bend the magnetic field near a telescope.
The phone's heading can be off by tens of degrees, and the error usually depends
on which way you face. A single offset can't correct that.

**Symptoms**
- Two recordings from the same room disagree about where things are.
- A wall you know is low shows up high, or the reverse.
- The heading jumps while the elevation barely changes.

**What to do**
- Re-calibrate the compass (wave the phone in a figure-8) and stand as far from
  the pier and mount as you can.
- Before sweeping, aim at a landmark whose true bearing you know, and compare it
  with the heading Theodolite shows.
- If the recording can't be trusted, re-record it. No option can repair headings
  that are wrong throughout.

### 2. Compass glitches when the phone points steeply up

Above roughly 40° elevation, the heading can swing wildly for a second or two and
then slowly settle back. In the chart this shows as a flat plateau of orange or
grey dots far from the rest. With `--merge max`, that plateau becomes a false wall.

A real example: the heading goes 47° → 10° → 347° → 303° → 281° in 1.5 seconds,
then 281° → 304° → 353° → 29° → 59° → 88°. Meanwhile the elevation moves smoothly
from 46° to 48° to 33°. A hand can't turn the phone 125° and back that fast
without the elevation wobbling.

**What to do**
- `--max-heading-step 8` drops the big jumps. It keeps the samples where the
  compass is still settling, because those steps are small. This alone often
  isn't enough.
- `--exclude` removes the whole glitch by time. To find the times, list the
  heading jumps in the CSV:

  ```sh
  python3 - "CDK14 Interior.csv" <<'EOF'
  import csv, sys
  prev = None
  for r in csv.DictReader(open(sys.argv[1])):
      h = int(r["HDG_DEG"])
      if prev is not None and abs((h - prev + 180) % 360 - 180) >= 8:
          print(r["DATE_TIME"], prev, "->", h, "vert", r["VERT"])
      prev = h
  EOF
  ```

  Then exclude a window that covers the burst and its settling:

  ```sh
  python3 theodolite2hrz.py "CDK14 Interior.csv" --exclude 10:24:46-10:24:49 --plot check.html
  ```

- Hover over a dot in either chart to see when it was recorded and from which
  file. That's often quicker than searching the CSV.
- Excluded samples appear as orange dots in the chart, so you can check you
  removed the right ones.
- **Exclusion details:**
  - Times are the times of day in the CSV's `DATE_TIME` column, to the second.
    Both ends are inclusive.
  - A window that crosses midnight matches nothing. Split it into two windows.
  - When merging files, limit a window to one file with `FILE@`, using the file
    name with or without `.csv`: `--exclude "CDK14 Interior@10:24:46-10:24:49"`.
    Without the prefix, the window applies to every input.

### 3. Max-merge keeps the top of every sweep

With `--merge max`, the horizon at each azimuth is the highest point you aimed at.
So if you swing above the skyline into open sky, or zig-zag up and down, the tops
of the swings become the horizon.

**Symptoms**
- Narrow spikes where you tilted the phone up.
- A jagged horizon with grey sample dots well below the line.

**What to do**
- Sweep along the skyline rather than across it.
- `--smooth 5` takes a median over a 5° window. It removes isolated spikes and
  keeps genuine wide obstructions. Use `--smooth-method mean` for a softer result.
  Both lower real narrow features too, such as a pole or a lone tree.
- `--merge min` keeps the lowest reading per bin. This suits several passes of the
  same skyline where some overshot it. Don't use it if any pass dipped below the
  skyline (for example to the foot of a wall), or across indoor and outdoor files:
  it would keep the lower of the two and claim you can see through the obstruction.
- If two separate sweeps show the same peak, it's probably real.

### 4. Indoor horizons on their own are misleading

From a telescope on a pier, the tops of low walls are below eye level, so they
read as negative altitudes, often −5° to −30°. An interior-only horizon therefore
claims the telescope can see down to −20° when trees outside block everything
below 10° or 20°.

**What to do:** always merge interior files with an outdoor recording using
`--merge max` (the default). The result is whichever is higher at each azimuth.

### 5. Obstructions-only files have deliberate gaps

If you only swept the obstructions, the file covers part of the circle. On its
own, the gaps are drawn as straight lines, usually at a meaningless negative
altitude.

**What to do:** merge it with a full-circle outdoor file. Gaps wider than
`--fill-gaps` (10° by default) are filled by the outdoor file.

### 6. Pausing in the middle of an obstruction

If you stop recording partway along a wall and resume a few degrees later, the
bins in between have no readings. Before `--fill-gaps` existed, merging let the
outdoor file fill those bins and cut a false notch into the wall.

**What to do**
- By default, each file's own gaps up to 10° are joined before merging, so this
  is handled.
- If you paused across a wider stretch of a continuous obstruction, raise the
  limit, for example `--fill-gaps 20`.
- If a real opening in the wall is narrower than the limit (a doorway, a gap
  between roof panels), lower it so the opening isn't bridged:
  `--fill-gaps 3`, or `--fill-gaps 0` to disable.

### 7. Fast pans skip bins

Theodolite reports whole-degree headings and logs a few samples per second. A
quick pan can step 2°–10° between samples. Each recording is treated as a
continuous path and interpolated across steps up to `--bridge` degrees (15° by
default).

**What to do**
- If you panned very fast and the chart shows comb-like notches, raise it:
  `--bridge 25`.
- If the bridge joins up a compass glitch, lower it (`--bridge 5`) or exclude
  the glitch.
- `--bridge 0` shows the raw readings only, which helps when diagnosing.
- `--resolution` below 1° adds no detail, because headings are whole degrees.

### 8. Recording position and parallax

Nearby obstructions shift a lot with small changes in where you stand. A wall
2 m away changes by several degrees if you move half a metre or change height.
Distant trees and hills don't change noticeably.

**What to do**
- Record interior obstructions from each telescope's position, at the height of
  its optics.
- One outdoor recording can serve several telescopes at the same site.
- The GPS-spread warning (over 25 m) flags recordings that seem to come from
  different places. Indoors, GPS can drift 100 m or more while you stand still,
  so check the chart before trusting the warning in either direction.

### 9. Heading reference

The output assumes azimuth from true north, clockwise through east. That's what
N.I.N.A. and Stellarium expect. The tool warns if `HDG_TYPE` is anything other
than `TRUE`. In that case, set Theodolite to true north and re-record. There is
no option to apply a declination correction.

### 10. Large gaps are filled with straight lines

The final file is a closed polygon. Any gap wider than `--fill-gaps`, if no other
file covers it, is drawn as a straight line between its two ends. The tool warns
about gaps wider than 10°, and the chart shades them grey. A straight line across
a 75° gap is a guess: re-sweep that direction if it matters.

### 11. How the sky view is drawn

- **Orientation:** north is at the top and east on the right, as if looking down
  at a map. Star charts drawn as if looking up put east on the left.
- **Rim:** the outer ring is 0°. Negative altitudes, such as wall tops below a
  telescope, are drawn on the rim. Hover to see the real value.
- **File unaffected:** this only changes the chart. The `.ghrz` file keeps the
  negative values.

## Troubleshooting

| Symptom in the chart | Likely cause | Try |
|---|---|---|
| Flat plateau of points high up, far from the rest | Compass glitch while pointing steeply up | `--exclude HH:MM:SS-HH:MM:SS`, `--max-heading-step 8` |
| Recordings from the same room disagree | Magnetic interference indoors | Re-calibrate and re-record away from metal |
| Narrow spikes from tilting the phone up | Max-merge keeps sweep tops | `--smooth 5`, or re-sweep along the skyline |
| Jagged horizon, grey dots well below the line | Zig-zag sweeping | `--smooth 5 --smooth-method mean` |
| Comb-like notches along a sweep | Fast pan skipped bins | `--bridge 25` |
| False notch inside a wall in the merged file | Paused wider than `--fill-gaps` | `--fill-gaps 20` |
| A real narrow opening is bridged over | `--fill-gaps` is wider than the opening | `--fill-gaps 3` |
| Horizon below 0° in a direction blocked by trees | Interior file used on its own | Merge with the outdoor recording |
| Long straight line across a grey band | Direction never measured | Re-sweep that direction |
| GPS warning | Recordings from different spots, or GPS drift indoors | Check where each was recorded |

## Using the output

- **N.I.N.A.:** Options → General → Astrometry → Horizon, then select the file.
- **Stellarium:** in the landscape's `landscape.ini`, set `type = polygonal` and
  `polygonal_horizon_list = horizon.ghrz`. Also set
  `polygonal_horizon_list_mode = azDeg_altDeg`.
