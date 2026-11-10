# CLAUDE.md

## Docker: rebuild and restart after every code change

The app runs from a Docker image that copies the code in at build time. Editing files on the host does not change the running app, so the container keeps serving old code until it is rebuilt.

After any change to code, config or data files that the image includes (`agents/`, `app/`, `contracts/`, `data/`, `mcp_servers/`, `model/`, `rag/`, `demo/`, `pyproject.toml`, `Dockerfile`, `docker-compose.yml`), always run:

```bash
docker compose up -d --build
```

Then confirm the change is inside the container, for example:

```bash
docker compose exec -T app grep -c "<a string from the change>" app/main.py
```

Tell the user to hard-refresh the browser (Ctrl+Shift+R) so Streamlit does not keep the old page.

Do not treat a file edit as finished until the container has been rebuilt and restarted.

## Tests

Run the suite with `.venv/Scripts/python.exe -m pytest -q` and lint with `.venv/Scripts/python.exe -m ruff check .`.
