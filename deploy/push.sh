#!/usr/bin/env bash
# Copies the code to the server and (re)starts the stack. Run from Git Bash on your laptop:
#
#   bash deploy/push.sh <server-ip> [ssh-user] [ssh-key]
#
# ssh-user defaults to azureuser (Azure's default); use ubuntu on most other clouds.
# Sends files git tracks or would track (your working copies), so .env, simmmer.db,
# voice clips and other git-ignored files never leave the laptop.
set -euo pipefail
cd "$(dirname "$0")/.."

IP="${1:?usage: bash deploy/push.sh <server-ip> [ssh-user] [ssh-key]}"
USER_NAME="${2:-azureuser}"
KEY="${3:-$HOME/.ssh/simmmer_server}"
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "$USER_NAME@$IP")

git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf - | "${SSH[@]}" 'mkdir -p ~/simmmer && tar -xf - -C ~/simmmer'
"${SSH[@]}" "cd ~/simmmer && bash deploy/server-setup.sh $IP"
