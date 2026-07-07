# LHASA — Complete Setup & Run Guide

This document walks you through everything from a fresh machine to a running
hazard forecast. Follow every step in order.

---

## Table of Contents

1. [System Requirements](#1-system-requirements)
2. [Clone the Repository](#2-clone-the-repository)
3. [Install System Tools (CDO + NCO)](#3-install-system-tools-cdo--nco)
4. [Set Up Python Environment](#4-set-up-python-environment)
5. [Set Up rclone for MSWEP](#5-set-up-rclone-for-mswep)
6. [Verify ECMWF Open Data Access](#6-verify-ecmwf-open-data-access)
7. [Place Static Data Files](#7-place-static-data-files)
8. [Run the Model](#8-run-the-model)
9. [Understanding the Output](#9-understanding-the-output)
10. [Troubleshooting](#10-troubleshooting)
11. [Upload to GitHub](#11-upload-to-github)

---

## 1. System Requirements

| What          | Minimum version | Notes                          |
|---------------|-----------------|--------------------------------|
| OS            | Ubuntu 20.04+   | WSL2 on Windows works fine     |
| Python        | 3.10            |                                |
| CDO           | 2.0             | Climate Data Operators         |
| NCO           | 4.9             | `ncatted`, `ncap2`             |
| rclone        | 1.60            | For MSWEP Google Drive access  |
| RAM           | 8 GB            | 16 GB recommended              |
| Disk          | ~5 GB free      | Per run                        |

---

## 2. Clone the Repository

```bash
git clone https://github.com/YOUR_USERNAME/Model_LHASA.git
cd Model_LHASA
```

If you are setting up from scratch without git:

```bash
mkdir Model_LHASA && cd Model_LHASA
# Copy all scripts into this folder manually
```

---

## 3. Install System Tools (CDO + NCO)

### Ubuntu / Debian / WSL2

```bash
sudo apt update
sudo apt install -y cdo nco
```

### Verify

```bash
cdo --version        # should show 2.x.x
ncatted --version    # should show NCO version
```

If `cdo` is too old from apt (< 2.0), install from source or conda:

```bash
conda install -c conda-forge cdo nco
```

---

## 4. Set Up Python Environment

### Option A — Conda (recommended)

```bash
conda env create -f environment.yml
conda activate lhasa
```

### Option B — pip + venv

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Verify key packages

```bash
python -c "import xarray, geopandas, rioxarray, dask; print('OK')"
```

---

## 5. Set Up rclone for MSWEP

MSWEP NRT data is hosted on a shared Google Drive folder. `rclone` is used to
download it. This is a one-time setup.

### Step 5.1 — Install rclone

```bash
sudo apt install rclone
# OR
curl https://rclone.org/install.sh | sudo bash
```

Verify:

```bash
rclone --version
```

### Step 5.2 — Configure rclone for Google Drive

Run the interactive config:

```bash
rclone config
```

Follow these prompts exactly:

```
n                          # New remote
GoogleDrive                # Name — MUST match exactly (case-sensitive)
drive                      # Storage type: Google Drive
                           # client_id: leave blank, press Enter
                           # client_secret: leave blank, press Enter
1                          # scope: full access
                           # root_folder_id: leave blank
                           # service_account_file: leave blank
n                          # advanced config: No
y                          # auto config: Yes (opens browser)
```

A browser window will open. Log in with the Google account that has access to
the MSWEP shared drive. Authorize rclone.

Back in terminal:

```
n                          # Team Drive: No
y                          # Confirm and save
q                          # Quit config
```

### Step 5.3 — Verify rclone access

```bash
rclone ls GoogleDrive:/MSWEP_V280/NRT/Daily --drive-shared-with-me | head -5
```

You should see `.nc` files listed. If you see an error, check that:
- The Google account has been granted access to the MSWEP shared drive
- The remote name is exactly `GoogleDrive` (check `rclone config show`)

### Step 5.4 — Headless / server setup (no browser)

If you are on a remote server with no browser:

```bash
rclone config
# choose: n → name it GoogleDrive → drive → ...
# When asked auto config: type n
# It will print a URL — open that URL in a browser on any machine
# Paste the verification code back into the terminal
```

---

## 6. Verify ECMWF Open Data Access

ECMWF HRES data is downloaded from `storage.googleapis.com/ecmwf-open-data`
over plain HTTPS — no account or API key required.

Test connectivity:

```bash
curl -I "https://storage.googleapis.com/ecmwf-open-data/" 2>/dev/null | head -3
# Should return HTTP/2 200 or 403 (both mean the server is reachable)
```

The downloader (`get_HRES.py`) fetches index files and range-downloads only
the `tp` (total precipitation) variable — it does not download full GRIB files.

---

## 7. Place Static Data Files

The model requires three static files that are **not included in the repository**
(too large / project-specific). Place them manually:

```bash
mkdir -p static_data
```

| File                        | Variable  | Description                          |
|-----------------------------|-----------|--------------------------------------|
| `static_data/hill.json`     | geometry  | Hillslope mask polygon (GeoJSON)     |
| `static_data/hist_ari.nc`   | `p95`     | Historical 95th percentile ARI (mm)  |
| `static_data/sus_map.nc`    | `sus_map` | Susceptibility raster (values 1–5)   |

All files must be in **EPSG:4326** with `lat` and `lon` coordinate names.

Verify with:

```bash
python -c "
import xarray as xr, geopandas as gpd
gpd.read_file('static_data/hill.json')
xr.open_dataset('static_data/hist_ari.nc')['p95']
xr.open_dataset('static_data/sus_map.nc')['sus_map']
print('Static files OK')
"
```

---

## 8. Run the Model

### Full pipeline — all forecast days

```bash
python lhasa.py 20250622 all
```

This does everything in order:
1. Downloads MSWEP NRT (10 days back) via rclone
2. Downloads ECMWF HRES (15-day forecast) via HTTPS
3. Merges and regrids both datasets (`ls_precip.sh`)
4. Computes ARI + hazard classification for forecast days 1, 2, 3, 5

### Single forecast day

```bash
python lhasa.py 20250622 1    # current day only
python lhasa.py 20250622 2    # day 2 forecast
python lhasa.py 20250622 3    # day 3 forecast
python lhasa.py 20250622 5    # day 5 forecast
```

### Re-run without re-downloading

If `input_data/ls_precip_YYYYMMDD.nc` already exists, the download and merge
step is skipped automatically.

```bash
python lhasa.py 20250622 all   # second run: skips download, reruns hazard only
```

### Run ls_precip.sh manually (optional)

```bash
bash ls_precip.sh 20250622
```

---

## 9. Understanding the Output

Output files are written to `output_data/YYYYMMDD/`:

```
output_data/20250622/
├── lhasa_20250622.nc        ← forecast day 1 (same date)
├── lhasa_20250622_D2.nc     ← forecast day 2 (+1 day)
├── lhasa_20250622_D3.nc     ← forecast day 3 (+2 days)
└── lhasa_20250622_D5.nc     ← forecast day 5 (+4 days)
```

Each NetCDF contains four variables on the same lat/lon grid:

- **`ARI`** — Antecedent Rainfall Index in mm. Continuous float. Covers
  hillslope areas only (clipped to `hill.json`).
- **`HeavyRain`** — `1.0` where ARI exceeds the historical 95th percentile,
  `NaN` everywhere else.
- **`ModerateHazard`** — `1.0` where heavy rain AND susceptibility > 2.
- **`HighHazard`** — `1.0` where heavy rain AND susceptibility ≥ 4.

Inspect with Python:

```python
import xarray as xr
ds = xr.open_dataset('output_data/20250622/lhasa_20250622.nc')
print(ds)
```

Visualise in QGIS: drag the `.nc` file in, select a variable from the layer
dialog, and style accordingly.

---

## 10. Troubleshooting

### rclone: `Failed to create file system: didn't find section in config file`

The remote name in your rclone config doesn't match `GoogleDrive`. Check:

```bash
rclone listremotes
```

If it shows a different name (e.g. `gdrive:`), edit `get_MSWEP.py` line:

```python
REMOTE_BASE = "YOUR_REMOTE_NAME:/MSWEP_V280/NRT/Daily"
```

---

### CDO: `Unsupported grid type` or `generic coordinates`

The HRES file is missing coordinate attributes. `ls_precip.sh` fixes this
automatically with `ncatted`. If you see this outside the pipeline, run:

```bash
ncatted -O \
  -a units,lat,o,c,"degrees_north" \
  -a units,lon,o,c,"degrees_east" \
  -a axis,lat,o,c,"Y" \
  -a axis,lon,o,c,"X" \
  input.nc output.nc
```

---

### `No data in 7-day window`

The merged precip file may not cover the dates you need. Check:

```bash
python -c "
import xarray as xr
ds = xr.open_dataset('input_data/ls_precip_20250622.nc')
print(ds.time.values)
"
```

Make sure the date range covers the 7 days before your target date.

---

### `KeyError: p95` or `KeyError: sus_map`

Variable name mismatch in your static files. Check what variables are actually
in the files:

```bash
python -c "import xarray as xr; print(xr.open_dataset('static_data/hist_ari.nc'))"
python -c "import xarray as xr; print(xr.open_dataset('static_data/sus_map.nc'))"
```

Then update the variable names in `lhasa.py` lines:

```python
hist_ari['p95']        # change p95 to match your file
susc['sus_map']        # change sus_map to match your file
```

---

### ECMWF download returns 0 records

ECMWF Open Data keeps roughly the last 3–5 days of forecasts publicly. Dates
older than that will return no index files. Use the most recent available date.

---

## 11. Upload to GitHub

### Step 11.1 — Create a new repository on GitHub

1. Go to https://github.com/new
2. Name it `Model_LHASA`
3. Set to **Private** (recommended — output data can be large)
4. Do **not** initialise with README (you already have one)
5. Click **Create repository**

### Step 11.2 — Initialise git locally

```bash
cd /path/to/Model_LHASA

git init
git add .
git commit -m "Initial commit: LHASA pipeline"
```

### Step 11.3 — Connect and push

```bash
git remote add origin https://github.com/YOUR_USERNAME/Model_LHASA.git
git branch -M main
git push -u origin main
```

### Step 11.4 — Check what was pushed

Go to `https://github.com/YOUR_USERNAME/Model_LHASA` and verify all scripts,
docs, and config files are present.

Large data directories (`MSWEP_NRT/`, `ECMWF_HRES/`, `input_data/`,
`output_data/`) are excluded by `.gitignore` and will not be pushed.

### Step 11.5 — Subsequent updates

```bash
git add .
git commit -m "describe what changed"
git push
```

---

## Appendix — ARI Weight Table

| Day (most recent = 0) | Weight     |
|-----------------------|------------|
| 0 (today)             | 1.0        |
| 1                     | 0.25       |
| 2                     | 0.111      |
| 3                     | 0.0625     |
| 4                     | 0.04       |
| 5                     | 0.02778    |
| 6                     | 0.02041    |

Weights decrease exponentially. Recent rainfall has the strongest influence
on the hazard signal.
