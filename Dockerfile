FROM node:24-slim AS pages
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
RUN apt-get update \
  && apt-get install -y --no-install-recommends ffmpeg \
  && rm -rf /var/lib/apt/lists/* \
  && pip install --no-cache-dir uv \
  && useradd --uid 1000 --create-home app
WORKDIR /app
COPY backend/ backend/
RUN uv sync --locked --no-dev --project backend
COPY . .
COPY --from=pages /app/frontend/dist-entertainment frontend/dist-entertainment
# Data and keys live in two separate volumes, so a copy of the data never includes the keys.
RUN mkdir -p /app/.data /home/app/secret \
  && chown app:app /app/.data /home/app/secret \
  && chmod 700 /home/app/secret
USER app
ENV BOBAN_SECRET_ROOT=/home/app/secret PYTHONUNBUFFERED=1
EXPOSE 8899
ENTRYPOINT ["backend/.venv/bin/python", "scripts/run.py", "--in-container"]
