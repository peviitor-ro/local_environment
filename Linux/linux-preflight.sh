#!/bin/bash
# Sourced helpers; no changes to the host on import.
valid_local_user() { [[ "$1" =~ ^[A-Za-z0-9._-]+$ ]]; }
validate_password() {
  local password="$1" special='!@#$%^&*_-[]()' i
  # env loader trims surrounding whitespace; do not silently change a password.
  [[ -n "$password" && "$password" != *$'\r'* && "$password" != *$'\n'* && "$password" != [[:space:]]* && "$password" != *[[:space:]] ]] || return 1
  [[ ${#password} -ge 15 ]] && return 0
  [[ "$password" =~ [a-z] && "$password" =~ [A-Z] && "$password" =~ [0-9] ]] || return 1
  for ((i=0;i<${#special};i++)); do
    [[ "$password" == *"${special:i:1}"* ]] && return 0
  done
  return 1
}
require_local_docker() {
  [[ -z ${DOCKER_HOST:-} && -z ${DOCKER_CONTEXT:-} ]] || { echo 'Unset DOCKER_HOST/DOCKER_CONTEXT first.' >&2; return 1; }
  local endpoint
  endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)") || return 1
  case "$endpoint" in unix:///var/run/docker.sock|unix:///run/docker.sock) ;; *) echo 'Use a local rootful Linux Docker engine, not a remote/rootless engine.' >&2; return 1;; esac
  docker info >/dev/null || { echo 'Docker not accessible; start Docker and check your user permissions. Do not run installer with sudo.' >&2; return 1; }
}
choose_apache_image() {
  case "$1" in x86_64|amd64) printf '%s\n' alexstefan1702/php-apache;; aarch64|arm64) printf '%s\n' alexstefan1702/php-apache-arm;; *) echo "Unsupported architecture: $1" >&2; return 1;; esac
}
validate_target() {
  local target="$1" home="$2" repository="$3"
  [[ -n "$home" && "$home" == /* && "$home" != / && "$target" == "$home/peviitor" && ! -L "$target" && "$repository" != "$target" && "$repository" != "$target/"* ]] || { echo 'Unsafe installation target or repository inside target.' >&2; return 1; }
  if [[ -e "$target" && ! -d "$target" ]]; then echo 'Target is not a directory.' >&2; return 1; fi
}
linux_preflight() {
  [[ $(uname -s) == Linux && $EUID -ne 0 ]] || { echo 'Run on Linux as your normal user, not root.' >&2; return 1; }
  local cmd
  for cmd in git curl unzip python3 docker sudo; do
    command -v "$cmd" >/dev/null || { echo "Missing $cmd; see README.md for dependencies." >&2; return 1; }
  done
  python3 -c 'import sys; assert sys.version_info >= (3,9), "Python 3.9+ required"' || return 1
  require_local_docker || return 1
  APACHE_IMAGE=$(choose_apache_image "$(docker info --format '{{.Architecture}}')") || return 1
  TARGET_DIR="$HOME/peviitor"
  validate_target "$TARGET_DIR" "$HOME" "$dir" || return 1
  export TARGET_DIR APACHE_IMAGE
  printf 'Linux Apache image: %s\n' "$APACHE_IMAGE"
}
remove_local_tree() {
  validate_target "$1" "$HOME" "$dir" || return 1
  if [[ -d "$1" ]]; then
    # Solr's bind-mounted data can be owned by UID 8983 on Linux.
    sudo rm -rf -- "$1"
  fi
}
