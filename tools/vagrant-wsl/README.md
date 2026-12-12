# LibreTime development on Windows + WSL2 with Vagrant and VirtualBox

Everything in this directory is about one narrow, recurring situation: you develop inside WSL2, Vagrant runs on Windows with the **VirtualBox** provider, and you want a LibreTime guest VM (`vagrant up bookworm`) that Vagrant can reach over SSH.

It works. It needs four specific things, each of which fails in a way that looks like a broken VM but is not. This document is the map; `fix-vagrant-link.sh` is the repair.

## The four walls, in the order you hit them

| # | Symptom | Actual cause | Fix |
|---|---------|--------------|-----|
| 1 | `vagrant up bookworm` → *"A `bookworm' VM is not defined"* | The repo Vagrantfile predates Debian 12 and defines only `focal`/`bullseye` | Use a Vagrantfile with a `bookworm` machine (see PR adding it upstream), or the standalone one below |
| 2 | *"The IP address configured for the host-only network is not within the allowed ranges. Ranges: 192.168.56.0/21"* | VirtualBox ≥ 7 restricts host-only addresses to `192.168.56.0/21` on **all** platforms unless the admin extends `vbox/networks.conf`. LibreTime's historical `192.168.10.100` predates that policy | Use an address in the allowed range (`192.168.56.100`) |
| 3 | Vagrant loops `Warning: Connection refused. Retrying...` on `127.0.0.1:2222` | The VirtualBox port forward listens on the **Windows** loopback. With WSL's default *NAT* networking, WSL's `127.0.0.1` is a different loopback, so Vagrant-on-Linux can't see its own VM | Either switch WSL to **mirrored** networking (cleanest, `.wslconfig` below), or route SSH through the WSL gateway with `fix-vagrant-link.sh` |
| 4 | `ssh vagrant@<gateway>` times out even after you allow the port in Windows Defender Firewall | WSL2 is additionally filtered by the **Hyper-V firewall**, and nothing listens on the gateway IP to begin with | `fix-vagrant-link.sh` installs a `netsh` portproxy on the gateway address, a subnet-scoped firewall rule, and restarts `iphlpsvc` |

One-line summary for the impatient: **the VM is almost certainly fine — the transport between WSL and Windows is what's failing.** Confirm before repairing anything:

```powershell
# Windows PowerShell: the guest's SSH forward really exists on Windows?
Test-NetConnection 127.0.0.1 -Port 2222 -InformationLevel Quiet   # True = VM booted fine
```

## Option A — mirrored networking (preferred, Windows 11)

Share the Windows loopback with Linux and walls 3 and 4 disappear; Vagrant's stock `127.0.0.1:2222` works and no script or firewall change is needed.

```powershell
@"
[wsl2]
networkingMode=mirrored
"@ | Out-File -Encoding ascii $HOME\.wslconfig
wsl --shutdown
```

Warning: `wsl --shutdown` stops everything in WSL, including Docker Desktop stacks (containers and volumes persist; bring them back afterwards).

## Option B — keep NAT, use the repair script

`fix-vagrant-link.sh` (this directory) is idempotent: probes, and only if the link is dead it generates an elevated PowerShell repair and verifies the result. Run it from WSL:

```bash
./fix-vagrant-link.sh            # port 2222 by default; accepts another port as $1
```

It does three things on Windows, all scoped and re-runnable:

1. `netsh interface portproxy add v4tov4 listenaddress=<gateway> listenport=2222 → 127.0.0.1:2222` (a real listener on the vEthernet interface, which is what WSL can actually reach)
2. replaces a `Vagrant WSL link *` firewall rule scoped to the current WSL subnet
3. restarts `iphlpsvc` (the service hosting portproxy) so it re-binds

**Re-run it after every `wsl --shutdown`** — WSL's NAT gateway IP drifts between sessions, so the proxy bound to last session's address silently stops working. This is the same behaviour as the long-standing WSL-to-Windows service access workaround; nothing LibreTime-specific.

Then tell Vagrant to use that route:

```bash
export VAGRANT_WSL_ENABLE_WINDOWS_ACCESS=1
export PATH="$PATH:/mnt/c/Program Files/Oracle/VirtualBox"
export VAGRANT_VAGRANTFILE=Vagrantfile.bookworm      # if using the standalone machine file
export VAGRANT_WSL_SSH_VIA_GATEWAY=1                 # sets ssh.host=<gateway>, ssh.port=2222
vagrant rsync bookworm                               # repo -> /vagrant (see note below)
vagrant provision bookworm
```

**Mirrored code (the thing you actually want) requires a DrvFs project dir.** Per the Vagrant WSL docs, synced folders only work from file systems the implementation opts into — from a WSL-native (VolFs, ext4) project dir the rsync plugin does not opt in and *silently syncs nothing* (verified: `vagrant rsync` completes with no output, `/vagrant` never appears in the guest — a bare `vagrant provision` then fails at `cd: /vagrant: No such file or directory`, which is a missing-code error, not an installer bug). Two supported shapes:

**A. Recommended — project dir on `/mnt/c` (live mount):**

```bash
git -C ~/Code/libretime worktree add /mnt/c/Code/libretime-vm main
cd /mnt/c/Code/libretime-vm
cp ~/Code/libretime/Vagrantfile.bookworm .      # auto-detects /mnt/ and uses vboxsf, no rsync
vagrant up bookworm --provider virtualbox
```

Edits in the WSL worktree appear in the guest's `/vagrant` instantly (vboxsf is a real mount, not a push); PR iteration is just `git checkout <branch> && vagrant provision bookworm`.

**B. VolFs project dir (current repo location): no mount, and it works anyway.** The default folder is explicitly `disabled` (anything else is a hard config error), and the provisioner self-bootstraps: if `/vagrant/install` is missing it git-clones the repo inside the guest. A fresh `vagrant up` from a WSL-native dir therefore completes end-to-end:

```bash
vagrant reload bookworm && vagrant provision bookworm   # clone happens automatically if absent
```

Not a mirror, but for a stock-install test it is arguably the better baseline — the guest then holds exactly what a user clones/installs, and switching to a PR branch inside the guest (`git fetch origin <branch> && git checkout …`) is one command.

## Vagrant prerequisites (Windows side)

Vagrant itself must run where the provider is. Two supported shapes:

- **Vagrant on Windows**, run from PowerShell in a Windows-side clone (boring, works: default shared folders, default SSH). Needs the MSI from vagrantup.com plus VirtualBox.
- **Vagrant inside WSL** with Windows access enabled (the env vars above), per the [official WSL notes](https://developer.hashicorp.com/vagrant/docs/other/wsl). Requires the transport fixes in this document, and note that the Hyper-V provider is *not* reachable this way — it ships only with the Windows build of Vagrant, so VirtualBox is the provider.

## Password prompt at `vagrant ssh`

Harmless: Vagrant offers its generated key, and when the connection arrives via the NAT forward from an unexpected source the guest falls back to password auth, which is `vagrant`/`vagrant` in the box. To keep the key path, copy `vagrant ssh-config bookworm` into `~/.ssh/config` for the gateway host. Mirrored networking usually avoids the fallback entirely.

## Host ports

The machine forwards 8080 (web), 8081 (api), 8000/8001/8002 (icecast + live inputs) with `auto_correct: true` — a host port already taken (Docker Desktop stacks, dev servers) makes Vagrant substitute a free one on the next `vagrant reload`. `vagrant port bookworm` prints the actual mapping; that's the URL to browse from Windows.

## Files in this directory

| File | Purpose |
|------|---------|
| `README.md` | This document |
| `fix-vagrant-link.sh` | Idempotent WSL→Windows SSH link repair (portproxy + scoped firewall + `iphlpsvc`), parameterised by port |
| `Vagrantfile.bookworm` | Standalone Debian 12 machine: VBox-legal host-only range, rsync shared folder and gateway SSH only when running under WSL, then the standard `installer/vagrant/debian.sh` + `install --in-place` provisioning |
