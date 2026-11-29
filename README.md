# theodolite2hrz

Converts CSV exports from the Theodolite app into a horizon file (`.ghrz` / `.hrz`)
for N.I.N.A., Stellarium (polygonal landscape) and other tools that read
`azimuth altitude` pairs.

Python 3.10+ and the standard library only. Nothing to install.

## Usage

```sh
# One sweep
python3 theodolite2hrz.py "SV130 Interior.csv" -o sv130.ghrz

# Merge several sweeps into one horizon (keeps the highest reading per bin)
python3 theodolite2hrz.py "SV130 Interior.csv" "CDK14 Interior.csv" -o horizon.ghrz

# Keep the lowest reading per bin, drop compass glitches, smooth out jitter
python3 theodolite2hrz.py *.csv --merge min --max-heading-step 10 --smooth 5

# Also write an HTML visualization (open it in any browser)
python3 theodolite2hrz.py "CDK14 Interior.csv" -o cdk14.ghrz --plot cdk14.html
```

| Option | Default | Meaning |
|---|---|---|
| `-o, --output` | `horizon.ghrz` | Output file; `-` writes to stdout |
| `-m, --merge {max,min}` | `max` | Which altitude to keep when several readings fall in the same azimuth bin |
| `-r, --resolution DEG` | `1.0` | Azimuth bin width |
| `-b, --bridge DEG` | `15` | Interpolate along each sweep between consecutive samples up to DEG apart; `0` disables |
| `-s, --smooth DEG` | off | Moving-window width for removing hand-held jitter |
| `--smooth-method {median,mean}` | `median` | Median keeps edges sharper; mean is softer |
| `--max-heading-step DEG` | off | Drop samples whose heading jumps more than DEG from the previous sample |
| `-p, --plot FILE.html` | off | Also write a visualization: altitude-by-azimuth chart (samples, horizon, rejected spikes, gaps) and a polar sky view |
| `--no-close` | | Don't add wrap-around points at 0° and 360° |
| `--decimals N` | `2` | Output precision |

## How it works

1. **Read.** The azimuth comes from `HDG_MILS`, or `HDG_DEG` if that is missing.
   Current exports compute mils from whole degrees, so both give 1° steps. The
   altitude is `VERT`. The tool warns if the heading type is not `TRUE`.
2. **Spike filter (optional).** Phone compasses swing wildly when pointed steeply
   upward. In the sample data the heading goes 58° → 90° → 136° → 157° in under
   a second at 46° elevation. With max merging, those swings would draw false
   peaks across about 100° of the horizon. `--max-heading-step` drops these samples.
3. **Merge.** Samples are grouped into azimuth bins and reduced to one altitude per
   bin (max or min). This also removes the repeated identical rows Theodolite
   writes while the phone is still, and it combines several files.
   Each recording is treated as a continuous path. Bins skipped during a fast
   pan get values interpolated between the neighbouring samples (`--bridge`).
   Without this, a bin missed by a high sweep but hit by a later low sweep
   would show a false notch in the horizon.
4. **Smooth (optional).** A circular moving median or mean runs over the bins
   that have data. It wraps around north and does not fill gaps with made-up values.
5. **Write.** Points are sorted by azimuth. Points at 0° and 360° are added,
   interpolated across north, so the horizon closes.

The tool also warns about azimuth gaps wider than 10° and about GPS fixes that
spread more than 25 m. A wide GPS spread usually means the sweeps were taken
from different places.

## Using the output

- **N.I.N.A.:** Options → General → Astrometry → Horizon, then select the file.
- **Stellarium:** in the landscape's `landscape.ini`, set `type = polygonal` and
  `polygonal_horizon_list = horizon.ghrz`. Also set
  `polygonal_horizon_list_mode = azDeg_altDeg`.
