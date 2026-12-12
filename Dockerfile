FROM python:3.11-slim

WORKDIR /app

COPY agent/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent/ .
COPY supervisord.conf /etc/supervisord.conf

# Fewer glibc malloc arenas: threaded processes (gmail_watch) otherwise hold far more RAM than they use.
ENV MALLOC_ARENA_MAX=2
CMD ["supervisord", "-c", "/etc/supervisord.conf"]
