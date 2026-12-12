# RELAY360 — Full-Stack Logistics Dashboard

Dynamic full-stack version of RELAY360 powered by Python (`http.server`), SQLite (`relay360.db`), REST JSON APIs, and cookie-based authentication + role-based authorization.

## Running Locally

```bash
python3 server.py
```

Open `http://127.0.0.1:8000` in your browser. The SQLite database (`relay360.db`) is automatically initialized and seeded on first startup.

## Demo Accounts

- **Business User:** `demo@relay360.in` / `Relay360@123`
- **Admin User:** `admin@relay360.in` / `Admin360@123`

You can also create a new business account directly from the **Create Account** tab on the login screen.

## Running Tests

```bash
python3 -m unittest test_app.py -v
```

## Architecture

- [server.py](file:///Users/mahesh/Desktop/logistic-system/server.py) — HTTP server, static file serving, session auth (`HttpOnly` cookie), RBAC & ownership enforcement, and `/api/*` REST endpoints
- [db.py](file:///Users/mahesh/Desktop/logistic-system/db.py) — SQLite schema, PBKDF2-HMAC-SHA256 password hashing, and initial seed data
- [index.html](file:///Users/mahesh/Desktop/logistic-system/index.html) — Login/Register gate and dashboard layout
- [static/app.js](file:///Users/mahesh/Desktop/logistic-system/static/app.js) — Frontend API client and dynamic DOM rendering
- [static/styles.css](file:///Users/mahesh/Desktop/logistic-system/static/styles.css) — Dashboard and auth styles
- [test_app.py](file:///Users/mahesh/Desktop/logistic-system/test_app.py) — Integration test suite covering auth, RBAC, ownership, matching, and persistence
