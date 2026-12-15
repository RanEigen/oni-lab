#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
test "$(id -u)" != 0 || { echo 'Run as your desktop user.'; exit 1; }
test -z "$(git status --porcelain --untracked-files=normal)" || {
  echo 'Use a clean checkout. No changes have been made.'; exit 1;
}
state="$HOME/.local/state/oni-lab"
units="$HOME/.config/systemd/user"
mkdir -p "$state" "$units"
ONI_BUILD_REVISION="$(git rev-parse HEAD)" nix build --impure --no-write-lock-file .#worker --out-link "$state/worker"
export GH_HOST=github.com
test "$(gh api user --jq .id)" = 153046887 || { echo 'Sign in as RanEigen with gh auth login.'; exit 1; }
if ! gh api repos/RanEigen/oni-lab-control --silent; then
  gh repo create RanEigen/oni-lab-control --private --description 'Private ONI experiment queue'
fi
"$state/worker/bin/oni-worker" --seed
if [[ ${1:-} == --seed-only ]]; then exit 0; fi
for unit in oni-lab.service oni-lab.timer; do
  target="$units/$unit"
  if [[ -e "$target" || -L "$target" ]]; then
    cmp -s "automation/$unit" "$target" || { echo "Existing unit differs: $target"; exit 1; }
  else
    install -m600 "automation/$unit" "$target"
  fi
done
systemctl --user daemon-reload
systemctl --user enable --now oni-lab.timer
systemctl --user start oni-lab.service
systemctl --user list-timers oni-lab.timer
