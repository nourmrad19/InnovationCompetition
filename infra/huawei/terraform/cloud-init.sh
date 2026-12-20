#!/bin/bash
# Runs once on the ECS at first boot: installs Docker so the API can be started with compose.
set -e
apt-get update -y
apt-get install -y docker.io docker-compose-v2 git
systemctl enable --now docker
