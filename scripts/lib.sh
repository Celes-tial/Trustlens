# Shared by start.sh and stop.sh. Source it; do not run it.

# load_env FILE: export the KEY=VALUE lines of FILE. They are read as plain text and never run as shell code,
# so a value containing a space, $ or & cannot break startup or run anything.
load_env() {
  local line key value
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    case "$line" in [A-Za-z_]*=*) ;; *) continue ;; esac
    key="${line%%=*}"
    value="${line#*=}"
    case "$value" in
      \"*\") value="${value#\"}"; value="${value%\"}" ;;
      \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac
    export "$key=$value"
  done < "$1"
}

# stop_ours PIDFILE [NAME]: stop the process in PIDFILE only if its command still contains NAME (default python).
# After a reboot the saved number can belong to some other program, which must not be killed.
stop_ours() {
  local pid
  [ -f "$1" ] || return 0
  pid="$(cat "$1")"
  if [[ "$pid" =~ ^[0-9]+$ ]] && ps -p "$pid" -o command= 2>/dev/null | grep -qi -- "${2:-python}"; then
    kill "$pid" 2>/dev/null
  fi
  rm -f "$1"
}
