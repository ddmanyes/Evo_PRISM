# SFTP intake for lab members: key-only, chrooted, no shell, no forwarding.
# Nothing from EP (database, L3, .env, other members) is ever mounted here; each member's
# chroot contains exactly one directory, /upload = their own EP staging directory.
#
# Build (from the APFS mirror, same reason as the main image - see docker-compose.yml):
#   docker build -t evo_prism-sftp:20261013 ~/evo_prism_build/docker/sftp
# Base image pinned by digest (alpine:3.20); upgrade deliberately.
FROM alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc

RUN apk add --no-cache openssh-server shadow \
    && rm -f /etc/ssh/ssh_host_* \
    && mkdir -p /srv/sftp /etc/ssh/authorized /host_keys \
    && addgroup -S sftpusers

COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh && chmod 0644 /etc/ssh/sshd_config

EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
