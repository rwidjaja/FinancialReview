#!/usr/bin/env bash
# Copy a consistent snapshot of FinancialReview data, code and notebooks to the Jupyter host.
# Run on the Mac where the app and server/dashboard.db live ("RudyDev").
#
#   notebooks/sync_to_jupyter.sh                       # -> rwidjaja@192.168.68.51:~/jupyter/FinancialReview (default below)
#   notebooks/sync_to_jupyter.sh user@host:/path       # any other host, or a local directory
#
# Creates / refreshes on the destination:
#   <dest>/01_portfolio_review.ipynb, 02_benchmark.ipynb, 03_spending.ipynb, 04_planner.ipynb
#         ALWAYS sent. A destination notebook whose content differs is first copied to <dest>/.backups/<YYYYmmdd-HHMMSS>/
#         (so edits made on the Jupyter host are never lost); identical ones are left untouched. A legacy
#         portfolio_analysis.ipynb found there is moved into the same backup folder.
#   <dest>/fr_analysis/    analysis package (always refreshed, --delete inside that dir only)
#   <dest>/requirements.txt
#   <dest>/data/           dashboard.db, sim_portfolios.db, transactions.csv, personal.json, tax_brackets.json, rules.json,
#                          retirement_engine.json (those present), benchmarks.csv (fetched from Yahoo here, non-fatal)
#                          data/ is mirrored (--delete), so do not keep other files there. Files are chmod 600.
#
# Safe while the app is running: uses sqlite's online .backup, never copies the live file.
# Env: FR_JUPYTER_DEST (destination), FR_PYTHON (python with yfinance for fetch_benchmarks.py).
set -euo pipefail

# ubuntu-server by IP (the name doesn't resolve from RudyDev). Override with $1 or FR_JUPYTER_DEST.
DEFAULT_DEST="rwidjaja@192.168.68.51:~/jupyter/FinancialReview"
DEST="${1:-${FR_JUPYTER_DEST:-$DEFAULT_DEST}}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NB_DIR="$ROOT/notebooks"
PY="${FR_PYTHON:-/Users/rwidjaja/Development/venv/FinancialReview/bin/python}"
NOTEBOOKS=(01_portfolio_review.ipynb 02_benchmark.ipynb 03_spending.ipynb 04_planner.ipynb)
LEGACY=portfolio_analysis.ipynb
CONFIGS=(personal.json tax_brackets.json rules.json retirement_engine.json)
STAMP="$(date +%Y%m%d-%H%M%S)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/data"

# single-quote a string for a POSIX shell
q() { local s=${1//\'/\'\\\'\'}; printf "'%s'" "$s"; }

# run a shell snippet on the destination side (ssh for host:path, local sh otherwise); $DPATH is the (absolute) dest directory there
case "$DEST" in
  *:*) REMOTE="${DEST%%:*}"; DPATH="${DEST#*:}"; dest_sh() { ssh "$REMOTE" "$1"; } ;;
  *)   REMOTE="";            DPATH="$DEST";      dest_sh() { sh -c "$1"; } ;;
esac
# resolve a leading ~ or ~/ once (ssh/sh single quoting would never expand it), then use the absolute path everywhere
case "$DPATH" in
  "~"|"~/"*)
    if [[ -n "$REMOTE" ]]; then
      RHOME="$(ssh "$REMOTE" 'printf %s "$HOME"')" || { echo "ERROR: cannot resolve ~ on $REMOTE" >&2; exit 1; }
    else
      RHOME="$HOME"
    fi
    [[ -n "$RHOME" ]] || { echo "ERROR: empty home directory for ~ expansion" >&2; exit 1; }
    DPATH="$RHOME${DPATH#"~"}" ;;
esac
DPATH="${DPATH%/}"
[[ -n "$DPATH" ]] || { echo "ERROR: empty destination path" >&2; exit 1; }
QD="$(q "$DPATH")"                       # shell-quoted, for dest_sh snippets
if [[ -n "$REMOTE" ]]; then
  RTARGET="$REMOTE:$(q "$DPATH")"        # rsync over ssh: the remote shell splits the path, so quote it
  case "$DPATH" in *[!A-Za-z0-9_./+@%:,=-]*) ;; *) RTARGET="$REMOTE:$DPATH" ;; esac
else
  RTARGET="$DPATH"
fi

for nb in "${NOTEBOOKS[@]}"; do
  [[ -f "$NB_DIR/$nb" ]] || { echo "ERROR: $NB_DIR/$nb missing (run notebooks/build_notebook.py first)" >&2; exit 1; }
done

# ---- data snapshot -------------------------------------------------------------------------------------------------
for db in dashboard.db sim_portfolios.db; do
  if [[ -f "$ROOT/server/$db" ]]; then
    sqlite3 "$ROOT/server/$db" ".backup '$TMP/data/$db'"
    # standalone file: no -wal/-shm side files needed on the other host
    sqlite3 "$TMP/data/$db" "pragma journal_mode=delete;" >/dev/null
  fi
done
[[ -f "$ROOT/server/transactions.csv" ]] && cp "$ROOT/server/transactions.csv" "$TMP/data/"
for f in "${CONFIGS[@]}"; do
  [[ -f "$ROOT/server/$f" ]] && cp "$ROOT/server/$f" "$TMP/data/"
done

# benchmark prices (Yahoo is reachable from this Mac, not from the Jupyter host). Failure is not fatal.
if ! "$PY" "$NB_DIR/fetch_benchmarks.py" "$TMP/data"; then
  echo "WARN: fetch_benchmarks.py failed; the benchmark notebook keeps using the previous data/benchmarks.csv on the destination (if any)" >&2
fi

rm -f "$TMP"/data/*-shm "$TMP"/data/*-wal
chmod 600 "$TMP"/data/*

dest_sh "mkdir -p $QD/data $QD/fr_analysis"

# data/ is script-managed (drops stale files). A failed benchmark fetch must not delete the previous benchmarks.csv there.
keep=()
[[ -f "$TMP/data/benchmarks.csv" ]] || keep=(--exclude benchmarks.csv)
rsync -a --delete ${keep[@]+"${keep[@]}"} "$TMP/data/" "$RTARGET/data/"
rsync -a "$NB_DIR/requirements.txt" "$RTARGET/"
rsync -a --delete --exclude '__pycache__/' --exclude '*.pyc' "$NB_DIR/fr_analysis/" "$RTARGET/fr_analysis/"   # code is script-managed

# ---- notebooks: always send all four, back up what would be overwritten with different content ------------------------
# --checksum: only content differences count (identical files are skipped, so nothing is backed up needlessly).
# --backup-dir is given as an absolute path and created first (openrsync does not create it on the remote side).
BK="$DPATH/.backups/$STAMP"
dest_sh "mkdir -p $(q "$BK")"
dest_sh "if [ -f $QD/$LEGACY ]; then mv $QD/$LEGACY $(q "$BK")/ && echo legacy; fi" > "$TMP/legacy.txt" || true
sent=(); unchanged=()
while IFS= read -r line; do
  case "$line" in
    [\<\>]f*) sent+=("${line#* }") ;;
  esac
done < <(rsync -a -i --checksum --backup "--backup-dir=$BK" "${NOTEBOOKS[@]/#/$NB_DIR/}" "$RTARGET/")
for nb in "${NOTEBOOKS[@]}"; do
  [[ " ${sent[*]-} " == *" $nb "* ]] || unchanged+=("$nb")
done
backed="$(dest_sh "ls -1 $(q "$BK") 2>/dev/null || true")"
# tidy: drop an empty backup dir; lock the rest down (dirs 700, files 600)
dest_sh "rmdir $(q "$BK") 2>/dev/null || true; if [ -d $QD/.backups ]; then find $QD/.backups -type d -exec chmod 700 {} + ; find $QD/.backups -type f -exec chmod 600 {} + ; fi"

# ---- summary ----------------------------------------------------------------------------------------------------------
echo "Synced to $DEST  ($STAMP)"
echo "  data/            $(cd "$TMP/data" && ls | tr '\n' ' ')"
[[ -f "$TMP/data/benchmarks.csv" ]] || echo "  data/benchmarks.csv: NOT refreshed (fetch failed)"
echo "  notebooks sent:  ${sent[*]-none}"
echo "  unchanged (identical content, already there): ${unchanged[*]-none}"
if [[ -n "$backed" ]]; then
  echo "  backed up before overwrite -> .backups/$STAMP/: $(echo "$backed" | tr '\n' ' ')"
else
  echo "  backups:         none needed"
fi
[[ -s "$TMP/legacy.txt" ]] && echo "  legacy $LEGACY moved to .backups/$STAMP/"
exit 0
