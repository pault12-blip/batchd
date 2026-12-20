#!/usr/bin/env bash
# batchcurl.sh - post a batch file to batchd with curl and print progress as parts arrive.
#
#   batchcurl.sh [-e ENGINE_URL] [-r RAW_FILE] BATCH_FILE
#
#   -e  engine address (default $BATCHD_URL or http://127.0.0.1:8080/)
#   -r  also save the raw multipart response to RAW_FILE
#
# BATCH_FILE is the multipart body: it starts with the first "--boundary" line.
# Prints one line per finished request, in the order they finish:
#     0.05s  fastone       200 OK
# Exit status: 0 batch completed, 1 engine rejected it or the stream broke off.
set -u

engine="${BATCHD_URL:-http://127.0.0.1:8080/}"
raw=""
while getopts "e:r:" opt; do
  case "$opt" in
    e) engine="$OPTARG" ;;
    r) raw="$OPTARG" ;;
    *) echo "usage: $0 [-e ENGINE_URL] [-r RAW_FILE] BATCH_FILE" >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
file="${1:-}"
if [ -z "$file" ] || [ ! -r "$file" ]; then
  echo "usage: $0 [-e ENGINE_URL] [-r RAW_FILE] BATCH_FILE" >&2
  exit 2
fi

boundary="$(grep -m1 '^--[^ ]' "$file" | tr -d '\r' | sed 's/^--//')"
if [ -z "$boundary" ]; then
  echo "no --boundary line found in $file" >&2
  exit 2
fi

headers="$(mktemp)"
trap 'rm -f "$headers"' EXIT
start="$(date +%s.%N)"
parts=0
finished=0
stray=""
rb=""        # the engine's boundary for this response, taken from its first boundary line
state=0      # 0 between parts, 1 in a part's own headers, 2 in the HTTP message, 3 after its status line
name=""

while IFS= read -r line; do
  line="${line%$'\r'}"

  # the response boundary is the first line starting with "--" before any part
  if [ -z "$rb" ] && [ "$parts" = 0 ] && [ "$state" = 0 ] && [[ "$line" == --* ]]; then
    rb="${line#--}"
  fi
  if [ -n "$rb" ] && [ "$line" = "--$rb--" ]; then
    finished=1
    state=0
    continue
  fi
  if [ -n "$rb" ] && [ "$line" = "--$rb" ]; then
    state=1
    name=""
    continue
  fi

  case "$state" in
    1)
      if [ -z "$line" ]; then
        state=2
      elif [[ "$line" == In-Reply-To:* ]]; then
        name="${line#In-Reply-To:}"
        name="${name# }"
      fi
      ;;
    2)
      if [ -n "$name" ] && [[ "$line" == HTTP/* ]]; then
        now="$(date +%s.%N)"
        elapsed="$(awk -v a="$now" -v b="$start" 'BEGIN { printf "%.2f", a - b }')"
        printf '%6ss  %-14s %s\n' "$elapsed" "$name" "${line#* }"
        parts=$((parts + 1))
        state=3
      fi
      ;;
    3)
      : # body of the upstream response, not needed for progress
      ;;
    *)
      if [ "$parts" = 0 ] && [ -n "$line" ]; then
        stray="$stray$line "
      fi
      ;;
  esac
done < <(
  curl -sN -D "$headers" --data-binary @"$file" \
    -H "Content-Type: multipart/batch; boundary=$boundary" "$engine" \
  | if [ -n "$raw" ]; then tee "$raw"; else cat; fi
)

code="$(head -1 "$headers" 2>/dev/null | awk '{print $2}')"
if [ "$parts" = 0 ] && [ "$finished" = 0 ]; then
  echo "engine error (HTTP ${code:-none}): ${stray:-no response}" >&2
  exit 1
fi
if [ "$finished" = 0 ]; then
  echo "stream ended early: $parts parts, no closing boundary" >&2
  exit 1
fi
total="$(awk -v a="$(date +%s.%N)" -v b="$start" 'BEGIN { printf "%.2f", a - b }')"
echo "all done: $parts parts in ${total}s"

