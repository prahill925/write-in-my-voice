FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py store.py lookup.py prompts.py private_words.py stats.py ./
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app
ENV PORT=8080 DB_PATH=/data/voice.db PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "app.py"]
