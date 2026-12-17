#!/bin/sh
# Create one locked-down account per public key mounted at /etc/sftp/keys/<name>.pub, then run sshd.
set -eu

KEYS_DIR=/etc/sftp/keys
HOST_KEY=/host_keys/ssh_host_ed25519_key

[ -f "$HOST_KEY" ] || ssh-keygen -q -t ed25519 -N '' -f "$HOST_KEY"
chmod 600 "$HOST_KEY"

mkdir -p /etc/ssh/authorized /var/empty
chmod 755 /srv /srv/sftp /etc/ssh/authorized

count=0
for key in "$KEYS_DIR"/*.pub; do
    [ -e "$key" ] || continue
    name=$(basename "$key" .pub)
    # account names come from the provisioning script; refuse anything else
    case "$name" in
        ep[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
        *) echo "[sftp] skipping unexpected key file name: $name" >&2; continue ;;
    esac
    if ! id "$name" >/dev/null 2>&1; then
        adduser -D -H -s /sbin/nologin -h "/srv/sftp/$name" -G sftpusers "$name"
        # an unlocked-but-unusable password: sshd refuses key logins for locked ('!') accounts
        echo "$name:$(head -c 32 /dev/urandom | base64)" | chpasswd
    fi
    # chroot target must be root-owned and not writable by anyone else
    mkdir -p "/srv/sftp/$name"
    chown root:root "/srv/sftp/$name"
    chmod 755 "/srv/sftp/$name"
    # keys are copied root-owned so StrictModes holds regardless of how the mount presents ownership
    install -m 0644 -o root -g root "$key" "/etc/ssh/authorized/$name"
    count=$((count + 1))
done

echo "[sftp] ready: $count member account(s)"
exec /usr/sbin/sshd -D -e
