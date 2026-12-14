#!/usr/bin/env bash
# Browser and OS dependencies must be available before creating the offline namespace.
set -euo pipefail
cd "$(dirname "$0")"
test -f ../dist/link/itch/client.js
test -f ../dist/report/config.js
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
OUTSIDE_NS=$(readlink /proc/self/ns/net)
scratch=$(mktemp -d)
child=
cleanup() {
    if [[ -n $child ]]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi
    rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
export HOME="$scratch" XDG_CONFIG_HOME="$scratch/config" XDG_DATA_HOME="$scratch/share"
export XDG_CACHE_HOME="$scratch/cache" XDG_RUNTIME_DIR="$scratch/runtime" GSETTINGS_BACKEND=memory
export SSL_CERT_FILE="$scratch/ca.pem"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy DEBUG PWDEBUG NODE_DEBUG
unset DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
mkdir -m 700 "$XDG_RUNTIME_DIR"
umask 077

# Never add the CA to the host. Both the NSS store and trust bundle are temporary.
(
    cd "$scratch"
    openssl req -x509 -newkey rsa:2048 -noenc -days 1 -subj /CN=Offline-only-CA \
        -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign -keyout ca.key -out ca.pem 2>/dev/null
    openssl req -newkey rsa:2048 -noenc -subj /CN=couchmix.gg -keyout server.key -out site.csr 2>/dev/null
    openssl x509 -req -in site.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 1 -out site.pem \
        -extfile <(echo 'subjectAltName=DNS:couchmix.gg,DNS:itch.io,DNS:api.itch.io,DNS:report.example,DNS:ingest.example')
    for dir in "$HOME/.pki/nssdb" "$XDG_DATA_HOME/pki/nssdb"; do
        mkdir -p "$dir"
        certutil -N --empty-password -d "sql:$dir"
        certutil -A -d "sql:$dir" -n test-ca -t 'C,,' -i ca.pem
    done
    cat >hosts <<'EOF'
127.0.0.1 localhost report.example ingest.example
93.184.216.34 couchmix.gg
93.184.216.35 itch.io
93.184.216.36 api.itch.io
EOF
    sed 's/^hosts:.*/hosts: files/' /etc/nsswitch.conf >nsswitch.conf
    grep -qx 'hosts: files' nsswitch.conf
)
# Probe the entire setup. Hosted Ubuntu can allow unshare while restricting
# a mount or network operation. Only CI may retry setup with sudo.
# shellcheck disable=SC2016  # Expand variables inside the isolated shell.
setup=(--net --mount --pid --fork --kill-child --mount-proc bash -euc '
    umask 077
    export OUTSIDE_NS="$1" HOME="$2" SSL_CERT_FILE="$2/ca.pem" GSETTINGS_BACKEND=memory
    test "$(readlink /proc/self/ns/net)" != "$OUTSIDE_NS"
    mount --make-rprivate /
    mount --bind "$HOME/hosts" /etc/hosts
    mount --bind "$HOME/nsswitch.conf" /etc/nsswitch.conf
    mount --bind "$SSL_CERT_FILE" /etc/ssl/certs/ca-certificates.crt
    ip link set lo up
    ip addr add 192.168.1.111/32 dev lo
    # Locally routed addresses simulate separate phone, TV and public origins.
    for addr in 192.168.1.10 93.184.216.34 93.184.216.35 93.184.216.36; do
        ip route add local "$addr/32" dev lo src 192.168.1.111
    done
    test -z "$(ip route show default)"
    if [[ -n ${SUDO_UID:-} ]]; then
        echo 443 >/proc/sys/net/ipv4/ip_unprivileged_port_start
        export USER="$SUDO_USER" LOGNAME="$SUDO_USER" XDG_CONFIG_HOME="$HOME/config" XDG_DATA_HOME="$HOME/share"
        export XDG_CACHE_HOME="$HOME/cache" XDG_RUNTIME_DIR="$HOME/runtime" PLAYWRIGHT_BROWSERS_PATH="$4"
        exec setpriv --reuid "$SUDO_UID" --regid "$SUDO_GID" --clear-groups /usr/bin/env PATH="$3" "${@:5}"
    fi
    exec "${@:5}"
' isolated "$OUTSIDE_NS" "$HOME" "$PATH" "$PLAYWRIGHT_BROWSERS_PATH")
isolate=(unshare --user --map-root-user)
if [[ ${GITHUB_ACTIONS:-} == true ]] && ! "${isolate[@]}" "${setup[@]}" true 2>/dev/null; then
    isolate=(sudo -n unshare)
fi
"${isolate[@]}" "${setup[@]}" bash -ec 'node pairing.cjs; exec node report.cjs' &
child=$!
wait "$child"
child=
