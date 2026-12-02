# Little Lens

## Run locally

The app and its account API use only the Python standard library:

```sh
python3 server.py
```

Open `http://localhost:8080`. Account records and sessions are stored in
`~/.local/share/littlelens/littlelens.sqlite3` (override with
`LITTLELENS_DB_PATH`). Passwords are stored as salted scrypt hashes; the
browser receives an HttpOnly session cookie, not a password or session token
in local storage. The database is outside the static app's served directory.

For a deployment, terminate HTTPS at the web server and set
`LITTLELENS_COOKIE_SECURE=1`. Keep the SQLite database on persistent storage
with restricted file permissions. The included server is a lightweight
single-process app server, not a production reverse proxy.

## Run tests

```sh
python3 -m unittest discover -s tests
```
