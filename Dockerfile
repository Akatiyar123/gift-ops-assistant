FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1
# Dependencies first, so changing app code does not reinstall them.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
