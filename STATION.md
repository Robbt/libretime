# station — integration branch (private lab, not a statement about upstream)

One branch carrying every LibreTime fix under review at once, so a real station can
run them together while each PR stays independent and reviewable upstream. Nothing
here merges anything upstream; when a PR lands on `main`, the merge commit here just
becomes a no-op-shaped ancestor.

Contents (as of 2026-12-12): `fix/ls21-webstream` (webstreams on Liquidsoap 2.1+) ·
`fix/repeat-filler-infinite-loop` · `fix/autoload-catchup-onair` · `feat/silence-watcher` ·
`fix/vagrant-bookworm` (+ VirtualBox ≥7 host-only range fix) · `feat/demo-seed` ·
`tools/pr-review` (docker review harness) · `chore/rector-typed-props` · standalone
`Vagrantfile.bookworm` + `tools/vagrant-wsl/` field notes. All merged with `--no-ff`
for provenance; zero conflicts except a Scheduler.php auto-merge.

## Run it with docker (the fast loop)

    VAGRANT=... no: just use the harness this repo now contains:
    tools/pr-review/pr up 7777        # stack at UI :12832, icecast :12833
    tools/pr-review/pr setup 7777     # fresh volumes only
    # fresh volumes: reset admin pw once —
    #   docker exec lr-pr-7777-api-1 libretime-api shell -c \
    #     "from django.contrib.auth import get_user_model as G;u=G()().get(username='admin');u.set_password('libretime');u.save()"
    #   docker restart lr-pr-7777-nginx-1   # nginx pins upstream IPs; restart after any service restart
    tools/pr-review/pr seed 7777      # the KLBI demo station
    bash tools/repro-ls21-webstream/webstream-repro.sh 7777   # green = relay audible

Keep the harness's alias ref current after new merges:

    git branch -f pr-7777 station

## Run it with Vagrant

This branch defines `bookworm` in the main Vagrantfile (and `Vagrantfile.bookworm`
stands alone). To have the VM provision THIS branch instead of upstream main, inside
the VM (or edit the provisioner line):

    git clone --branch station https://github.com/robbt/libretime.git ~/libretime-src
    cd ~/libretime-src && ./prepare && ./install --in-place ...

The VirtualBox ≥7 host-only range fix is included, so `vagrant up bookworm` works on
current VirtualBox hosts on any platform; WSL2 quirks are documented in
`tools/vagrant-wsl/`.

## CI without waiting on anyone

The repo's workflows trigger on `pull_request` — a PR **within the fork** runs the
identical gates. After pushing this branch:

    gh pr create --repo robbt/libretime --base main --head station \
      --title "station (integration — do not merge upstream)" --draft

Fork `main` can lag upstream; re-run checks after each `git merge upstream-main` here.
This gives every integration a green/red shellcheck+rector+pytest+playwright report
with zero upstream surface.

## Adding a PR to station / refreshing on upstream

    git fetch origin && git merge --no-ff pr-<n>     # or a branch name
    git merge origin/main                            # keep on top of upstream
    git branch -f pr-7777 station

## Governance intent

station is a *fork-local laboratory*: it exists to (1) de-risk each PR by proving the
combination works, (2) run my station's production needs now, (3) generate evidence —
every finding here gets filed upstream as an issue with reproduction (see
FINDINGS-backlog-experiment.md: queue-never-freezes, late webstream start, harbor
inputs starved on LS 2.1.3), not as merge pressure. Upstream PRs stay small,
independent, and reviewable at whatever pace maintainers have bandwidth for.
