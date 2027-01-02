#!/usr/bin/env bash
# Run from a checkout or pipe this file to Bash on a Linux server.
set -euo pipefail
export LANGUAGE=en

# Inside a function, Bash can report "main" for a script read from stdin.
script=${BASH_SOURCE[0]:-}

die() {
    echo "$*" >&2
    exit 1
}

# Use the distribution's Docker packages on Ubuntu and Docker's signed
# repository on Debian and RPM-based systems. Never replace an existing engine.
docker_repo() {
    local url="https://download.docker.com/linux/$ID" file
    if [[ $ID == debian ]]; then
        file=/etc/apt/sources.list.d/docker.sources
        if grep -qs 'download.docker.com/linux/debian' /etc/apt/sources.list /etc/apt/sources.list.d/*; then
            return
        fi
        [[ ! -e $file ]] || die "Check the existing Docker repository in $file."
        install -d -m 0755 /etc/apt/keyrings
        local key=/etc/apt/keyrings/docker.asc
        if [[ ! -s $key ]]; then
            curl -fsSL --retry 3 "$url/gpg" -o "$key.tmp"
            chmod 0644 "$key.tmp"
            mv "$key.tmp" "$key"
        fi
        printf 'Types: deb\nURIs: %s\nSuites: %s\nComponents: stable\nSigned-By: %s\n' \
            "$url" "$VERSION_CODENAME" "$key" > "$file"
        apt-get update
    else
        file=/etc/yum.repos.d/docker-ce.repo
        if [[ ! -e $file ]]; then
            curl -fsSL --retry 3 "$url/docker-ce.repo" -o "$file.tmp"
            mv "$file.tmp" "$file"
        fi
    fi
}

prepare_host() {
    local ID=unknown VERSION_ID= packages=() plugins=() engine=() iproute=iproute2
    local compose=docker-compose-plugin buildx=docker-buildx-plugin
    if [[ -r /etc/os-release ]]; then . /etc/os-release; fi
    case "$ID" in
        rhel|centos|fedora) iproute=iproute ;;
        ubuntu)
            if ! dpkg-query -W -f='${Status}' docker-ce-cli 2>/dev/null | grep -q 'install ok installed'; then
                compose=docker-compose-v2
                buildx=docker-buildx
            fi ;;
    esac
    if [[ -z $script ]]; then command -v git >/dev/null || packages+=(git ca-certificates); fi
    command -v ss >/dev/null || packages+=("$iproute")
    command -v python3 >/dev/null || packages+=(python3)
    command -v curl >/dev/null || packages+=(curl ca-certificates)
    if ! command -v docker >/dev/null; then
        if [[ $ID == ubuntu && $compose == docker-compose-v2 ]]; then
            engine=(docker.io)
        else
            engine=(docker-ce docker-ce-cli containerd.io)
        fi
    fi
    docker compose version >/dev/null 2>&1 || plugins+=("$compose")
    docker buildx version >/dev/null 2>&1 || plugins+=("$buildx")
    if (( !(${#packages[@]} + ${#engine[@]} + ${#plugins[@]}) )); then return; fi

    [[ $EUID == 0 ]] || die "Missing: ${packages[*]} ${engine[*]} ${plugins[*]}. Run the installer with sudo."
    case "$ID:${VERSION_ID%%.*}" in
        ubuntu:22|ubuntu:24|ubuntu:26|debian:12|debian:13)
            apt-get update
            if (( ${#packages[@]} )); then apt-get install -y --no-remove "${packages[@]}"; fi
            if [[ $ID == debian && ${#engine[@]} != 0 ]]; then docker_repo; fi
            if (( ${#engine[@]} + ${#plugins[@]} )); then
                apt-get install -y --no-remove "${engine[@]}" "${plugins[@]}"
            fi ;;
        rhel:9|rhel:10|centos:9|centos:10|fedora:*)
            if (( ${#packages[@]} )); then dnf -y install "${packages[@]}"; fi
            if (( ${#engine[@]} )); then docker_repo; fi
            if (( ${#engine[@]} + ${#plugins[@]} )); then
                dnf -y install "${engine[@]}" "${plugins[@]}"
            fi ;;
        *) die "Install Docker Engine with Compose v2 and Buildx, Python 3, curl, Git and ss, then rerun this command." ;;
    esac
    if (( ${#engine[@]} )); then systemctl enable --now docker; fi
}

install_blog() {
    local remote=https://github.com/pangbai520/django-redefine-blog.git dir=/srv/django-redefine-blog
    if [[ -n $script ]]; then
        cd "$(dirname "$script")/.."
    else
        exec </dev/tty
    fi
    prepare_host
    if [[ -z $script ]]; then
        if [[ ! -e $dir ]]; then
            git clone --depth 1 "$remote" "$dir"
        elif [[ $(git -C "$dir" remote get-url origin 2>/dev/null) != "$remote" ]]; then
            die "$dir already exists. Run bash deploy/install.sh from the blog checkout."
        fi
        cd "$dir"
    fi

    echo "Blog directory: $PWD"
    docker compose version
    docker buildx version
    if ! docker info >/dev/null 2>&1; then
        if [[ $EUID == 0 && -z ${DOCKER_HOST:-} && $(docker context show) == default ]] &&
                command -v systemctl >/dev/null && ! systemctl is-active --quiet docker; then
            systemctl start docker
        fi
        docker info >/dev/null || die "Cannot reach Docker. Check the service and your permissions."
    fi
    exec python3 deploy/install.py "$@"
}

install_blog "$@"
