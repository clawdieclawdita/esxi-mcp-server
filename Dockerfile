FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home guardian
COPY server.py guardian.py *_tools.py docker-entrypoint.sh ./
USER guardian
ENTRYPOINT ["sh", "/app/docker-entrypoint.sh"]
