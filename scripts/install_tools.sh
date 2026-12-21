#!/usr/bin/env bash
# One-time tool install for buildcast inside WSL2 Ubuntu 24.04.
# Run it yourself (it asks for your sudo password): bash scripts/install_tools.sh
# Safe to re-run: steps that are already done are skipped.
set -euo pipefail

KUBE_MINOR="v1.34"     # kubectl apt channel
KIND_VERSION="v0.29.0"

echo "== apt basics"
sudo apt-get update
sudo apt-get install -y git make curl wget unzip jq ca-certificates gnupg build-essential
sudo install -m 0755 -d /etc/apt/keyrings

echo "== GitHub CLI"
if ! command -v gh >/dev/null; then
  wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg >/dev/null
  sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    | sudo tee /etc/apt/sources.list.d/github-cli.list >/dev/null
  sudo apt-get update && sudo apt-get install -y gh
fi

echo "== Docker Engine (inside WSL, no Docker Desktop)"
if ! command -v docker >/dev/null; then
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  sudo usermod -aG docker "$USER"
  NEED_RELOGIN=1
fi

echo "== kubectl"
if ! command -v kubectl >/dev/null; then
  curl -fsSL "https://pkgs.k8s.io/core:/stable:/${KUBE_MINOR}/deb/Release.key" \
    | sudo gpg --dearmor -o /etc/apt/keyrings/kubernetes-apt-keyring.gpg
  echo "deb [signed-by=/etc/apt/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/${KUBE_MINOR}/deb/ /" \
    | sudo tee /etc/apt/sources.list.d/kubernetes.list >/dev/null
  sudo apt-get update && sudo apt-get install -y kubectl
fi

echo "== kind"
if ! command -v kind >/dev/null; then
  curl -fsSLo /tmp/kind "https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-amd64"
  sudo install -m 0755 /tmp/kind /usr/local/bin/kind
fi

echo "== helm"
if ! command -v helm >/dev/null; then
  curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
fi

echo "== uv"
if ! command -v uv >/dev/null && [ ! -x "$HOME/.local/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

echo
echo "Done. Versions:"
gh --version | head -1; docker --version; kubectl version --client 2>/dev/null | head -1
kind version; helm version --short; "$HOME/.local/bin/uv" --version 2>/dev/null || uv --version
if [ "${NEED_RELOGIN:-0}" = "1" ]; then
  echo
  echo "Docker was just installed. Close this Ubuntu window and open a new one so you can"
  echo "run docker without sudo. Then check with: docker run hello-world"
fi
