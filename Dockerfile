FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY inventory ./inventory
USER 10001:10001
CMD ["sh", "-c", "python -m inventory.migrate && exec uvicorn app:app --host 0.0.0.0"]
