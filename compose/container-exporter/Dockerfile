# container-exporter - the Docker daemon's own facts about every container on
# the box, as Prometheus metrics. See exporter.py for what and why.
#
# stdlib for the exporter itself; the error reporter (errors_report.py, shared with
# the other Python services) needs the tracker's SDK. Runs as nobody; the docker socket is
# readable through the docker group the compose service adds (DOCKER_GID).

FROM python:3.12-alpine

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY --from=errors errors_report.py /app/errors_report.py
COPY exporter.py /app/exporter.py

ENV EXPORTER_PORT=9417
EXPOSE 9417

USER nobody
CMD ["python", "-u", "exporter.py"]
