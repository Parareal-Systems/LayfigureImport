#!/usr/bin/env bash
# Open Blender with the given extension zips installed in a throwaway profile, for testing.
# Your own Blender preferences, add-ons and recent files are not touched; the profile is
# deleted when Blender closes.
#
#   tools/try_in_blender.sh dist/layfigure_import-1.0.0.zip [../Layfigure/dist/layfigure-0.1.0.zip ...]
#   BLENDER=/path/to/blender  LAYFIGURE_LIBRARY=/lib1:/lib2  (defaults to ~/LayfigureLibrary)
set -euo pipefail

BLENDER="${BLENDER:-blender}"
[ $# -gt 0 ] || { echo "usage: $0 extension.zip [more.zip ...]" >&2; exit 2; }

PROFILE="$(mktemp -d "${TMPDIR:-/tmp}/ia-try.XXXXXX")"
[ -d "$PROFILE" ] || { echo "Could not create a throwaway profile" >&2; exit 1; }
trap 'rm -rf "$PROFILE"' EXIT
# Config, scripts and extensions all live under this folder for every run below.
export BLENDER_USER_RESOURCES="$PROFILE"

# No --factory-startup here: each install has to keep the add-ons the previous one enabled.
for zip in "$@"; do
  "$BLENDER" --command extension install-file -r user_default --enable "$zip"
done
"$BLENDER" -b --python-expr "import bpy; bpy.context.preferences.view.show_splash = False; bpy.ops.wm.save_userpref()" >/dev/null

if [ -z "${LAYFIGURE_LIBRARY:-}" ]; then
  libs=()
  for d in "$HOME/LayfigureLibrary" "$HOME/LayfigureLibrary/dependencies"; do
    [ -d "$d" ] && libs+=("$d")
  done
  LAYFIGURE_LIBRARY="$(IFS=:; echo "${libs[*]:-}")"
fi
export LAYFIGURE_LIBRARY

echo
echo "Launching Blender with a throwaway profile ($PROFILE)"
[ -n "$LAYFIGURE_LIBRARY" ] && echo "Library: $LAYFIGURE_LIBRARY"
"$BLENDER"
