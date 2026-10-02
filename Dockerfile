FROM python:3.14-slim

WORKDIR /app
COPY backend /app
RUN pip install --no-cache-dir .

EXPOSE 8000
CMD ["python", "-m", "sourceroot.api.serve"]
