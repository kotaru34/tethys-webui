FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg
RUN pip install --no-cache-dir numpy==2.2.6 pandas==2.2.3 scipy==1.15.3 matplotlib==3.10.3 pillow==11.3.0 openpyxl==3.1.5 sympy==1.14.0
COPY worker.py tethys_code_protocol.py /opt/tethys/
RUN chmod 0444 /opt/tethys/worker.py
USER 65532:65532
WORKDIR /workspace
ENTRYPOINT ["python", "-u", "/opt/tethys/worker.py"]
