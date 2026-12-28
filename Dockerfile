FROM python:3.14-slim
# systemd only for systemctl, which starts and stops the llama RPC service
RUN apt-get update && apt-get install -y --no-install-recommends systemd && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --root-user-action=ignore aiohttp==3.14.5
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY compute_hub compute_hub
# not COPY --chmod: Ubuntu's docker.io builds without BuildKit
RUN chmod -R a+rX compute_hub
ENTRYPOINT ["python", "-m", "compute_hub"]
