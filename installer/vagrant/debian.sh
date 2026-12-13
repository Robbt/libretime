#!/usr/bin/env bash

# Setup apt-cacher-ng proxy
# Ubuntu >=24.04 ships deb822 sources and has no /etc/apt/sources.list
[ -f /etc/apt/sources.list ] && sed --in-place 's|http://deb\.debian\.org|http://cdn-fastly.deb.debian.org|g' /etc/apt/sources.list
true
DEBIAN_FRONTEND=noninteractive apt-get update --allow-releaseinfo-change
DEBIAN_FRONTEND=noninteractive apt-get -y -qq install auto-apt-proxy

# Install utils
DEBIAN_FRONTEND=noninteractive apt-get -y -qq install vim python3-venv
