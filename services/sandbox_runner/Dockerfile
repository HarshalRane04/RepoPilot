# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git nodejs npm \
    && rm -rf /var/lib/apt/lists/*

COPY apps/api/requirements.txt /opt/repopilot/api-requirements.txt
COPY apps/api/tests/requirements.txt /opt/repopilot/test-requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    sed '/^-e[[:space:]]/d' /opt/repopilot/api-requirements.txt > /tmp/api-requirements.txt \
    && pip install -r /tmp/api-requirements.txt -r /opt/repopilot/test-requirements.txt "ruff==0.17.8" "mypy>=2,<3" "setuptools>=69" wheel \
    && rm /tmp/api-requirements.txt

# A policy change should not reinstall the entire Python toolchain.
COPY packages/shared_contracts /opt/repopilot/packages/shared_contracts
COPY packages/policy_engine /opt/repopilot/packages/policy_engine
RUN pip install --no-cache-dir --no-deps --no-build-isolation \
    /opt/repopilot/packages/shared_contracts /opt/repopilot/packages/policy_engine && pip check
# The checkout may have been created with umask 077. The non-root runner
# must be able to read its entry point without being able to change it.
COPY --chmod=0444 services/sandbox_runner/server.py /opt/repopilot/server.py

RUN useradd --create-home --uid 10001 sandbox \
    && mkdir -p /workspace /tmp/repopilot-agent-workspaces /run/repopilot-sandbox \
    && chown -R sandbox:sandbox /workspace /tmp/repopilot-agent-workspaces /run/repopilot-sandbox

USER sandbox
WORKDIR /workspace

HEALTHCHECK --interval=5s --timeout=3s --retries=10 CMD ["python", "/opt/repopilot/server.py", "--healthcheck"]
CMD ["python", "/opt/repopilot/server.py"]
