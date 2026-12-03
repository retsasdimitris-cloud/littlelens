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
Reviews and ratings are stored in that database, attributed to the account
username, and visible to all signed-in users. Each account can update its own
review for a title without replacing another user's review.
Family profiles, saved titles, and profile preferences are kept in browser
storage under separate per-username keys, so accounts on the same device do
not share that information. This profile data does not sync across devices.

For a deployment, terminate HTTPS at the web server and set
`LITTLELENS_COOKIE_SECURE=1`. Keep the SQLite database on persistent storage
with restricted file permissions. The included server is a lightweight
single-process app server, not a production reverse proxy.

## Run tests

```sh
python3 -m unittest discover -s tests
```
