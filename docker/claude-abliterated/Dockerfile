# pgai-agent-kanban — Docker image Rocky10 - Claude Abliterated
#
# Flavor for running the kanban against private LLMs. Listed in
# team/config/container-images.txt, so the container tier builds it like the
# other flavors (container-build.sh --all / --image all, the cold-build lane,
# deep-verify); see docs/docker.md, "The claude-abliterated flavor". Run it with
# container-shell.sh --image-tag.

FROM docker.io/t2fn/claude-abliterated:latest-amd64

ENV LANG=C.UTF-8
ENV LC_ALL=C.UTF-8
ENV LC_CTYPE=C.UTF-8
ENV TERM=xterm-256color

# Pin the build to root explicitly. This flavor's base image is third-party
# and upstream owns its default user -- unlike the debian and rocky9 base
# images this repo builds FROM directly, a future upstream publish could
# ship a non-root default and silently break every install step below.
USER root

# The base ships /usr/bin/bash and /usr/bin/coreutils (the one binary behind
# cat, ls, true, date and the rest) as packed executables that unpack
# themselves on every start, so every shell and basic command the kanban
# runs starts several times slower than in the other flavors. Reinstall both
# packages from the distribution, then fail the build if either file still
# holds the packer's UPX! marker.
RUN dnf reinstall -y bash coreutils-single \
    && dnf clean all \
    && for packed in /usr/bin/bash /usr/bin/coreutils; do \
        if grep -q 'UPX!' "${packed}"; then \
            echo "${packed} still holds the UPX! packer marker after 'dnf reinstall bash coreutils-single' -- every shell and basic command in this image would start several times slower"; \
            exit 1; \
        fi; \
    done

# install rpms. Node comes from the nodejs:20 module stream where the base
# has module streams (Enterprise Linux 9); on a base without them
# (Enterprise Linux 10) the distribution's own nodejs package is installed.
RUN if dnf -q module list nodejs; then dnf module enable -y nodejs:20; fi \
    && dnf install -y     \
    git                   \
    glibc-langpack-en     \
    jq                    \
    ncurses               \
    ncurses-base          \
    nodejs                \
    npm                   \
    procps-ng             \
    python3.12-devel      \
    python3.12-pip        \
    tmux                  \
    tree                  \
    vim-enhanced          \
    && dnf clean all

RUN alternatives --install /usr/bin/python3 python3 /usr/bin/python3.12 1 \
    && alternatives --set python3 /usr/bin/python3.12 \
    && python3 --version

# Python packages come from the repository's own requirements files, the one
# dependency list shared with the host venv. The build context is the repo
# root; requirements-test.txt pulls in requirements.txt with "-r", resolved
# beside it, so both files are copied into the same directory.
WORKDIR /opt/requirements
COPY requirements.txt requirements-test.txt requirements-codegraph-languages.txt ./
RUN python3 -m pip install --no-cache-dir -r requirements-test.txt

# The optional code-graph language pack (C, Go, Java, JavaScript, Rust and
# TypeScript). Binary wheels only: on a platform with no wheel the build stops
# here instead of compiling every grammar. The wheel carries no grammars; each
# one is downloaded on first use, into the cache of the user that runs the
# code graph.
RUN python3 -m pip install --no-cache-dir --only-binary=:all: -r requirements-codegraph-languages.txt

# The pinned CLI versions arrive as build args with no default -- see
# docker/cli-versions.env for the single source of truth and
# team/tests/fixtures/docker_cli_pins.py for the reader that turns it into
# --build-arg flags for the build invocation. A default value here would
# recreate the unpinned-build failure mode this guard exists to close.
ARG CLAUDE_CODE_VERSION
ARG CODEX_VERSION

# Fail fast, before the npm download, when either pinned version is
# missing -- an unpinned build must never install a floating "latest"
# silently. ${VAR:?message} is POSIX shell: it prints "VAR: message" to
# stderr and exits non-zero when VAR is unset or empty.
RUN : "${CLAUDE_CODE_VERSION:?CLAUDE_CODE_VERSION build-arg is required, e.g. --build-arg CLAUDE_CODE_VERSION=2.1.296 -- refusing to install an unpinned claude-code}" \
    && : "${CODEX_VERSION:?CODEX_VERSION build-arg is required, e.g. --build-arg CODEX_VERSION=0.162.1 -- refusing to install an unpinned codex}"

# Install the pinned Claude Code and Codex packages.
RUN npm install -g \
        @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
        @openai/codex@${CODEX_VERSION} \
    && npm cache clean --force

# Smoke-check each CLI in its own layer, separate from the install above --
# npm reporting "added N packages" is not proof the launcher actually runs,
# so a broken platform binary must fail here rather than be masked by the
# install layer's success.
RUN claude --version \
    && codex --version

# Adopt-and-rename user block. The kanban launcher
# (team/scripts/container-shell.sh) bind-mounts the operator's home and the
# kanban root at matching host and container paths, so under docker the
# image's user id must equal the host user's. KANBAN_UID/KANBAN_GID default
# to 1000, as in the debian and rocky9 flavors; under docker,
# docker/build.sh passes the host user's id, and --uid N --gid N build for
# another id. --no-log-init keeps a large id from growing /var/log/lastlog
# into a huge sparse file. Whatever this
# third-party base image left at those ids on arrival, the image must end up
# owning exactly them: reconcile rather than collide. Handles all three
# arrival states and is idempotent -- rerunning this block once it has
# already resolved to kanban:kanban at the requested ids is a no-op.
ARG KANBAN_UID=1000
ARG KANBAN_GID=1000
RUN existing_group="$(getent group "${KANBAN_GID}" | cut -d: -f1)"; \
    if [ -z "${existing_group}" ]; then \
        groupadd --gid "${KANBAN_GID}" kanban; \
    elif [ "${existing_group}" != "kanban" ]; then \
        groupmod --new-name kanban "${existing_group}"; \
    fi; \
    existing_user="$(getent passwd "${KANBAN_UID}" | cut -d: -f1)"; \
    if [ -z "${existing_user}" ]; then \
        useradd --no-log-init --uid "${KANBAN_UID}" --gid "${KANBAN_GID}" --create-home --shell /bin/bash kanban; \
    elif [ "${existing_user}" != "kanban" ]; then \
        usermod --login kanban --gid "${KANBAN_GID}" --home /home/kanban --move-home "${existing_user}"; \
    fi

# Fail loud, naming the ids actually resolved, unless the account this
# block landed on owns exactly KANBAN_UID / KANBAN_GID -- the mount contract
# container-shell.sh depends on.
RUN resolved_uid="$(getent passwd kanban | cut -d: -f3)"; \
    resolved_gid="$(getent passwd kanban | cut -d: -f4)"; \
    if [ "${resolved_uid}" != "${KANBAN_UID}" ] || [ "${resolved_gid}" != "${KANBAN_GID}" ]; then \
        echo "kanban account resolved to uid=${resolved_uid:-MISSING} gid=${resolved_gid:-MISSING}, expected ${KANBAN_UID}:${KANBAN_GID} -- container-shell.sh's bind-mount contract requires exactly these ids"; \
        exit 1; \
    fi

WORKDIR /pgai_agent_kanban

RUN mkdir -p /home && chmod 0777 /home

# COPY runs as root so the file is root-owned; USER switches below so the
# non-root kanban user only needs read+exec on the entrypoint, never write.
COPY --chmod=755 docker/entrypoint.sh /entrypoint.sh
# The entrypoint's refusals speak through the shared dual-channel emitter,
# which it finds at team/scripts/lib/ under its own directory's parent; for
# /entrypoint.sh that is /, so the emitter sits at its repository path.
# The directory is made first. A directory that COPY creates on the way takes
# the --chmod mode as well, and a directory without the execute bit cannot be
# entered by the non-root kanban user.
RUN mkdir -p /team/scripts/lib
COPY --chmod=644 team/scripts/lib/error_contract.sh /team/scripts/lib/error_contract.sh
# The start-up file the entrypoint gives a shell on a terminal, which sets
# the container's prompt (kanban.cfg [docker] shell_prompt), and the INI
# reader it reads kanban.cfg with, beside the emitter.
COPY --chmod=644 team/scripts/lib/container_prompt.sh /team/scripts/lib/container_prompt.sh
COPY --chmod=644 team/scripts/lib/ini_parser.sh /team/scripts/lib/ini_parser.sh
ENTRYPOINT ["/entrypoint.sh"]

# Marks every process in the container, a shell opened by a hand-typed
# engine exec included, as running inside the kanban container; a user's
# own start-up files can test it.
ENV PGAI_KANBAN_CONTAINER=1

USER kanban

# The entrypoint sources the emitter as this user before it does anything
# else, so an unreadable copy stops every container at start. Fail the build
# instead.
RUN test -r /team/scripts/lib/error_contract.sh
# The same for the prompt's start-up file and the INI reader it sources.
RUN test -r /team/scripts/lib/container_prompt.sh \
    && test -r /team/scripts/lib/ini_parser.sh
