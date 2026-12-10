FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser
STOPSIGNAL SIGTERM
# Процес запускається напряму (PID 1) і сам обробляє SIGTERM — коректно зупиняє polling.
CMD ["python", "-m", "bot.main"]
