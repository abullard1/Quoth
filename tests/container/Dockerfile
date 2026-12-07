# `make test` builds this, pipes the working tree in and runs run.sh, sharing nothing
# with the desktop session.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
# packages.txt, shared with CI: GI typelibs, python3-gi-cairo for GTK's draw functions,
# Xvfb, fonts-inter for the tabular tests and pycairo's build needs. The rest is what a
# GitHub runner already has.
COPY packages.txt /tmp/
RUN apt-get update \
 && xargs -a /tmp/packages.txt apt-get install -y --no-install-recommends \
      build-essential python3-dev dbus git jq ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
# The uv cache is a mounted volume, which uv cannot hardlink from.
ENV UV_LINK_MODE=copy
WORKDIR /work
CMD tar -x && exec tests/container/run.sh
