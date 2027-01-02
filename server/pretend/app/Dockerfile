FROM python:3.12-slim
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore pg8000==1.31.2
COPY app.py /app.py
ARG VERSION BROKEN=
ENV VERSION=$VERSION BROKEN=$BROKEN PYTHONUNBUFFERED=1
HEALTHCHECK --interval=5s --timeout=3s --retries=3 --start-period=10s CMD ["python", "/app.py", "healthy"]
CMD ["python", "/app.py"]
