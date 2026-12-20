FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psycopg2-binary redis huaweicloudsdksmn
COPY dataset ./dataset
COPY ai ./ai
COPY agents ./agents
COPY middleware ./middleware
COPY frontend ./frontend
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/api/health')"
CMD ["uvicorn", "middleware.app:app", "--host", "0.0.0.0", "--port", "8000"]
