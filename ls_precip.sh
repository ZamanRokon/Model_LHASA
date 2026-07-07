#!/usr/bin/env bash
# ls_precip.sh -- merge MSWEP + ECMWF HRES precip data
# Usage: ./ls_precip.sh YYYYMMDD
set -euo pipefail
DATE="${1:?Usage: $0 YYYYMMDD}"
[[ $DATE =~ ^[0-9]{8}$ ]] || { echo "Need YYYYMMDD" >&2; exit 1; }
MSWEP="MSWEP_NRT/MSWEP_${DATE}.nc"
HRES="ECMWF_HRES/ECMWF_${DATE}.nc"
OUT="input_data/ls_precip_${DATE}.nc"
for tool in cdo ncatted ncap2; do
    command -v "$tool" >/dev/null 2>&1 || { echo "Need $tool" >&2; exit 1; }
done
echo "=== Precip merge for ${DATE} ==="
[[ -f "$MSWEP" ]] || { echo "Fetching MSWEP..."; python3 get_MSWEP.py "$DATE"; }
[[ -f "$HRES" ]]  || { echo "Fetching HRES...";  python3 get_HRES.py  "$DATE"; }
echo "MSWEP: $(du -h "$MSWEP" | cut -f1)"
echo "HRES:  $(du -h "$HRES"  | cut -f1)"
echo
mkdir -p input_data
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cp "$MSWEP" "$TMP/mswep.nc"
cp "$HRES"  "$TMP/hres.nc"
REF_DATE=$(cdo -s showtimestamp "$TMP/mswep.nc" | head -1 | xargs | cut -d' ' -f1)
echo "1. Aligning HRES time to MSWEP reference: $REF_DATE..."
cdo settaxis,"$REF_DATE",00:00:00,1day "$TMP/hres.nc" "$TMP/hres_time.nc"
cdo setreftime,"$REF_DATE",00:00:00 "$TMP/hres_time.nc" "$TMP/hres_ref.nc"
rm "$TMP/hres_time.nc"
echo "2. Fixing HRES coordinate attributes so CDO recognises lonlat grid..."
ncatted -O \
  -a units,lat,o,c,"degrees_north" \
  -a units,lon,o,c,"degrees_east" \
  -a axis,lat,o,c,"Y" \
  -a axis,lon,o,c,"X" \
  "$TMP/hres_ref.nc" "$TMP/hres_fix.nc"
echo "3. Regridding HRES -> MSWEP (${REF_DATE} base)..."
cdo griddes "$TMP/mswep.nc" > "$TMP/grid.txt"
cdo -O remapbil,"$TMP/grid.txt" "$TMP/hres_fix.nc" "$TMP/hres_rg.nc"
echo "4. Merging precipitation datasets..."
cdo -O mergetime "$TMP/hres_rg.nc" "$TMP/mswep.nc" "$TMP/merged.nc"
cdo -O sorttimestamp "$TMP/merged.nc" "$OUT"
echo "5. Cleaning metadata..."
ncatted -O -a history,global,d,, -a history_of_appended_files,global,d,, "$OUT" "$OUT" 2>/dev/null || true
echo
echo "SUCCESS -> $OUT ($(du -h "$OUT" | cut -f1))"
echo "Time base: $REF_DATE | MSWEP(10d) + HRES(15d) precipitation merged!"