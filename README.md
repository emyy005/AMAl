# ApexVault Capital

FastAPI investment and treasury management application.

## Local development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --reload
```

Open `http://127.0.0.1:8000`.

Configure production credentials with `APEX_SECRET_KEY`, `APEX_ADMIN_EMAIL`, and `APEX_ADMIN_PASSWORD`.
