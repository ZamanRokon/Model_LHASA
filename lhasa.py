'''
LHASA Landslide Hazard Assessment
----------------------------------
python lhasa.py 20250911 1    -> processes day 1 only
python lhasa.py 20250911 2    -> processes day 2 only
python lhasa.py 20250911 3    -> processes day 3 only
python lhasa.py 20250911 5    -> processes day 5 only
python lhasa.py 20250911 all  -> processes days 1, 2, 3, and 5
'''

import os
import sys
import shutil
import subprocess
import numpy as np
import pandas as pd
import xarray as xr
import geopandas as gpd
import rioxarray
import dask.array as da
from rasterio.enums import Resampling

# ─── Path Configuration ───────────────────────────────────────────────────────

INPUT_DIR  = './input_data'
OUTPUT_DIR = './output_data'
STATIC_DIR = './static_data'

HILL_FILE     = os.path.join(STATIC_DIR, 'hill.json')
HIST_ARI_FILE = os.path.join(STATIC_DIR, 'hist_ari.nc')
SUSC_FILE     = os.path.join(STATIC_DIR, 'sus_map.nc')

PRECIP_SCRIPT = './ls_precip.sh'

# ─── Weights for 7-day rolling ARI ───────────────────────────────────────────

WEIGHTS    = np.array([1.0, 0.25, 0.111, 0.0625, 0.04, 0.02778, 0.02040816])
WEIGHT_SUM = WEIGHTS.sum()
CHUNK_SIZE = 100

# ─── Helpers ─────────────────────────────────────────────────────────────────

def _banner(text):
    w = shutil.get_terminal_size().columns
    print(f"\n\n  {text}")
    print(f"  {'─' * min(50, w - 4)}")

def _precip_input(base_date_str):
    return os.path.join(INPUT_DIR, f'ls_precip_{base_date_str}.nc')

def _output_path(base_date_str, forecast_day):
    suffix  = base_date_str if forecast_day == 1 else f'{base_date_str}_D{forecast_day}'
    day_dir = os.path.join(OUTPUT_DIR, base_date_str)
    os.makedirs(day_dir, exist_ok=True)
    return os.path.join(day_dir, f'lhasa_{suffix}.nc')

# ─── Precipitation merge ─────────────────────────────────────────────────────

def run_precip_merge(base_date_str):
    """Run ls_precip.sh to merge MSWEP + HRES. Skips if output already exists."""
    out_file = _precip_input(base_date_str)

    if os.path.exists(out_file):
        print(f"  Precip file already exists, skipping merge: {out_file}")
        return

    _banner(f'Merging precipitation for {base_date_str}')

    if not os.path.exists(PRECIP_SCRIPT):
        print(f"  ERROR: {PRECIP_SCRIPT} not found.")
        sys.exit(1)

    result = subprocess.run(['bash', PRECIP_SCRIPT, base_date_str], check=False)

    if result.returncode != 0:
        print(f"\n  ERROR: ls_precip.sh failed with exit code {result.returncode}")
        sys.exit(result.returncode)

    print(f"  Precip merge complete -> {out_file}")

# ─── Core processing ─────────────────────────────────────────────────────────

def process_forecast_day(base_date_str, forecast_day):
    base_date   = pd.Timestamp(base_date_str)
    target_date = base_date + pd.Timedelta(days=forecast_day - 1)
    out_file    = _output_path(base_date_str, forecast_day)

    _banner(f'Forecast day {forecast_day}  ->  target {target_date.strftime("%Y-%m-%d")}')

    # 1. Load merged precipitation
    ds = xr.open_dataset(_precip_input(base_date_str))
    ds['time'] = pd.to_datetime(ds['time'].values)

    # 2. Select 7-day window ending on target_date
    start_date   = target_date - pd.Timedelta(days=6)
    end_date     = target_date + pd.Timedelta(days=1)
    precip_7days = ds['precipitation'].sel(time=slice(start_date, end_date))

    # 3. Compute weighted ARI
    weighted = precip_7days.copy()
    for i in range(7):
        weighted[i] = weighted[i] * WEIGHTS[i]
    ari      = weighted.sum(dim='time') / WEIGHT_SUM
    ari.name = 'ARI'

    # 4. Clip to hillslope mask
    hill_gdf = gpd.read_file(HILL_FILE)
    ari.rio.write_crs("EPSG:4326", inplace=True)
    ari_clipped      = ari.rio.clip(hill_gdf.geometry, hill_gdf.crs, drop=True)
    ari_clipped.name = 'ARI'

    # 5. Load static layers
    hist_ari = xr.open_dataset(HIST_ARI_FILE).rio.write_crs("EPSG:4326")
    susc     = xr.open_dataset(SUSC_FILE).rio.write_crs("EPSG:4326")

    target_lon = susc.lon.values
    target_lat = susc.lat.values

    # 6. Align all grids
    print("  Interpolating ARI to target grid ...")
    ari_aligned      = ari_clipped.interp(lon=target_lon, lat=target_lat, method='nearest')
    ari_aligned.name = 'ARI'

    print("  Interpolating historical ARI to target grid ...")
    hist_aligned = hist_ari['p95'].interp(lon=target_lon, lat=target_lat, method='nearest')

    print("  Interpolating susceptibility to target grid ...")
    susc_aligned = susc['sus_map'].interp(lon=target_lon, lat=target_lat, method='nearest')

    # 7. Chunk for dask — keep all as dask arrays through boolean logic
    ari_c  = ari_aligned.chunk({'lat': CHUNK_SIZE, 'lon': CHUNK_SIZE})
    hist_c = hist_aligned.chunk({'lat': CHUNK_SIZE, 'lon': CHUNK_SIZE})
    susc_c = susc_aligned.chunk({'lat': CHUNK_SIZE, 'lon': CHUNK_SIZE})

    # 8. Decision-tree hazard classification
    #    Keep masks as pure boolean dask arrays, apply .where() only at the end
    print("  Classifying heavy rainfall ...")
    heavy_mask    = ari_c > hist_c                          # bool dask
    moderate_mask = heavy_mask & (susc_c > 2)              # bool dask
    high_mask     = heavy_mask & (susc_c >= 4)             # bool dask

    print("  Classifying moderate hazard ...")
    print("  Classifying high hazard ...")

    # Convert to float32, replace False->NaN, compute
    heavy_rain = xr.where(heavy_mask,    1.0, np.nan).astype(np.float32).compute()
    moderate   = xr.where(moderate_mask, 1.0, np.nan).astype(np.float32).compute()
    high       = xr.where(high_mask,     1.0, np.nan).astype(np.float32).compute()

    heavy_rain.name = 'HeavyRain'
    moderate.name   = 'ModerateHazard'
    high.name       = 'HighHazard'

    # 9. Combine into one NetCDF
    combined = xr.Dataset({
        'ARI':            ari_aligned,
        'HeavyRain':      heavy_rain,
        'ModerateHazard': moderate,
        'HighHazard':     high,
    })

    combined['ARI'].attrs.update({
        'long_name': 'Antecedent Rainfall Index (7-day weighted)',
        'units':     'mm',
    })
    combined['HeavyRain'].attrs.update({
        'long_name': 'Heavy rainfall flag  (ARI > historical p95)',
        'units':     '1',
    })
    combined['ModerateHazard'].attrs.update({
        'long_name': 'Moderate landslide hazard  (heavy rain & susceptibility > 2)',
        'units':     '1',
    })
    combined['HighHazard'].attrs.update({
        'long_name': 'High landslide hazard  (heavy rain & susceptibility >= 4)',
        'units':     '1',
    })
    combined.attrs.update({
        'description':  'LHASA landslide hazard assessment',
        'base_date':    base_date_str,
        'target_date':  target_date.strftime('%Y-%m-%d'),
        'forecast_day': forecast_day,
    })

    combined.to_netcdf(out_file)

    print(f"\n  Output -> {out_file}")
    print(f"  Variables: ARI | HeavyRain | ModerateHazard | HighHazard")

    ds.close()
    hist_ari.close()
    susc.close()

    return True

# ─── Entry point ─────────────────────────────────────────────────────────────

if __name__ == '__main__':
    if len(sys.argv) not in [2, 3]:
        print("Usage: python lhasa.py YYYYMMDD [forecast_day|all]")
        print("       forecast_day: 1, 2, 3, 5, or 'all'  (default: 1)")
        sys.exit(1)

    date_str     = sys.argv[1]
    forecast_arg = sys.argv[2] if len(sys.argv) == 3 else '1'

    if forecast_arg.lower() == 'all':
        forecast_days = [1, 2, 3, 5]
    else:
        try:
            fd = int(forecast_arg)
            if fd not in [1, 2, 3, 5]:
                raise ValueError
            forecast_days = [fd]
        except ValueError:
            print("Error: forecast_day must be 1, 2, 3, 5, or 'all'")
            sys.exit(1)

    print(f"\n  Base date : {date_str}")
    print(f"  Days      : {forecast_days}")

    # Run precipitation merge first (once per date)
    run_precip_merge(date_str)

    for day in forecast_days:
        try:
            process_forecast_day(date_str, day)
        except Exception as exc:
            print(f"\n  ERROR on day {day}: {exc}")

    print(f"\n  All done for {date_str}\n")