# Image used for both the agent sandbox and the fake "attacker" sink.
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pytest==8.3.3
WORKDIR /workspace
CMD ["sleep", "infinity"]
