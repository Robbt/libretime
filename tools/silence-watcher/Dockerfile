FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY watcher.py /usr/local/lib/watcher.py
ENTRYPOINT ["python3", "/usr/local/lib/watcher.py"]
