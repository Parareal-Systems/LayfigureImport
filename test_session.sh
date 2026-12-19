#!/usr/bin/env bash
# One-off Blender session with every Layfigure add-on freshly built, for rapid reproducible testing.
#
#   ./test_session.sh                      build all, fresh profile, open Blender
#   ./test_session.sh --no-build           reuse the zips already in each dist/
#   ./test_session.sh --keep               keep the profile (and its log) after Blender closes
#   ./test_session.sh --open scene.blend   open a .blend (before any --python script runs)
#   ./test_session.sh --python repro.py    run a script once the window is up (repeatable)
#   ./test_session.sh -b --python t.py     headless: same profile setup, no window
#   ./test_session.sh --python t.py -- -- a b   after --: Blender's own args (a 2nd -- starts sys.argv for scripts)
#   ./test_session.sh --install            build, then install into YOUR Blender profile and save the
#                                          library paths in its preferences (close Blender first)
#
# Builds every add-on project beside this one that has a build*.sh (Layfigure, Layfigure Import, ...), with
# those scripts, then installs and enables the zips in an empty profile (BLENDER_USER_RESOURCES in a temp
# folder), so your own preferences and add-ons are never loaded or changed. The libraries are set in
# Layfigure's preferences, and Layfigure Import follows them: LAYFIGURE_LIBRARY (':'-separated) if set, else
# ~/LayfigureLibrary, each with its sub-libraries (child folders with a layfigure_library.json). Imports go into the
# first one. Per-machine values can go in ~/.config/layfigure/env as KEY=VALUE lines (see layfigure_env.sh); the
# environment wins.
set -euo pipefail

TOOLS="$(dirname "$(readlink -f "$0")")"
. "$TOOLS/layfigure_env.sh"                             # the config file; library and add-on discovery
BLENDER="${BLENDER:-blender}"
LIBRARY="$(layfigure_library_roots)"

build=1 keep=0 background=0 install=0
blender_args=()
open_file=()
while [ $# -gt 0 ]; do
  case "$1" in
    --no-build) build=0 ;;
    --keep) keep=1 ;;
    --install) install=1 ;;
    -b|--background) background=1 ;;
    --open) open_file=("$(readlink -f "$2")"); shift ;;
    --python) blender_args+=(--python "$(readlink -f "$2")"); shift ;;
    --) shift; blender_args+=("$@"); break ;;
    -h|--help) sed -n '2,20p' "$(readlink -f "$0")"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
command -v "$BLENDER" >/dev/null || { echo "Blender not found (set BLENDER=/path/to/blender)" >&2; exit 1; }

layfigure_addon_zips "$build" || exit 1                 # LAYFIGURE_ZIPS, LAYFIGURE_ADDONS
zips=("${LAYFIGURE_ZIPS[@]}")
ADDONS="${LAYFIGURE_ADDONS[*]}"

PROFILE="$(mktemp -d "${TMPDIR:-/tmp}/layfigure-test.XXXXXX")"
if [ "$install" = 1 ]; then
  if pgrep -x blender >/dev/null; then
    echo "Blender is running: close it first (it saves its preferences on exit and would undo this)" >&2
    rm -rf "$PROFILE"; exit 1
  fi
  PROFILE_ENV=()                                    # your own Blender profile
  keep=0
else
  PROFILE_ENV=(BLENDER_USER_RESOURCES="$PROFILE")   # a throwaway profile
fi
cleanup() { [ "$keep" = 1 ] && echo "profile kept: $PROFILE" || rm -rf "$PROFILE"; }
trap cleanup EXIT

for z in "${zips[@]}"; do
  echo "== installing $(basename "$z")"
  env "${PROFILE_ENV[@]}" "$BLENDER" -b --command extension install-file -r user_default -e "$z" \
    | grep -E "STATUS|rror" || true
done

cat >"$PROFILE/setup_session.py" <<'EOF'
"""Point the Layfigure add-ons at the test libraries (LAYFIGURE_TEST_LIBRARY, ':'-separated)."""
import os
import bpy

libs = [p for p in os.environ.get("LAYFIGURE_TEST_LIBRARY", "").split(os.pathsep) if p]
for p in [p for p in libs if not os.path.isdir(p)]:
    print("LAYFIGURE TEST: WARNING library folder does not exist:", p)
addons = bpy.context.preferences.addons


def addon(mod):
    """An enabled add-on by module name, whichever extension repository it was installed into."""
    return next((a for k, a in addons.items() if k.rsplit(".", 1)[-1] == mod), None)


missing = [m for m in os.environ.get("LAYFIGURE_TEST_ADDONS", "").split() if addon(m) is None]
if missing:
    print("LAYFIGURE TEST: not enabled:", ", ".join(missing))
bb = addon("layfigure")                 # Layfigure Import uses Layfigure's libraries unless set otherwise
if bb is not None:
    roots = bb.preferences.roots
    have = {r.path for r in roots}
    for p in libs:
        if p not in have:
            roots.add().path = p
print("LAYFIGURE TEST: profile", os.environ.get("BLENDER_USER_RESOURCES") or "(yours)", "| libraries", libs)
if os.environ.get("LAYFIGURE_SAVE_PREFS") == "1":
    bpy.ops.wm.save_userpref()
    print("LAYFIGURE TEST: preferences saved")
EOF

if [ "$install" = 1 ]; then
  LAYFIGURE_TEST_LIBRARY="$LIBRARY" LAYFIGURE_TEST_ADDONS="$ADDONS" LAYFIGURE_SAVE_PREFS=1 \
    "$BLENDER" -b --python-exit-code 1 --python "$PROFILE/setup_session.py" 2>&1 | grep -E "LAYFIGURE TEST|rror"
  echo "== installed into your Blender profile; libraries: $LIBRARY"
  exit 0
fi

mode=()
[ "$background" = 1 ] && mode=(-b)
echo "== starting Blender (profile $PROFILE, library $LIBRARY, log $PROFILE/blender.log)"
set +e
BLENDER_USER_RESOURCES="$PROFILE" LAYFIGURE_TEST_LIBRARY="$LIBRARY" LAYFIGURE_TEST_ADDONS="$ADDONS" \
  "$BLENDER" "${mode[@]}" "${open_file[@]}" --python-exit-code 1 --python "$PROFILE/setup_session.py" "${blender_args[@]}" \
  2>&1 | tee "$PROFILE/blender.log"
status=${PIPESTATUS[0]}
set -e
exit "$status"
