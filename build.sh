#!/usr/bin/env bash
# Сборка «Коммандера» на NixOS-хосте.
#
# NIXPKGS_PATH — путь к дереву nixpkgs, например /nix/store/<hash>-source
# (узнать: `nix-instantiate --find-file nixpkgs` или `nix eval --raw nixpkgs#path`).
# Можно передать снаружи: NIXPKGS_PATH=/nix/store/...-source ./build.sh
set -euo pipefail

cd "$(dirname "$0")"

NIXPKGS_PATH="${NIXPKGS_PATH:-/nix/store/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx-source}"

if [ ! -d "$NIXPKGS_PATH" ]; then
  echo "NIXPKGS_PATH не существует: $NIXPKGS_PATH" >&2
  echo "Укажите путь к nixpkgs, напр.: NIXPKGS_PATH=\$(nix-instantiate --find-file nixpkgs) ./build.sh" >&2
  exit 1
fi

nix-build -I "nixpkgs=$NIXPKGS_PATH" ./commander.nix -o ./result-commander

echo "Готово: ./result-commander/bin/commander"
