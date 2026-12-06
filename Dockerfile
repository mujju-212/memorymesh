FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MEMORYMESH_DB=/data/hub.db
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir -e . "uvicorn>=0.28" fastapi \
 && useradd -m mm && mkdir /data && chown mm /data
USER mm
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import socket;socket.create_connection(('127.0.0.1',8765),3)"
CMD ["memorymesh", "hub", "--host", "0.0.0.0", "--port", "8765"]
