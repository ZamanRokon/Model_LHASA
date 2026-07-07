#!/usr/bin/env python3
"""
ECMWF Open Data IFS HRES (0.25°) downloader for tp only from googleapi,
then compute DAILY precipitation from accumulated tp and save as NetCDF.
"""
import os
import sys
import json
import shutil
import argparse
import subprocess
import numpy as np
import pandas as pd
import xarray as xr
import requests
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

TP_VAR = "tp"
STEPS = list(range(0, 361, 6))          # 0..360 every 6h
DEFAULT_TIME = "00z"

OUT_ROOT = Path("./ECMWF_HRES")
LONLAT_BOX = (65, 110, 5, 40)
MAX_WORKERS_DEFAULT = min(32, (os.cpu_count() or 4) * 2)

def progress_bar(prefix: str, done: int, total: int):
    """Clean progress bar without extra noise"""
    if total == 0:
        return
    pct = (done / total * 100.0)
    bar_len = 40
    filled = int(bar_len * done // total)
    bar = '█' * filled + '░' * (bar_len - filled)
    print(f"\r{prefix} |{bar}| {pct:6.1f}% ({done}/{total})", end="", flush=True)

def run_cmd(cmd, *, silent=True):
    """Run shell command quietly"""
    stdout = subprocess.DEVNULL if silent else None
    stderr = subprocess.DEVNULL if silent else None
    subprocess.run(cmd, check=True, stdout=stdout, stderr=stderr)

def http_download(url: str, out_path: Path, timeout=60) -> bool:
    """Simple HTTP download"""
    try:
        r = requests.get(url, timeout=timeout)
        if r.status_code != 200:
            return False
        out_path.write_bytes(r.content)
        return True
    except Exception:
        return False

def http_range_download(url: str, out_path: Path, start: int, end: int, timeout=120) -> bool:
    """HTTP range download for GRIB slices"""
    headers = {"Range": f"bytes={start}-{end}"}
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        if r.status_code not in (200, 206):
            return False
        out_path.write_bytes(r.content)
        return True
    except Exception:
        return False

def safe_datetime_index(times_vals):
    """Robust datetime parsing"""
    try:
        return pd.DatetimeIndex(pd.to_datetime(times_vals))
    except Exception:
        return pd.DatetimeIndex([pd.Timestamp(str(t)) for t in times_vals])

def compute_daily_from_accum(acc_da: xr.DataArray):
    """Convert 6-hourly accumulations to daily totals"""
    times = safe_datetime_index(acc_da["time"].values)
    
    # Find midnight points for daily calculation
    midnights = np.where((times.hour == 0) & (times.minute == 0))[0]
    
    if len(midnights) >= 2:
        daily_times = []
        daily_data = []
        
        for i in range(len(midnights) - 1):
            idx0, idx1 = midnights[i], midnights[i + 1]
            t0 = times[idx0]
            
            daily = (acc_da.isel(time=idx1).values - acc_da.isel(time=idx0).values).astype("float32")
            
            # Fix negatives and NaNs
            daily = np.maximum(daily, 0.0)
            daily = np.nan_to_num(daily, nan=0.0)
            
            daily_times.append(t0)
            daily_data.append(daily)
        
        return pd.DatetimeIndex(daily_times), np.stack(daily_data, axis=0)
    
    # Fallback: look for 24h pairs
    time_to_idx = {t: i for i, t in enumerate(times)}
    daily_times = []
    daily_data = []
    
    for i, t in enumerate(times):
        t_next = t + pd.Timedelta(days=1)
        if t_next in time_to_idx:
            idx0 = i
            idx1 = time_to_idx[t_next]
            daily = (acc_da.isel(time=idx1).values - acc_da.isel(time=idx0).values).astype("float32")
            daily = np.maximum(daily, 0.0)
            daily = np.nan_to_num(daily, nan=0.0)
            daily_times.append(t)
            daily_data.append(daily)
    
    if not daily_data:
        raise RuntimeError("No valid daily pairs found in time series")
    
    return pd.DatetimeIndex(daily_times), np.stack(daily_data, axis=0)

def unit_factor_to_mm(units: str | None) -> float:
    """Convert precipitation units to mm factor"""
    if not units:
        return 1000.0  # assume meters
    
    u = units.strip().lower()
    if any(x in u for x in ("m", "meter")):
        return 1000.0
    if any(x in u for x in ("kg m-2", "kg/m^2", "mm")):
        return 1.0
    return 1000.0  # default

def base_url_for(date: str, time_str: str) -> str:
    """ECMWF open data base URL"""
    return f"https://storage.googleapis.com/ecmwf-open-data/{date}/{time_str}/ifs/0p25/oper"

def download_index_files(date: str, time_str: str, index_dir: Path, max_workers: int) -> list[Path]:
    """Download forecast index files"""
    base_url = base_url_for(date, time_str)
    index_dir.mkdir(parents=True, exist_ok=True)
    
    def fetch_one(step):
        url = f"{base_url}/{date}000000-{step}h-oper-fc.index"
        out = index_dir / f"{date}000000-{step}h-oper-fc.index"
        
        if http_download(url, out):
            try:
                if '"param"' in out.read_text(errors="ignore"):
                    return out
            except Exception:
                pass
        out.unlink(missing_ok=True)
        return None
    
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_one, s): s for s in STEPS}
        results = []
        for done, fut in enumerate(as_completed(futures), 1):
            result = fut.result()
            if result:
                results.append(result)
            progress_bar("Fetching indexes", done, len(STEPS))
    
    print()  # newline after progress
    results.sort(key=lambda x: x.name)
    return results

def parse_tp_records(index_files: list[Path]) -> list[dict]:
    """Extract total precipitation records from indexes"""
    records = []
    for f in index_files:
        try:
            for line in f.open("r", encoding="utf-8", errors="ignore"):
                if line.strip() and '"param"' in line:
                    try:
                        obj = json.loads(line.strip())
                        if obj.get("param") == TP_VAR:
                            records.append(obj)
                    except json.JSONDecodeError:
                        continue
        except Exception:
            continue
    records.sort(key=lambda o: (int(o.get("step", 0)), int(o.get("_offset", 0))))
    return records

def download_tp_slices(date: str, time_str: str, records: list[dict], grib_dir: Path, max_workers: int) -> list[Path]:
    """Download TP GRIB2 slices using range requests"""
    base_url = base_url_for(date, time_str)
    grib_dir.mkdir(parents=True, exist_ok=True)
    
    # Assign output filenames to avoid collisions - FIXED BUG HERE
    step_idx = {}
    for rec in records:
        step = int(rec["step"])
        if step not in step_idx:
            step_idx[step] = 0
        rec["out_idx"] = step_idx[step]
        step_idx[step] += 1
    
    def fetch_slice(rec):
        step = int(rec["step"])
        offset, length = int(rec["_offset"]), int(rec["_length"])
        
        out = grib_dir / f"{TP_VAR}_{step}h_{rec['out_idx']:02d}.grib2"
        if out.exists() and out.stat().st_size > 0:
            return out
        
        url = f"{base_url}/{date}000000-{step}h-oper-fc.grib2"
        if http_range_download(url, out, offset, offset + length - 1):
            return out
        out.unlink(missing_ok=True)
        return None
    
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_slice, rec): rec for rec in records}
        out_files = []
        for done, fut in enumerate(as_completed(futures), 1):
            result = fut.result()
            if result:
                out_files.append(result)
            progress_bar("Fetching precip data", done, len(records))
    
    print()
    out_files.sort(key=lambda p: (int(p.stem.split("_")[1].replace("h", "")), p.name))
    return out_files

def build_daily_netcdf(grib_files: list[Path], tmp_dir: Path, raw_nc: Path, final_nc: Path):
    """Merge GRIB → daily NetCDF using CDO + xarray"""
    if shutil.which("cdo") is None:
        raise RuntimeError("cdo required but not found in PATH")
    
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_merged = tmp_dir / "tp_merged.nc"
    
    print("Merging GRIB files with CDO...")
    run_cmd(["cdo", "-O", "-f", "nc4", "-b", "F32", "mergetime"] + 
            [str(p) for p in grib_files] + [str(tmp_merged)])
    
    lon1, lon2, lat1, lat2 = LONLAT_BOX
    print("Cropping to region...")
    run_cmd(["cdo", "-O", f"sellonlatbox,{lon1},{lon2},{lat1},{lat2}", 
             str(tmp_merged), str(raw_nc)])
    
    # Process with xarray
    with xr.open_dataset(raw_nc) as ds:
        da = ds[TP_VAR] if TP_VAR in ds.data_vars else next(iter(ds.data_vars))
        
        # Find lat/lon dimensions
        lat_dim = next((d for d in da.dims if 'lat' in d.lower()), 'latitude')
        lon_dim = next((d for d in da.dims if 'lon' in d.lower()), 'longitude')
        
        print("Computing daily totals...")
        daily_times, daily_data = compute_daily_from_accum(da)
        
        factor = unit_factor_to_mm(da.attrs.get("units"))
        print(f"  Converting units (factor={factor})")
        daily_mm = daily_data * factor
        
        # Build final dataset
        out_da = xr.DataArray(
            daily_mm.astype("float32"),
            dims=("time", lat_dim, lon_dim),
            coords={
                "time": daily_times,
                lat_dim: ds[lat_dim].values.squeeze(),
                lon_dim: ds[lon_dim].values.squeeze()
            },
            name="precipitation",
            attrs={
                "long_name": "Daily total precipitation",
                "standard_name": "precipitation_amount",
                "units": "mm"
            }
        )
        
        out_ds = out_da.to_dataset()
        out_ds.attrs.update({
            "title": f"ECMWF HRES daily precipitation {daily_times[0].strftime('%Y-%m-%d')}",
            "source": "ECMWF Open Data IFS HRES 0.25°",
            "processed": datetime.now(timezone.utc).isoformat() + "Z"
        })
        
        print("Saving final NetCDF...")
        encoding = {"precipitation": {"dtype": "float32", "zlib": True, "complevel": 4}}
        out_ds.to_netcdf(final_nc, encoding=encoding)

def main():
    parser = argparse.ArgumentParser(description="Grab ECMWF HRES precip → daily NetCDF")
    parser.add_argument("date", help="YYYYMMDD forecast date")
    parser.add_argument("--time", default=DEFAULT_TIME, choices=["00z", "12z"], 
                       help="Model run time")
    parser.add_argument("--workers", type=int, default=MAX_WORKERS_DEFAULT)
    args = parser.parse_args()
    
    date, time_str = args.date.strip(), args.time.strip()
    if len(date) != 8 or not date.isdigit():
        print("ERROR: use YYYYMMDD format")
        return 1
    
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    work_dir = OUT_ROOT / f"_work_{date}_{time_str}"
    final_nc = OUT_ROOT / f"ECMWF_{date}.nc"
    
    print(f"Target: {final_nc}")
    print(f"Using {args.workers} workers")
    print()
    
    # Download pipeline
    index_dir = work_dir / "index"
    grib_dir = work_dir / "tp_grib" 
    tmp_dir = work_dir / "tmp"
    raw_nc = work_dir / f"ECMWF_{date}_{time_str}_raw.nc"
    
    indexes = download_index_files(date, time_str, index_dir, args.workers)
    print(f"Indexes: {len(indexes)} files")
    
    if not indexes:
        print("\nNo index files available")
        return 3
    
    records = parse_tp_records(indexes)
    print(f"Precip records: {len(records)}")
    
    if not records:
        print("\nNo precipitation data found")
        return 4
    
    grib_files = download_tp_slices(date, time_str, records, grib_dir, args.workers)
    if not grib_files:
        print("\nDownload failed")
        return 5
    
    try:
        build_daily_netcdf(grib_files, tmp_dir, raw_nc, final_nc)
    except Exception as e:
        print(f"\nProcessing failed: {e}")
        return 6
    
    shutil.rmtree(work_dir, ignore_errors=True)
    print(f"\nDone! Saved: {final_nc}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
