FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .
# Needs GARMIN_PERSONAL_API_KEY at runtime (or pass --demo for sample data).
ENTRYPOINT ["garmin-athlete-mcp"]
