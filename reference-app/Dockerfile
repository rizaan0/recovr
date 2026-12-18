FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY refapp ./refapp
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "refapp"]
