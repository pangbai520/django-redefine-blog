#!/usr/bin/env bash
# Run in a disposable container without a network or a Docker socket.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
sed -e "s|/etc/|$tmp/etc/|g" -e '/^install_blog "\$@"$/d' deploy/install.sh > "$tmp/bootstrap"
source "$tmp/bootstrap"

apt-get() { echo "apt $*"; }
dnf() { echo "dnf $*"; }
systemctl() { echo "systemctl $*"; }
curl() { echo "$4" > "${!#}"; }
mkdir -p "$tmp/etc/apt/sources.list.d" "$tmp/etc/yum.repos.d"

check_host() {
    printf 'ID=%s\nVERSION_ID=%s\nVERSION_CODENAME=bookworm\n' "$1" "$2" > "$tmp/etc/os-release"
    prepare_host > "$tmp/commands"
    grep -Fq "$3" "$tmp/commands"
    grep -Fq 'systemctl enable --now docker' "$tmp/commands"
    echo "OK $1 $2"
}

check_host ubuntu 24.04 'docker.io docker-compose-v2 docker-buildx'
check_host debian 12 'docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin'
grep -Fq 'Suites: bookworm' "$tmp/etc/apt/sources.list.d/docker.sources"
grep -Fq 'https://download.docker.com/linux/debian/gpg' "$tmp/etc/apt/keyrings/docker.asc"
for pair in 'rhel 9.5' 'centos 10' 'fedora 44'; do
    read -r distro version <<< "$pair"
    check_host "$distro" "$version" 'dnf -y install docker-ce docker-ce-cli containerd.io'
    mv "$tmp/etc/yum.repos.d/docker-ce.repo" "$tmp/$distro.repo"
    grep -Fq "https://download.docker.com/linux/$distro/docker-ce.repo" "$tmp/$distro.repo"
done

docker() { return 1; }
dpkg-query() { echo 'install ok installed'; }
echo ID=ubuntu > "$tmp/etc/os-release"
echo VERSION_ID=24.04 >> "$tmp/etc/os-release"
prepare_host > "$tmp/commands"
grep -Fq 'docker-compose-plugin docker-buildx-plugin' "$tmp/commands"
if grep -Eq 'docker.io|docker-ce |systemctl' "$tmp/commands"; then exit 1; fi
echo 'OK existing Docker CE'
