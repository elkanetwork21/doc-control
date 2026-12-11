FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY gateway ./gateway
COPY client ./client
COPY run.py demo.py ./

# /data/shares/DOC-CONTROL dan /data/shares/WORK-AREA adalah mount point.
# Di NAS: bind ke /volume1/DOC-CONTROL dan /volume1/WORK-AREA.
VOLUME ["/data"]

EXPOSE 8080

# Tanpa --seed: instalasi baru benar-benar kosong dan wizard /setup yang
# membuat akun ADMIN pertama. Data demo hanya untuk pengembangan lokal.
CMD ["python3", "run.py", "--data-dir", "/data", "--host", "0.0.0.0", "--port", "8080"]
