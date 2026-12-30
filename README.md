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
python3 local_server.py
```

For US streaming availability on film and series pages, set the
`TMDB_API_KEY` environment variable before starting the server. In Vercel, add
the same variable in the project's environment settings and redeploy. The key
is used server-side and is not sent to browsers. Availability data is supplied
by JustWatch through TMDB.

Open `http://localhost:8080`. Account IDs, sessions, reviews, family
profiles, and sign-in credentials are stored in `data/littlelens.sqlite3`
(override with `LITTLELENS_DB_PATH`). If that file does not exist yet and an
older database is already at `~/.local/share/littlelens/littlelens.sqlite3`,
the server keeps using the older file so existing accounts are not forgotten.
Passwords are salted scrypt hashes, not plaintext. Do not commit `data/` or
any account file to the repository: a gitignored local database is enough for
this project, and publishing it would expose account secrets. The database is
not served as a static file. The browser receives an HttpOnly session cookie,
not a password or session token in local storage.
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

The local app is `local_server.py`. Vercel runs [app.py](app.py), which serves
the site and the account API. Do not add a file named `server.py`: Vercel
treats that name as the only entrypoint and then fails the build.

The Vercel API routes use Neon/Postgres for accounts, sessions, reviews,
family profiles, and sign-in rate limits. Connect a Neon database to
the Vercel project and expose its connection string as `POSTGRES_URL` (or
`DATABASE_URL`), then redeploy. The API creates its tables automatically and
stores the same salted password hashes there, so a registered user can sign
in again after a restart. Do not rely on a text file inside the repository or
on Vercel's `/tmp`: the filesystem is temporary, is not shared across
instances, and cannot be updated by a new signup. An older credentials file
(`LITTLELENS_USERS_FILE`, or `/tmp/littlelens-users.json` on Vercel) is only
read to copy an existing hash into Postgres the first time that account signs
in. Do not use the local SQLite database for a Vercel deployment.

Local SQLite data is separate from Vercel's Postgres data. To use a local
account on Vercel, copy its user row (including the password salt and hash)
and, if they should carry over, its profile and reviews.

## Run tests

```sh
python3 -m unittest discover -s tests
```

## Generate synthetic ratings

Run `python3 generate_data.py` to create `synthetic_ratings.csv` with 10,000
synthetic user-title ratings covering every title in the app catalog. The
generator uses the catalog's current genre and learning options. Every profile
has selected preferences in all three preference fields. Columns are
pipe-delimited, and multiple preferences are separated by comma-space; the data
is synthetic rather than collected from real families.

## Get recommendations

Import `get_recommendations` from `recommender.py` and pass a child profile
containing `age`, `genres`, `content_sensitivities`, and
`learning_and_development`, plus a mapping of already-rated titles to 1–5 star
ratings. It returns up to five unrated titles, enforcing age limits and
excluding avoided sensitivity tags whenever five eligible titles are
available. The recommender uses `synthetic_ratings.csv` as its neighbor pool.
The signed-in app loads these recommendations from `/api/recommendations` on
the Discover page; local SQLite and Vercel Postgres both use the account's
selected child profile and saved star ratings.
