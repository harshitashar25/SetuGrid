# SetuGrid live stack image. One image, four roles (see live/launcher.py): api | telemetry | worker | all.
# The telemetry role is a SIMULATOR standing in for pilot-phase DT meters; nothing here talks to real hardware or a DISCOM.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 MPLBACKEND=Agg
# One maths thread per process: on a small shared host, extra threads spin and multiply the CPU time start-up needs.
ENV OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY setugrid ./setugrid
COPY live ./live
COPY dashboard ./dashboard
COPY data ./data
COPY out/evaluation.json out/replay.json out/ac_validation.json out/mv_ledger_demo_30kwh.jsonl ./out/
COPY results.json ./
RUN useradd -r -u 10001 app && chown -R app /app
USER app
ENV ROLE=all PORT=8000
EXPOSE 8000
CMD ["python", "-m", "live.launcher"]
