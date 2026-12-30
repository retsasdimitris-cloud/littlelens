import csv
import math
from functools import lru_cache
from pathlib import Path

import generate_data


ROOT = Path(__file__).resolve().parent
SYNTHETIC_RATINGS_PATH = ROOT / "synthetic_ratings.csv"
NEIGHBOR_COUNT = 5


class RecommendationProfileError(ValueError):
    pass


def _as_rating(value):
    rating = float(value)
    if not math.isfinite(rating) or not 1 <= rating <= 5:
        raise ValueError("Ratings must be between 1 and 5 stars.")
    return rating


def _as_tags(value):
    if value is None:
        return set()
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        values = value
    else:
        values = [value]
    return {
        normalized
        for item in values
        if (normalized := " ".join(str(item).casefold().split()))
    }


def _tags_match(left, right):
    return left == right or left in right or right in left


def _matching_tags(profile_tags, item_tags):
    return sorted({
        profile_tag
        for profile_tag in profile_tags
        if any(_tags_match(profile_tag, item_tag) for item_tag in item_tags)
    })


def _profile_tags(profile, key):
    aliases = {
        "genres": ("genres", "genres_to_prioritize"),
        "content_sensitivities": (
            "content_sensitivities",
            "sensitivities",
            "avoid",
        ),
        "learning_and_development": (
            "learning_and_development",
            "learningDevelopment",
            "learning",
        ),
    }
    for name in aliases[key]:
        if name in profile:
            return _as_tags(profile[name])
    return set()


def _item_tags(item, key):
    aliases = {
        "genres": ("genres",),
        "content_sensitivities": ("content_sensitivities", "contentSensitivities"),
        "learning_and_development": (
            "learning_and_development",
            "learningDevelopment",
            "learning",
        ),
    }
    for name in aliases[key]:
        if name in item:
            return _as_tags(item[name])
    return set()


@lru_cache(maxsize=1)
def load_catalog():
    catalog, _, _ = generate_data.load_catalog()
    content_by_title = {}
    for key, content in generate_data.load_json("title-content.json").items():
        _, title = key.split(":", 1)
        metadata = content_by_title.setdefault(title.casefold(), {
            "genres": set(),
            "learning_and_development": set(),
            "content_sensitivities": set(),
        })
        metadata["genres"].update(_as_tags(content.get("genres")))
        metadata["learning_and_development"].update(
            _item_tags(content, "learning_and_development")
        )
        metadata["content_sensitivities"].update(
            _item_tags(content, "content_sensitivities")
        )

    items = []
    for title, source in catalog.items():
        metadata = content_by_title.get(title.casefold(), {})
        ages = source.get("ages") or []
        items.append({
            "title": title,
            "min_age": max(ages) if ages else None,
            **{
                field: sorted(metadata.get(field, set()))
                for field in (
                    "genres",
                    "learning_and_development",
                    "content_sensitivities",
                )
            },
        })
    return items


def load_neighbors(path=SYNTHETIC_RATINGS_PATH):
    profiles = {}
    with Path(path).open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source, delimiter="|")
        required = {
            "Parent account username",
            "Age",
            "Genres to prioritize",
            "Content Sensitivities",
            "Learning and Development",
            "Content Title",
            "Rating",
        }
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError(
                "Synthetic ratings are missing required columns: "
                + ", ".join(sorted(missing))
            )
        for row in reader:
            username = row["Parent account username"]
            profile = profiles.setdefault(username, {
                "age": int(row["Age"]),
                "genres": _as_tags(row["Genres to prioritize"]),
                "content_sensitivities": _as_tags(row["Content Sensitivities"]),
                "learning_and_development": _as_tags(
                    row["Learning and Development"]
                ),
                "ratings": {},
            })
            profile["ratings"][row["Content Title"].casefold()] = _as_rating(
                row["Rating"]
            )
    return list(profiles.values())


def _rating_map(user_ratings):
    if user_ratings is None:
        return {}
    if isinstance(user_ratings, dict):
        return {
            str(title).casefold(): _as_rating(rating)
            for title, rating in user_ratings.items()
            if rating is not None
        }
    ratings = {}
    for row in user_ratings:
        title = row.get("title", row.get("Content Title"))
        rating = row.get("rating", row.get("Rating"))
        if title is not None and rating is not None:
            ratings[str(title).casefold()] = _as_rating(rating)
    return ratings


def _age_similarity(left, right):
    return max(0.0, 1.0 - abs(left - right) / 18.0)


def _jaccard_similarity(left, right):
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _similarity(user_profile, user_ratings, neighbor):
    components = (
        (0.20, _age_similarity(user_profile["age"], neighbor["age"])),
        (0.25, _jaccard_similarity(user_profile["genres"], neighbor["genres"])),
        (
            0.25,
            _jaccard_similarity(
                user_profile["learning_and_development"],
                neighbor["learning_and_development"],
            ),
        ),
        (
            0.10,
            _jaccard_similarity(
                user_profile["content_sensitivities"],
                neighbor["content_sensitivities"],
            ),
        ),
    )
    weighted_total = sum(weight * score for weight, score in components)
    total_weight = sum(weight for weight, _ in components)

    if user_ratings:
        overlaps = [
            (user_rating, neighbor["ratings"][title])
            for title, user_rating in user_ratings.items()
            if title in neighbor["ratings"]
        ]
        if overlaps:
            rating_similarity = 1.0 - sum(
                abs(user_rating - neighbor_rating)
                for user_rating, neighbor_rating in overlaps
            ) / (4.0 * len(overlaps))
            weighted_total += 0.20 * rating_similarity
            total_weight += 0.20

    return weighted_total / total_weight if total_weight else 0.0


def _predicted_rating(title, neighbors):
    weighted_sum = 0.0
    similarity_sum = 0.0
    observed = []
    for similarity, neighbor in neighbors:
        rating = neighbor["ratings"].get(title.casefold())
        if rating is None:
            continue
        weighted_sum += similarity * rating
        similarity_sum += similarity
        observed.append(rating)
    if similarity_sum:
        return weighted_sum / similarity_sum
    return sum(observed) / len(observed) if observed else 3.0


def get_recommendations(user_profile, user_ratings, top_n=5, catalog=None):
    """Return unrated, age-eligible catalog items ranked for a child profile."""
    try:
        age = int(user_profile["age"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("user_profile must include a valid age.") from error
    if age < 0:
        raise ValueError("user_profile age must not be negative.")
    if top_n < 0:
        raise ValueError("top_n must not be negative.")
    if top_n == 0:
        return []

    profile = {
        "age": age,
        "genres": _profile_tags(user_profile, "genres"),
        "content_sensitivities": _profile_tags(
            user_profile, "content_sensitivities"
        ),
        "learning_and_development": _profile_tags(
            user_profile, "learning_and_development"
        ),
    }
    ratings = _rating_map(user_ratings)
    neighbors = sorted(
        (
            (_similarity(profile, ratings, neighbor), neighbor)
            for neighbor in load_neighbors()
        ),
        key=lambda pair: pair[0],
        reverse=True,
    )[:NEIGHBOR_COUNT]

    strict_candidates = []
    fallback_candidates = []
    recommendation_catalog = load_catalog() if catalog is None else catalog
    for item in recommendation_catalog:
        title = str(item.get("title", ""))
        if not title or title.casefold() in ratings:
            continue
        item_age = item.get("min_age", item.get("age"))
        if item_age is not None:
            try:
                item_age = int(item_age)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"Catalog item {title!r} has an invalid minimum age."
                ) from error
        if item_age is not None and item_age > age:
            continue

        matched_genres = _matching_tags(
            profile["genres"], _item_tags(item, "genres")
        )
        matched_learning = _matching_tags(
            profile["learning_and_development"],
            _item_tags(item, "learning_and_development"),
        )
        avoided = profile["content_sensitivities"]
        item_sensitivities = _item_tags(item, "content_sensitivities")
        conflicts = _matching_tags(avoided, item_sensitivities)
        predicted = _predicted_rating(title, neighbors)
        # A single profile-tag match outweighs the entire 1-5 predicted-rating span.
        ranking_score = predicted + 5.0 * (
            bool(matched_genres) + bool(matched_learning)
        )
        recommendation = {
            **item,
            "predicted_rating": predicted,
            "match_score": round(
                100 * (neighbors[0][0] if neighbors else 0.0)
            ),
            "matched_genres": matched_genres,
            "matched_learning_and_development": matched_learning,
            "sensitivity_conflicts": conflicts,
            "ranking_score": ranking_score,
        }
        if conflicts:
            fallback_candidates.append(recommendation)
        else:
            strict_candidates.append(recommendation)

    strict_candidates.sort(
        key=lambda item: (item["ranking_score"], item["predicted_rating"]),
        reverse=True,
    )
    if len(strict_candidates) >= top_n:
        return strict_candidates[:top_n]

    fallback_candidates.sort(
        key=lambda item: (
            len(item["sensitivity_conflicts"]),
            -item["ranking_score"],
            -item["predicted_rating"],
        )
    )
    return (
        strict_candidates + fallback_candidates[:top_n - len(strict_candidates)]
    )


def get_profile_recommendations(
    profile_data, user_ratings, top_n=5, active_profile_id=None
):
    if (
        not isinstance(profile_data, dict)
        or profile_data.get("profileSetupComplete") is not True
    ):
        raise RecommendationProfileError("Complete a child profile to get recommendations.")
    profiles = profile_data.get("profiles")
    selected_profile_id = (
        profile_data.get("activeProfile")
        if active_profile_id is None
        else active_profile_id
    )
    if not isinstance(profiles, list) or not isinstance(selected_profile_id, str):
        raise RecommendationProfileError("Complete a child profile to get recommendations.")
    child_profile = next(
        (
            profile for profile in profiles
            if isinstance(profile, dict) and profile.get("id") == selected_profile_id
        ),
        None,
    )
    if child_profile is None:
        raise RecommendationProfileError("Select a child profile to get recommendations.")
    try:
        age = int(child_profile["age"])
    except (KeyError, TypeError, ValueError) as error:
        raise RecommendationProfileError(
            "The selected child profile needs a valid age."
        ) from error
    if not 2 <= age <= 18:
        raise RecommendationProfileError("The selected child profile needs a valid age.")
    user_profile = {
        "age": age,
        "genres": child_profile.get("genres", []),
        "learning_and_development": child_profile.get(
            "learning_and_development",
            child_profile.get("learning", []),
        ),
        "content_sensitivities": child_profile.get(
            "content_sensitivities",
            child_profile.get("avoid", []),
        ),
    }
    return get_recommendations(
        user_profile,
        user_ratings,
        top_n=top_n,
        catalog=load_catalog(),
    )
