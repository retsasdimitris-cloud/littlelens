import csv
import json
import random
import re
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent
OUTPUT_PATH = ROOT / "synthetic_ratings.csv"
ROW_COUNT = 10_000
PROFILE_COUNT = 600
RANDOM_SEED = 20261229

COLUMNS = [
    "Parent account username",
    "Child's name",
    "Age",
    "Genres to prioritize",
    "Content Sensitivities",
    "Learning and Development",
    "Content Title",
    "Rating",
]

SENSITIVITIES = {
    "Physical Violence & Combat": r"\b(action violence|physical violence|violence|violent|martial arts|boxing|military|war)\b",
    "Fantasy & Supernatural Combat": r"\b(fantasy (combat|action|battles?|violence)|mythical violence|supernatural combat)\b",
    "Animated & Cartoon Violence": r"\b(cartoon (combat|action|violence)|animated violence)\b",
    "Horror & Scary Imagery": r"\b(horror|scary (imagery|scenes)|frightening|nightmares?)\b",
    "Creepy Content": r"\b(creepy|eerie|unsettling imagery)\b",
    "Intense Peril & Danger": r"\b(intense peril|high-stakes danger|life-threatening|dangerous situations|serious threat)\b",
    "Mild Peril & Danger": r"\b(mild peril|peril|suspense|danger|threat|chase|crash|accident)\b",
    "Animal & Wildlife Encounters": r"\b(animal peril|wildlife encounters|wild animals|predators?|dangerous animals?)\b",
    "Ocean & Underwater Danger": r"\b(ocean peril|underwater danger|ocean predators?|sharks?)\b",
    "Survival Situations": r"\b(survival (themes|situations)|survival|stranded|wilderness)\b",
    "Bullying": r"\b(bullying|bullied|bully)\b",
    "Difficult themes": r"\b(difficult themes|emotionally complex|grief|abandonment|identity crisis|mental health|death|divorce)\b",
    "Family separation": r"\b(family separation|emotional separation|separated from|separation|kidnapped|kidnap)\b",
    "Loss": r"\b(loss|grief|death|dying|bereavement)\b",
    "Anxiety": r"\b(anxiety|anxious|panic|insecurity)\b",
    "Family pressure": r"\b(family pressure|parental pressure|family expectations)\b",
    "Sacrifice": r"\b(sacrifice|self-sacrifice)\b",
    "Online features": r"\b(online features|online functionality|internet features)\b",
    "Online interactions": r"\b(online interactions?|interacts? with others online)\b",
    "Online chat": r"\b(online chat|voice chat|text chat)\b",
    "Online play": r"\b(online play|multiplayer online)\b",
    "Competition": r"\b(competition|competitive|contest|racing|championship|tournament)\b",
    "Physical stunts": r"\b(physical stunts|trick shots|stunts|dangerous tricks)\b",
    "Mild language": r"\b(mild language|profanity|swearing|mild insults)\b",
    "Sponsored segments": r"\b(sponsored segments?|brand partnerships|product promotion|sponsored content|high-value prizes)\b",
    "Varies by upload": r"\b(varies by upload|content can change between uploads|tone and topics can change)\b",
}

FIRST_NAMES = [
    "Alex", "Amelia", "Anna", "Chloe", "Daniel", "Dimitris", "Eleni", "Ella",
    "Elena", "Emily", "Eva", "George", "Hannah", "Isabella", "James", "Jonas",
    "Katerina", "Lena", "Leo", "Lucas", "Maria", "Maya", "Michael", "Nikos",
    "Olivia", "Peter", "Rachel", "Sarah", "Sofia", "Theo", "Thomas", "Zoe",
    "Aaron", "Ava", "David", "Irene", "Julia", "Luca", "Mila", "Noah",
    "Sophie", "Andreas", "Emma", "Grace", "Liam", "Mia", "Nathan", "Stella",
]
LAST_NAMES = [
    "Adams", "Anderson", "Baker", "Brown", "Campbell", "Clark", "Collins",
    "Davis", "Edwards", "Evans", "Garcia", "Green", "Hall", "Harris",
    "Hernandez", "Hill", "Johnson", "Jones", "Lewis", "Martin", "Miller",
    "Mitchell", "Moore", "Nelson", "Papadopoulos", "Papadopoulou", "Parker",
    "Roberts", "Robinson", "Scott", "Smith", "Taylor", "Thomas", "Thompson",
    "Walker", "White", "Williams", "Wilson", "Wright", "Young", "Andrews",
    "Bennett", "Carter", "Cooper", "Ellis", "Foster", "Morgan", "Turner",
]
CHILD_NAMES = [
    "Sofia", "Leo", "Maya", "Lucas", "Chloe", "Nikos", "Elena", "Ava",
    "Theo", "Mila", "Alex", "Eleni", "Noah", "Zoe", "Luca", "Iris",
    "Oliver", "Amelia", "Dimitris", "Emma", "Mia", "Peter", "Nina", "Ethan",
]


def load_json(filename):
    with (ROOT / filename).open(encoding="utf-8") as source:
        return json.load(source)


def load_curated_titles():
    source = (ROOT / "app.js").read_text(encoding="utf-8")
    start = source.index("const curatedTitles = [")
    end = source.index("\n];", start)
    entries = []
    for line in source[start:end].splitlines()[1:]:
        if not line.strip():
            continue
        entry = {}
        for field in ("title", "type", "maker"):
            match = re.search(rf'\b{field}: ("(?:\\.|[^"])*")', line)
            if not match:
                raise ValueError(f"Could not read curated catalog field {field}.")
            entry[field] = json.loads(match.group(1))
        age = re.search(r"\bage: (null|\d+)", line)
        tags = re.search(r"\btags: (\[.*?\])", line)
        if not age or not tags:
            raise ValueError("Could not read curated catalog age or tags.")
        entry["age"] = json.loads(age.group(1))
        entry["tags"] = json.loads(tags.group(1))
        entries.append(entry)
    if not entries:
        raise ValueError("No curated catalog entries were read from app.js.")
    return entries


def load_js_regex_options(source, name):
    start = source.index(f"const {name} = {{")
    end = source.index("\n};", start)
    options = {}
    for line in source[start:end].splitlines()[1:]:
        match = re.fullmatch(r'\s*"([^"]+)": /(.*)/i,?\s*', line)
        if match:
            options[match.group(1)] = re.compile(match.group(2), re.IGNORECASE)
    if not options:
        raise ValueError(f"No {name} options were read from app.js.")
    return options


def load_catalog():
    app_source = (ROOT / "app.js").read_text(encoding="utf-8")
    catalog = {}
    for item in load_curated_titles():
        catalog[(item["type"], item["title"])] = dict(item)
    for item in load_json("catalog-review.json"):
        catalog.setdefault((item["type"], item["title"]), dict(item))

    content = load_json("title-content.json")
    guidance = {
        (item["type"], item["title"]): item
        for item in load_json("title-age-guidance.json")
    }
    estimates = {
        (item["type"], item["title"]): item
        for item in load_json("title-age-estimates.json")
    }
    pegi = {item["title"]: item["pegiRating"] for item in load_json("pegi-ratings.json")}

    by_title = {}
    for key, original in catalog.items():
        item = {**original, **content.get(f"{key[0]}:{key[1]}", {})}
        if key in guidance:
            item["age"] = guidance[key]["age"]
        if key in estimates:
            item["age"] = estimates[key]["age"]
        if item.get("age") is None and key[0] == "game":
            item["age"] = pegi.get(key[1])

        title = item["title"]
        combined = by_title.setdefault(title, {
            "title": title,
            "genre_texts": [],
            "learning_texts": [],
            "sensitivity_texts": [],
            "ages": [],
        })
        genres = item.get("genres", "")
        tags = item.get("tags", [])
        description = item.get("description", "")
        combined["genre_texts"].append(
            f"{genres} {title} {item['type']} {item.get('maker', '')} {' '.join(tags)}"
        )
        combined["learning_texts"].append(f"{genres} {description} {' '.join(tags)}")
        combined["sensitivity_texts"].append(f"{title} {genres} {description} {' '.join(tags)}")
        if isinstance(item.get("age"), int):
            combined["ages"].append(item["age"])

    if not by_title:
        raise ValueError("The app catalog is empty.")
    return by_title, load_js_regex_options(app_source, "genreOptions"), load_js_regex_options(app_source, "learningGoalOptions")


def make_profiles(rng, genre_names, learning_names):
    usernames = [
        f"{first.lower()}.{last.lower()}"
        for first in FIRST_NAMES
        for last in LAST_NAMES
        if len(first) + len(last) + 1 <= 32
    ]
    if len(usernames) < PROFILE_COUNT:
        raise ValueError("Not enough unique realistic usernames for synthetic profiles.")
    profiles = []
    for username in rng.sample(usernames, PROFILE_COUNT):
        profiles.append({
            "username": username,
            "child_name": rng.choice(CHILD_NAMES),
            "age": rng.randint(3, 16),
            "genres": rng.sample(genre_names, rng.randint(1, 3)),
            "sensitivities": rng.sample(list(SENSITIVITIES), rng.randint(1, 3)),
            "learning": rng.sample(learning_names, rng.randint(1, 3)),
        })
    return profiles


def make_rating_rows(catalog, genre_options, learning_options, rng):
    titles = sorted(catalog.values(), key=lambda item: item["title"].casefold())
    profiles = make_profiles(rng, list(genre_options), list(learning_options))
    rows = []
    selected_pairs = set()

    def add_rating(profile_index, title_index):
        profile = profiles[profile_index]
        item = titles[title_index]
        genres = profile["genres"]
        learning = profile["learning"]
        sensitivities = profile["sensitivities"]
        genre_texts = item["genre_texts"]
        learning_texts = item["learning_texts"]
        sensitivity_text = " ".join(item["sensitivity_texts"])

        genre_matches = sum(
            any(pattern.search(text) for text in genre_texts)
            for genre, pattern in genre_options.items()
            if genre in genres
        )
        learning_matches = sum(
            any(pattern.search(text) for text in learning_texts)
            for goal, pattern in learning_options.items()
            if goal in learning
        )
        conflicts = sum(
            bool(re.search(SENSITIVITIES[theme], sensitivity_text, re.IGNORECASE))
            for theme in sensitivities
        )
        age_gap = max(item["ages"] or [profile["age"]]) - profile["age"]
        age_penalty = {
            1: 0.15,
            2: 0.35,
            3: 0.7,
        }.get(age_gap, 1.1 if 4 <= age_gap <= 6 else 1.6 if age_gap > 6 else 0)
        fit_score = (
            0.9 * genre_matches
            + 0.65 * learning_matches
            - 1.5 * conflicts
            - age_penalty
            + rng.gauss(0, 0.65)
        )
        rows.append({
            "profile": profile,
            "title": item["title"],
            "fit_score": fit_score,
        })

    for title_index in range(len(titles)):
        profile_index = title_index % len(profiles)
        selected_pairs.add((profile_index, title_index))
        add_rating(profile_index, title_index)

    while len(rows) < ROW_COUNT:
        profile_index = rng.randrange(len(profiles))
        title_index = rng.randrange(len(titles))
        pair = (profile_index, title_index)
        if pair in selected_pairs:
            continue
        selected_pairs.add(pair)
        add_rating(profile_index, title_index)

    # Quantile calibration keeps the requested balance while fit signals determine
    # which user-title pairs receive each rating.
    rows.sort(key=lambda row: row["fit_score"])
    rating_cutoffs = (
        (1_000, 1),
        (2_500, 2),
        (6_000, 3),
        (8_700, 4),
        (10_000, 5),
    )
    for index, row in enumerate(rows):
        row["rating"] = next(rating for cutoff, rating in rating_cutoffs if index < cutoff)
    rng.shuffle(rows)
    return rows


def write_dataset(rows):
    with OUTPUT_PATH.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=COLUMNS, delimiter="|")
        writer.writeheader()
        for row in rows:
            profile = row["profile"]
            writer.writerow({
                "Parent account username": profile["username"],
                "Child's name": profile["child_name"],
                "Age": profile["age"],
                "Genres to prioritize": ", ".join(profile["genres"]),
                "Content Sensitivities": ", ".join(profile["sensitivities"]),
                "Learning and Development": ", ".join(profile["learning"]),
                "Content Title": row["title"],
                "Rating": row["rating"],
            })


def main():
    rng = random.Random(RANDOM_SEED)
    catalog, genre_options, learning_options = load_catalog()
    if len(catalog) > ROW_COUNT:
        raise ValueError("The row count must be at least the number of catalog titles.")
    rows = make_rating_rows(catalog, genre_options, learning_options, rng)
    if len(rows) != ROW_COUNT or {row["title"] for row in rows} != set(catalog):
        raise ValueError("Generated rows do not cover the complete catalog.")

    write_dataset(rows)
    ratings = Counter(row["rating"] for row in rows)
    print(f"Wrote {len(rows):,} ratings for {len(catalog):,} distinct catalog titles to {OUTPUT_PATH.name}.")
    print("Rating distribution: " + ", ".join(f"{stars}★ {ratings[stars]:,}" for stars in range(1, 6)))


if __name__ == "__main__":
    main()
