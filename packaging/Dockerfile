# ghcr.io/agentskillspro/blogus: blogus for CI systems that run containers.
#
#   docker run --rm -v "$PWD:/repo" ghcr.io/agentskillspro/blogus verify
#
# Built by the release workflow from the wheel it uploads to PyPI:
#   docker build -f packaging/Dockerfile dist/
FROM python:3.13-slim

ARG VERSION
LABEL org.opencontainers.image.title="blogus" \
      org.opencontainers.image.description="Catch prompt and agent-skill changes in CI" \
      org.opencontainers.image.source="https://github.com/agentskillspro/blogus" \
      org.opencontainers.image.url="https://blogus.agentskillspro.com" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

# git: blogus lists files with `git ls-files` and reads the remote for push.
# The mounted repo usually belongs to another user, so trust it.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'

COPY blogus-*.whl /tmp/
RUN pip install --no-cache-dir --disable-pip-version-check /tmp/blogus-*.whl \
 && rm /tmp/blogus-*.whl

ENV BLOGUS_NO_INPUT=1
WORKDIR /repo
ENTRYPOINT ["blogus"]
CMD ["status"]
