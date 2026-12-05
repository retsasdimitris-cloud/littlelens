# Little Lens

Little Lens is a family guide for exploring films, series, games, books, and
creators. Search or browse titles to see age guidance, ratings, and content
notes, then use child profiles to tailor recommendations to your family.
Guidance is a starting point to support your own choices, not a substitute for
checking a title yourself.

## First-time use

1. Open Little Lens and choose **Sign up**. Create a username, enter your email,
   and choose a password of at least 12 characters. Use **Show** if you want to
   check the password as you type.
2. Set up a child profile when prompted. Enter the child's name and age
   (required; ages 2–18), then optionally choose genres, content sensitivities,
   and learning preferences. Save the profile to finish setup. You can add or
   edit profiles later from **My profile**.
3. Use **Discover** to search for a title or browse the available categories.
   Open a result to review its age guidance and content notes before deciding
   whether it fits your family.
4. Save titles with the heart button to find them later under **Saved**.
   Select a child profile to personalize recommendations for that child.

## Run locally

The app and its account API use only the Python standard library:

```sh
python3 server.py
```

For US streaming availability on film and series pages, set the
`TMDB_API_KEY` environment variable before starting the server. In Vercel, add
the same variable in the project's environment settings and redeploy. The key
is used server-side and is not sent to browsers. Availability data is supplied
by JustWatch through TMDB.

Open `http://localhost:8080`. Account records and sessions are stored in
`~/.local/share/littlelens/littlelens.sqlite3` (override with
`LITTLELENS_DB_PATH`). Passwords are stored as salted scrypt hashes; the
browser receives an HttpOnly session cookie, not a password or session token
in local storage. The database is outside the static app's served directory.
Reviews and ratings are stored in that database, attributed to the account
username, and visible to all signed-in users. Each account can update its own
review for a title without replacing another user's review. Family profiles,
saved titles, profile preferences, and the active child profile are stored
with the account in the database. Existing browser-stored profile data is
migrated to the account database the first time that account signs in after
this update.

For a deployment, terminate HTTPS at the web server and set
`LITTLELENS_COOKIE_SECURE=1`. Keep the SQLite database on persistent storage
with restricted file permissions. The included server is a lightweight
single-process app server, not a production reverse proxy.

## Deploying on Vercel

The Vercel API routes use Neon/Postgres for persistent accounts, sessions,
reviews, family profiles, and sign-in rate limits. Connect a Neon database to
the Vercel project and expose its connection string as `POSTGRES_URL` (or
`DATABASE_URL`), then redeploy. The API creates its tables automatically.
Without that database environment variable, account endpoints return a JSON
service error and cannot persist accounts. Do not use the local SQLite
database for a Vercel deployment: serverless filesystems are temporary and
are not shared across instances.

Local SQLite accounts are separate from the Vercel database. An account can
only be used on Vercel if it was created in that database or was explicitly
migrated into it.

## Run tests

```sh
python3 -m unittest discover -s tests
```
