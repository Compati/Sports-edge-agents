FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY contracts contracts
COPY data data
COPY mcp_servers mcp_servers
COPY rag rag
COPY model model
COPY agents agents
COPY app app
COPY demo demo
RUN pip install --no-cache-dir -e ".[dev]"

COPY tests tests
EXPOSE 8501
CMD ["streamlit", "run", "app/main.py", "--server.address=0.0.0.0", "--server.headless=true"]
