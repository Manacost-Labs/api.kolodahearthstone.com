#!/bin/bash
# The API and the scheduled one-offs use the same image. A job has no
# listener. Its exit status and deadline remain the responsibility of systemd.
set -eu

check_container_health() {
    local task="$1" url="$2" executable flag module key state
    # Inspect only the entrypoint. CLI arguments never belong in the probe log.
    if [[ -r "$task/cmdline" ]] && {
        IFS= read -r -d '' executable &&
        IFS= read -r -d '' flag &&
        IFS= read -r -d '' module
    } < "$task/cmdline" && [[ "$flag" == "-m" ]]; then
        case "${executable##*/}" in
            python|python3|python3.12)
                case "$module" in
                    app.cli|app.firestone_bg_matches|app.build_material_index)
                        [[ -r "$task/status" ]] || return 1
                        while read -r key state _; do
                            if [[ "$key" == "State:" ]]; then
                                [[ "$state" == R || "$state" == S ]] && return 0
                                return 1
                            fi
                        done < "$task/status"
                        return 1
                        ;;
                esac
                ;;
        esac
    fi

    # Unknown entrypoints use the same strict HTTP test as app.server.
    exec curl -fsS --noproxy '*' --max-time 4 --output /dev/null "$url"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    check_container_health /proc/1 "$1"
fi
