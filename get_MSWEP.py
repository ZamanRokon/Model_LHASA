#!/usr/bin/env python3
"""
MSWEP NRT Daily downloader - grabs recent precip data from Google Drive via rclone
Clips to region, merges daily files, sorts timestamps → clean NetCDF output
"""
from datetime import datetime, timedelta
import argparse
import os
import subprocess
import sys
from pathlib import Path

# Config
LOCAL_DIR = Path("./MSWEP_NRT")
REMOTE_BASE = "GoogleDrive:/MSWEP_V280/NRT/Daily"
LONLATBOX = (45, 110, -5, 40)

def progress_bar(prefix: str, done: int, total: int):
    """Clean progress display"""
    if total == 0:
        return
    pct = (done / total * 100)
    bar_len = 30
    filled = int(bar_len * done / total)
    bar = '█' * filled + '░' * (bar_len - filled)
    print(f"\r{prefix} |{bar}| {pct:4.0f}% ({done}/{total})", end="", flush=True)

def run_cmd(cmd_list, silent=True):
    """Run command silently by default - FIXED subprocess bug"""
    try:
        kwargs = {
            'check': True,
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.DEVNULL
        } if silent else {'check': True}
        proc = subprocess.run(cmd_list, **kwargs)
        return True
    except subprocess.CalledProcessError:
        return False

def fetch_with_rclone(remote_path: str, local_dir: Path):
    """Download via rclone (fully quiet)"""
    local_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["rclone", "copy", "--quiet", "--drive-shared-with-me", remote_path, str(local_dir)]
    return run_cmd(cmd)

def find_downloaded_files(local_dir: Path, doy_str: str):
    """Find downloaded .nc files matching DOY"""
    return [f for f in local_dir.glob("*.nc") if doy_str in f.name]

def safe_remove(path: Path):
    """Quiet file removal"""
    try:
        if path.exists():
            path.unlink()
    except Exception:
        pass

def clean_doy_files(local_dir: Path, doy_str: str):
    """Remove any extra downloaded files for this DOY"""
    for extra in local_dir.glob(f"*{doy_str}*.nc"):
        safe_remove(extra)

def doy_str_for_date(dt):
    """YYYYDDD format"""
    return f"{dt.year}{dt.timetuple().tm_yday:03d}"

def main():
    parser = argparse.ArgumentParser(description="MSWEP NRT → daily precip NetCDF")
    parser.add_argument("date", help="YYYYMMDD reference date")
    parser.add_argument("--days", type=int, default=10, help="Days back (default: 10)")
    parser.add_argument("--keep-temp", action="store_true", help="Keep intermediates")
    args = parser.parse_args()

    try:
        ref_date = datetime.strptime(args.date, "%Y%m%d").date()
    except ValueError:
        print("ERROR: Use YYYYMMDD format")
        return 1

    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    final_file = LOCAL_DIR / f"MSWEP_{args.date}.nc"
    
    print(f"Target: {final_file}")
    print(f"Grabbing {args.days} days before {args.date}")
    print()

    clipped_files = []
    processed_days = 0

    # Download + clip pipeline
    for day_back in range(1, args.days + 1):
        target_date = ref_date - timedelta(days=day_back)
        doy_str = doy_str_for_date(target_date)
        doy_file = f"{doy_str}.nc"
        remote_path = f"{REMOTE_BASE}/{doy_file}"
        
        clip_path = LOCAL_DIR / f"temp_clip_{target_date.strftime('%Y%m%d')}.nc"
        
        progress_bar("Processing days", processed_days + 1, args.days)
        
        # Fetch directly to temp, clip, clean immediately
        temp_raw = LOCAL_DIR / f"temp_raw_{doy_str}.nc"
        
        if fetch_with_rclone(remote_path, LOCAL_DIR):
            matches = find_downloaded_files(LOCAL_DIR, doy_str)
            if matches:
                # Move first match to temp_raw
                src_file = LOCAL_DIR / matches[0].name
                src_file.rename(temp_raw)
                
                # Clip immediately
                lon1, lon2, lat1, lat2 = LONLATBOX
                cdo_cmd = [
                    "cdo", "-O", f"sellonlatbox,{lon1},{lon2},{lat1},{lat2}",
                    str(temp_raw), str(clip_path)
                ]
                
                if run_cmd(cdo_cmd):
                    clipped_files.append(clip_path)
                    processed_days += 1
                
                # Clean raw immediately
                safe_remove(temp_raw)
                clean_doy_files(LOCAL_DIR, doy_str)
        
        progress_bar("Processing days", processed_days, args.days)
    
    print()  # newline
    print(f"Processed: {processed_days}/{args.days} days")
    
    if not clipped_files:
        print("No data - check rclone/Google Drive")
        return 3

    # Merge + sort (quiet)
    print("Merging...")
    merge_cmd = ["cdo", "-O", "mergetime"] + [str(f) for f in clipped_files] + [str(final_file)]
    sort_cmd = ["cdo", "-O", "sorttimestamp", str(final_file), str(final_file)]
    
    if not (run_cmd(merge_cmd) and run_cmd(sort_cmd)):
        print("Merge failed")
        return 4
    
    # Verify
    try:
        import xarray as xr
        with xr.open_dataset(final_file) as ds:
            if "time" in ds.coords and len(ds.time) > 0:
                print(f"Time: {ds.time[0].values} → {ds.time[-1].values}")
    except:
        pass

    # Final cleanup
    if not args.keep_temp:
        print("Cleaning...")
        for f in clipped_files:
            safe_remove(f)

    print(f"Done! {final_file}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
