FROM python:3.12-slim
WORKDIR /srv/swarm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY deploy/relay/requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY benchmarks/relay.py benchmarks/remote.py benchmarks/relay_server.py benchmarks/lan_worker.html ./benchmarks/
COPY packages/worker-runtime/worker.mjs packages/worker-runtime/calibration.mjs ./packages/worker-runtime/
COPY packages/compute-kernels/mandelbrot.mjs packages/compute-kernels/monte-carlo.mjs packages/compute-kernels/convolution.mjs packages/compute-kernels/webgpu.mjs ./packages/compute-kernels/
USER 10001:10001
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD ["python","-c","from urllib.request import urlopen; urlopen('http://127.0.0.1:8090/healthz', timeout=3).close()"]
CMD ["python","-m","benchmarks.relay_server"]
