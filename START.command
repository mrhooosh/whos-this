#!/bin/bash
# ══════════════════════════════════════════════════════════════════════════
#   Who's this?   —   by MR_hooosh
#   Double-click this file to start everything.
# ══════════════════════════════════════════════════════════════════════════
cd "$(dirname "$0")" || exit 1

PORT="${FF_PORT:-8000}"
URL="http://127.0.0.1:$PORT"

P='\033[38;5;141m'; C='\033[38;5;51m'; G='\033[38;5;77m'; Y='\033[38;5;221m'
D='\033[2m'; B='\033[1m'; R='\033[0m'

PIPLOG="${TMPDIR:-/tmp}/whos-this-install.log"

clear 2>/dev/null || true
printf "${P}${B}"
cat <<'ART'
   ●───●
  ╱  ●  ╲     Who's this?
 ●───────●
ART
printf "${R}${D}   face search that runs entirely on your machine${R}\n"
printf "${D}   by ${R}${P}${B}MR_hooosh${R}\n\n"

hold() {
  printf "\n${D}Press any key to close this window.${R}\n"
  read -r -n 1 -s
}
fail() { printf "\n${Y}✗ %s${R}\n" "$1"; hold; exit 1; }

# ── 1. Python ─────────────────────────────────────────────────────────────
# Pick the newest usable Python rather than whatever `python3` happens to be.
# macOS ships 3.9 with the Xcode command line tools, and onnxruntime 3.10+ has
# needed Python 3.10+ since version 1.20 — so defaulting to the system Python
# silently caps an M-series Mac on a years-old runtime.
PY=""
for cand in python3.13 python3.12 python3.11 python3.10 python3; do
  cmd=$(command -v "$cand" 2>/dev/null) || continue
  "$cmd" -c "import venv" >/dev/null 2>&1 || continue
  if "$cmd" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null; then
    PY="$cmd"; break
  fi
  [ -z "$PY_FALLBACK" ] && PY_FALLBACK="$cmd"
done
[ -z "$PY" ] && PY="$PY_FALLBACK"

if [ -z "$PY" ]; then
  printf "${Y}Python 3 is not installed on this Mac.${R}\n\n"
  printf "  Install it now automatically? [Y/n] "
  read -r ANSWER
  case "$ANSWER" in
    [Nn]*)
      printf "\n  Install it from ${C}https://www.python.org/downloads/${R}\n"
      printf "  then double-click this file again.\n"
      hold; exit 1 ;;
  esac

  printf "\n${C}▸${R} Installing Python — this downloads about 60 MB.\n"
  if command -v brew >/dev/null 2>&1; then
    printf "${D}  Using Homebrew…${R}\n"
    brew install python@3.12 || true
  else
    # The official installer is a .pkg, and installing it needs an admin
    # password. macOS will ask for it in a dialog; nothing is typed here.
    ARCH=$(uname -m)
    if [ "$ARCH" = "arm64" ]; then
      PKG_URL="https://www.python.org/ftp/python/3.12.8/python-3.12.8-macos11.pkg"
    else
      PKG_URL="https://www.python.org/ftp/python/3.12.8/python-3.12.8-macos11.pkg"
    fi
    PKG="/tmp/python-whos-this.pkg"
    printf "${D}  Downloading from python.org…${R}\n"
    if ! curl -fL --progress-bar "$PKG_URL" -o "$PKG"; then
      printf "\n${Y}✗ Could not download Python.${R} Check the internet connection.\n"
      hold; exit 1
    fi
    printf "${D}  Running the installer — macOS will ask for your password.${R}\n"
    sudo installer -pkg "$PKG" -target / || {
      printf "\n${Y}✗ The installer did not finish.${R}\n"
      printf "  Install it manually from ${C}https://www.python.org/downloads/${R}\n"
      hold; exit 1
    }
    rm -f "$PKG"
  fi

  # Look again now that something has been installed.
  hash -r 2>/dev/null || true
  for cand in python3.13 python3.12 python3.11 python3.10 python3; do
    cmd=$(command -v "$cand" 2>/dev/null) || continue
    "$cmd" -c "import venv" >/dev/null 2>&1 || continue
    if "$cmd" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null; then
      PY="$cmd"; break
    fi
  done
fi

if [ -z "$PY" ]; then
  printf "\n${Y}✗ Python still isn't visible to this window.${R}\n\n"
  printf "  Close this window and double-click ${B}START.command${R} again.\n"
  printf "  If it still fails, install Python from ${C}https://www.python.org/downloads/${R}\n"
  hold; exit 1
fi

PYVER=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
PYARCH=$("$PY" -c 'import platform;print(platform.machine())' 2>/dev/null)
printf "${D}  Python %s on %s  (%s)${R}\n" "${PYVER:-?}" "${PYARCH:-?}" "$PY"

if ! "$PY" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)' 2>/dev/null; then
  printf "\n${Y}✗ Python %s is too old — 3.9 or newer is needed.${R}\n\n" "$PYVER"
  printf "  Install a current Python from ${C}https://www.python.org/downloads/${R}\n"
  printf "  then double-click this file again.\n"
  hold; exit 1
fi

# 3.9 works, but it pins onnxruntime to 1.19 — worth 30 seconds to say so.
if ! "$PY" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null; then
  printf "\n${Y}!${R} This is macOS's built-in Python %s, which limits the face engine\n" "$PYVER"
  printf "  to an older version and makes indexing noticeably slower.\n"
  printf "${D}  Installing Python 3.12 from ${R}${C}https://www.python.org/downloads/${R}${D}\n"
  printf "  and deleting the .venv folder would run this at full speed.${R}\n"
  printf "${D}  Continuing anyway…${R}\n"
  sleep 3
fi
printf "\n"

# ── 2. Environment ────────────────────────────────────────────────────────
# A .venv is tied to the Mac that built it: its contents are symlinks and
# absolute paths. Copying this folder to another machine therefore brings a
# .venv full of dead links, and `python3 -m venv` then fails on the leftovers.
# So: test whether the environment actually runs, and rebuild from scratch if
# it doesn't, rather than trusting that the directory exists.
venv_works() {
  [ -x ".venv/bin/python" ] && ./.venv/bin/python -c "import sys" >/dev/null 2>&1
}

# An environment built on an old Python (macOS's built-in 3.9) is stuck on an
# older, slower face engine. If a newer Python has appeared since, offer to
# move to it -- this is a one-time rebuild of .venv, the index is untouched.
if venv_works && ! ./.venv/bin/python -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null \
   && "$PY" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)' 2>/dev/null; then
  NEWV=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')
  printf "${C}▸${R} Python ${B}%s${R} is available — the app is still on an older one.\n" "$NEWV"
  printf "  Upgrade now? It rebuilds the environment once (a few minutes). [Y/n] "
  read -r UPG
  if [ "$UPG" != "n" ] && [ "$UPG" != "N" ]; then
    rm -rf .venv
  fi
  printf "\n"
fi

if ! venv_works; then
  if [ -e ".venv" ]; then
    printf "${C}▸${R} The bundled environment was built on another Mac — rebuilding it here.\n"
    rm -rf .venv || fail "Could not remove the old .venv folder. Delete it manually and retry."
  else
    printf "${C}▸${R} First run — building the Python environment.\n"
  fi
  printf "${D}  This takes a few minutes, once. Leave the window open.${R}\n\n"

  "$PY" -m venv .venv \
    || fail "Could not create the Python environment. Try installing Python from python.org."
  venv_works || fail "The Python environment did not build correctly. Delete .venv and retry."

  ./.venv/bin/python -m pip install --upgrade pip -q 2>/dev/null
  printf "${D}  Installing dependencies (this is the slow part)…${R}\n"
  if ! ./.venv/bin/python -m pip install -r requirements.txt > "$PIPLOG" 2>&1; then
    printf "\n${Y}✗ Could not install the dependencies.${R}\n\n"
    # Say what actually went wrong. A version-resolution failure is a platform
    # limit, not a connectivity problem, and telling someone to check their
    # wifi sends them off in entirely the wrong direction.
    if grep -qE "No matching distribution|Could not find a version" "$PIPLOG"; then
      PKG=$(grep -oE "satisfies the requirement [A-Za-z0-9_.-]+" "$PIPLOG" | head -1 | awk '{print $NF}')
      printf "  No installable build of ${B}%s${R} exists for Python %s on %s.\n\n" \
             "${PKG:-one of the packages}" "${PYVER:-?}" "${PYARCH:-?}"
      printf "  This is usually an older macOS/Python combination.\n"
      printf "  Installing the current Python from ${C}https://www.python.org/downloads/${R}\n"
      printf "  and running this again normally fixes it.\n"
    elif grep -qiE "network|timed out|temporary failure|resolve|SSL" "$PIPLOG"; then
      printf "  Looks like a network problem — check the internet connection and retry.\n"
    else
      printf "  Last lines from pip:\n\n"
      tail -6 "$PIPLOG" | sed 's/^/    /'
    fi
    printf "\n${D}  Full log: %s${R}\n" "$PIPLOG"
    hold; exit 1
  fi
  printf "${G}✓${R} Environment ready.\n\n"
fi

# Confirm the libraries load. If this folder lives in iCloud Drive, macOS may
# have evicted them to the cloud, and the first import stalls while they come
# back down — so say that instead of appearing to hang.
printf "${C}▸${R} Checking the environment"
( ./.venv/bin/python -c "import numpy, cv2, onnxruntime, insightface, fastapi" >/dev/null 2>&1 ) &
CHECK=$!
SPIN=0
while kill -0 $CHECK 2>/dev/null; do
  SPIN=$((SPIN+1)); printf "."
  [ $SPIN -eq 12 ] && printf "\n${D}  (still loading — if this folder is in iCloud Drive, macOS may be\n   re-downloading files. It will continue on its own.)${R}\n  "
  sleep 1
done
if ! wait $CHECK; then
  printf "\n${C}▸${R} Some libraries are missing — reinstalling.\n"
  ./.venv/bin/python -m pip install -q -r requirements.txt \
    || fail "Could not install the dependencies. Check your internet connection."
fi
printf " ${G}ready${R}\n"

# ── 3. Index sanity ───────────────────────────────────────────────────────
# An index copied from another Mac points at folders that don't exist here.
# Nothing is deleted automatically — the photos might just be on an external
# drive that isn't plugged in — but the person should know why it looks empty.
if [ -f "data/index.db" ]; then
  MISSING=$(./.venv/bin/python - <<'PY' 2>/dev/null
import sqlite3, pathlib
try:
    c = sqlite3.connect("data/index.db")
    rows = [r[0] for r in c.execute("SELECT DISTINCT folder FROM photos LIMIT 40")]
    c.close()
    gone = [f for f in rows if not pathlib.Path(f).is_dir()]
    print(len(gone) if rows and len(gone) == len(rows) else 0)
except Exception:
    print(0)
PY
)
  if [ "${MISSING:-0}" != "0" ]; then
    printf "\n${Y}!${R} The bundled index points at photo folders that aren't on this Mac.\n"
    printf "${D}  Open the ${R}Library${D} tab and index your own folder — it only takes a few minutes.${R}\n"
  fi
fi

# ── 4. Free the port if a previous run is still holding it ────────────────
if lsof -ti :"$PORT" >/dev/null 2>&1; then
  printf "${C}▸${R} Stopping the previous session on port $PORT\n"
  lsof -ti :"$PORT" | xargs kill -9 2>/dev/null
  sleep 1
fi

# ── 5. Start ──────────────────────────────────────────────────────────────
printf "${C}▸${R} Starting${D} (first launch downloads the face models, ~280 MB, once)${R}\n\n"

(
  for _ in $(seq 1 300); do
    if curl -s "$URL/api/stats" >/dev/null 2>&1; then
      printf "${G}✓${R} ${B}Open at ${P}%s${R}\n" "$URL"
      printf "${D}  Keep this window open while you use the app.\n"
      printf "  Press ${R}${B}Ctrl+C${R}${D} here to stop it.${R}\n\n"
      open "$URL"
      exit 0
    fi
    sleep 1
  done
) &

trap 'printf "\n${D}Who'\''s this? stopped.${R}\n"; exit 0' INT TERM
exec ./.venv/bin/python -m uvicorn facefinder.server:app \
     --host 127.0.0.1 --port "$PORT" --log-level warning
