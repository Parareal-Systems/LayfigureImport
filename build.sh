#!/usr/bin/env bash
# Build the installable Blender extension: dist/layfigure_import-<version>.zip
#
#   ./build.sh              build, validate, then open Blender with it in a throwaway profile
#   ./build.sh --no-launch  build and validate only
#   BLENDER=/path/to/blender ./build.sh
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
BLENDER="${BLENDER:-blender}"
LAUNCH=1
[ "${1:-}" = "--no-launch" ] && LAUNCH=0
command -v "$BLENDER" >/dev/null || { echo "Blender not found (set BLENDER=/path/to/blender)" >&2; exit 1; }

cd "$HERE"
code_ver="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' layfigure_import/__init__.py)"
manifest_ver="$(sed -n 's/^version = "\(.*\)"/\1/p' layfigure_import/blender_manifest.toml)"
[ "$code_ver" = "$manifest_ver" ] || {
  echo "Version mismatch: __init__.py has $code_ver, blender_manifest.toml has $manifest_ver" >&2; exit 1; }
find layfigure_import -name __pycache__ -prune -exec rm -rf {} +
mkdir -p dist
rm -f dist/layfigure_import-*.zip

# --factory-startup keeps your own Blender preferences and add-ons out of the build.
"$BLENDER" --factory-startup --command extension build --source-dir layfigure_import --output-dir dist
zip="$(ls dist/layfigure_import-*.zip)"
"$BLENDER" --factory-startup --command extension validate "$zip"
find layfigure_import -name __pycache__ -prune -exec rm -rf {} +

echo
echo "Built $HERE/$zip"
echo "Install: Blender > Preferences > Get Extensions > Install from Disk"

# The Genesis 9 conversions use Layfigure's DSON reader, so try it alongside Layfigure's latest build.
layfigure_zip="$(ls -t "$HERE"/../Layfigure/dist/layfigure-*.zip 2>/dev/null | head -1 || true)"
[ -n "$layfigure_zip" ] || echo "(Layfigure's dist/ has no zip: conversions will be unavailable in the test session)"
[ "$LAUNCH" = 1 ] && BLENDER="$BLENDER" tools/try_in_blender.sh "$zip" ${layfigure_zip:+"$layfigure_zip"}
exit 0
