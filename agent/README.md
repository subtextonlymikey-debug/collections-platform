# Windows agent

Python 3.11+ process that runs on a Windows machine (not in Docker). In P1 it is only a
skeleton: it loads validated configuration, logs JSON, reports errors to Sentry and probes
the backend `/health`. Real behaviour arrives in later tasks.

## Run it (PowerShell)

```powershell
cd agent
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

# Settings come from environment variables (see "Windows agent" in the root .env.example)
$env:AGENT_API_URL = "http://localhost/api"
$env:AGENT_ENVIRONMENT = "local"

python -m windows_agent --once    # one probe, exit code 0 if the backend answered
python -m windows_agent           # keep running
```

## Develop

```powershell
ruff check .
pytest
```
