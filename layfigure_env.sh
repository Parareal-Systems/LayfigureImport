# Shared settings for the Layfigure test scripts (sourced by test_session.sh; not run on its own).
#
# Per-machine values go in ~/.config/layfigure/env as KEY=VALUE lines; the environment wins:
#   LAYFIGURE_LIBRARY   ':'-separated content libraries (default: ~/LayfigureLibrary)
#   LAYFIGURE_PROJECTS  folder holding the add-on projects (default: the folder holding this repository)
#
# Provides LAYFIGURE_PROJECTS, layfigure_library_roots and layfigure_addon_zips.

_layfigure_here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

# The config file: only keys the environment does not already set.
if [ -f "${XDG_CONFIG_HOME:-$HOME/.config}/layfigure/env" ]; then
  while IFS='=' read -r _k _v; do
    case "$_k" in ''|\#*) continue ;; esac
    _k="${_k//[[:space:]]/}"
    [[ "$_k" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    _v="${_v%\"}"; _v="${_v#\"}"; _v="${_v/#\~/$HOME}"
    [ -n "${!_k+x}" ] || export "$_k=$_v"
  done <"${XDG_CONFIG_HOME:-$HOME/.config}/layfigure/env"
fi

# The projects sit side by side: the folder holding this repository.
LAYFIGURE_PROJECTS="${LAYFIGURE_PROJECTS:-$(dirname "$(git -C "$_layfigure_here" rev-parse --show-toplevel 2>/dev/null || echo "$_layfigure_here")")}"

# The libraries, ':'-separated: LAYFIGURE_LIBRARY, else ~/LayfigureLibrary. Each one is followed by its
# sub-libraries (child folders with a layfigure_library.json, like a dependencies/ folder).
layfigure_library_roots() {
  local roots=() r sub
  IFS=: read -r -a roots <<<"${LAYFIGURE_LIBRARY:-$HOME/LayfigureLibrary}"
  local out=()
  for r in "${roots[@]}"; do
    [ -n "$r" ] || continue
    r="$(readlink -f "$r" 2>/dev/null || echo "$r")"
    out+=("$r")
    for sub in "$r"/*/layfigure_library.json; do
      [ -f "$sub" ] && out+=("$(dirname "$sub")")
    done
  done
  (IFS=:; echo "${out[*]}")
}

# layfigure_addon_zips <build: 1|0>
# Every project in LAYFIGURE_PROJECTS with build*.sh scripts and a blender_manifest.toml; with 1, each script is
# run (--no-launch) first. Sets LAYFIGURE_ZIPS (newest zip per add-on, Layfigure first, since others need it)
# and LAYFIGURE_ADDONS (their ids).
layfigure_addon_zips() {
  local build="${1:-1}" proj script manifest id zip
  LAYFIGURE_ZIPS=() LAYFIGURE_ADDONS=()
  local found=()
  for proj in "$LAYFIGURE_PROJECTS"/*/; do
    proj="${proj%/}"
    compgen -G "$proj/build*.sh" >/dev/null || continue
    compgen -G "$proj/*/blender_manifest.toml" >/dev/null || continue
    if [ "$build" = 1 ]; then
      for script in "$proj"/build*.sh; do
        echo "== building $(basename "$proj")/$(basename "$script")"
        (cd "$proj" && "$script" --no-launch) >"${TMPDIR:-/tmp}/layfigure-build.log" 2>&1 || {
          cat "${TMPDIR:-/tmp}/layfigure-build.log" >&2
          echo "build failed: $script" >&2
          return 1
        }
      done
    fi
    for manifest in "$proj"/*/blender_manifest.toml; do
      id="$(sed -n 's/^id *= *"\(.*\)"/\1/p' "$manifest")"
      [ -n "$id" ] || continue
      zip="$(ls -t "$proj/dist/$id"-*.zip 2>/dev/null | head -1 || true)"
      if [ -z "$zip" ]; then
        echo "no zip for $id in $proj/dist (run without --no-build)" >&2
        return 1
      fi
      if [ "$id" = layfigure ]; then
        found=("$id=$zip" "${found[@]}")
      else
        found+=("$id=$zip")
      fi
    done
  done
  [ "${#found[@]}" -gt 0 ] || { echo "no add-on projects found in $LAYFIGURE_PROJECTS" >&2; return 1; }
  local f
  for f in "${found[@]}"; do
    LAYFIGURE_ADDONS+=("${f%%=*}")
    LAYFIGURE_ZIPS+=("${f#*=}")
  done
  echo "== add-ons: ${LAYFIGURE_ADDONS[*]}"
}
