import unittest
from unittest.mock import patch

import recommender


class RecommenderTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [
            {"title": "Safe Action", "min_age": 5, "genres": ["Gaming, Action"],
             "learning_and_development": [], "content_sensitivities": []},
            {"title": "Safe Learning", "min_age": 5, "genres": [],
             "learning_and_development": ["Critical thinking"],
             "content_sensitivities": []},
            {"title": "Safe Both", "min_age": 5,
             "genres": ["Action / Adventure"],
             "learning_and_development": ["Critical thinking"],
             "content_sensitivities": []},
            {"title": "Safe Four", "min_age": 4, "genres": [],
             "learning_and_development": [], "content_sensitivities": []},
            {"title": "Safe Five", "min_age": 5, "genres": [],
             "learning_and_development": [], "content_sensitivities": []},
            {"title": "Safe Six", "min_age": 5, "genres": [],
             "learning_and_development": [], "content_sensitivities": []},
            {"title": "Scary Item", "min_age": 5, "genres": ["Action"],
             "learning_and_development": ["Critical thinking"],
             "content_sensitivities": ["hORROR & Scary Imagery"]},
            {"title": "Worse Item", "min_age": 5, "genres": ["Action"],
             "learning_and_development": ["Critical thinking"],
             "content_sensitivities": [
                 "Horror & Scary Imagery", "Creepy Content"
             ]},
            {"title": "Too Old", "min_age": 6, "genres": [],
             "learning_and_development": [],
             "content_sensitivities": []},
        ]
        self.profile = {
            "age": 5,
            "genres": ["action"],
            "learning_and_development": ["Critical thinking"],
            "content_sensitivities": ["HORROR & SCARY IMAGERY"],
        }
        self.neighbors = [
            {
                "age": 5,
                "genres": {"action"},
                "learning_and_development": {"critical thinking"},
                "content_sensitivities": {"horror & scary imagery"},
                "ratings": {
                    item["title"].casefold(): 3.0 for item in self.catalog
                },
            }
        ]
        self.catalog_patch = patch(
            "recommender.load_catalog", return_value=self.catalog
        )
        self.neighbor_patch = patch(
            "recommender.load_neighbors", return_value=self.neighbors
        )
        self.load_catalog_mock = self.catalog_patch.start()
        self.neighbor_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        self.addCleanup(self.neighbor_patch.stop)

    def test_strictly_excludes_items_above_child_age(self):
        recommendations = recommender.get_recommendations(self.profile, {})
        self.assertEqual(len(recommendations), 5)
        self.assertTrue(all(item["min_age"] <= self.profile["age"] for item in recommendations))
        self.assertNotIn("Too Old", {item["title"] for item in recommendations})

    def test_avoided_sensitivity_is_a_case_insensitive_hard_exclusion(self):
        recommendations = recommender.get_recommendations(self.profile, {})
        titles = {item["title"] for item in recommendations}
        self.assertNotIn("Scary Item", titles)
        self.assertNotIn("Too Old", titles)
        self.assertTrue(all(not item["sensitivity_conflicts"] for item in recommendations))

    def test_sensitivities_do_not_boost_and_fallback_minimizes_conflicts(self):
        self.catalog = [
            item for item in self.catalog
            if item["title"] not in {
                "Safe Five", "Safe Six", "Worse Item", "Too Old"
            }
        ]
        self.load_catalog_mock.return_value = self.catalog
        recommendations = recommender.get_recommendations(self.profile, {})
        self.assertEqual(len(recommendations), 5)
        self.assertEqual(
            [len(item["sensitivity_conflicts"]) for item in recommendations],
            [0, 0, 0, 0, 1],
        )
        self.assertEqual(recommendations[-1]["title"], "Scary Item")

    def test_active_ratings_refine_neighbor_similarity(self):
        user_profile = {
            "age": 8,
            "genres": {"action"},
            "learning_and_development": {"critical thinking"},
            "content_sensitivities": set(),
        }
        user_ratings = {"shared title": 5}
        matching_neighbor = {
            **user_profile,
            "ratings": {"shared title": 5},
        }
        mismatched_neighbor = {
            **user_profile,
            "ratings": {"shared title": 1},
        }
        self.assertGreater(
            recommender._similarity(
                user_profile, user_ratings, matching_neighbor
            ),
            recommender._similarity(
                user_profile, user_ratings, mismatched_neighbor
            ),
        )

    def test_matching_genres_and_learning_goals_boost_ranking(self):
        recommendations = recommender.get_recommendations(self.profile, {})
        titles = [item["title"] for item in recommendations]
        matching = {"Safe Action", "Safe Learning", "Safe Both"}
        self.assertTrue(matching.issubset(set(titles[:3])))
        action = next(item for item in recommendations if item["title"] == "Safe Action")
        learning = next(item for item in recommendations if item["title"] == "Safe Learning")
        self.assertEqual(action["matched_genres"], ["action"])
        self.assertEqual(
            learning["matched_learning_and_development"], ["critical thinking"]
        )

    def test_rating_a_recommendation_still_returns_five_other_items(self):
        first = recommender.get_recommendations(self.profile, {})
        just_rated = first[0]["title"]
        next_recommendations = recommender.get_recommendations(
            self.profile, {just_rated: 5}
        )
        self.assertEqual(len(next_recommendations), 5)
        self.assertNotIn(just_rated, {item["title"] for item in next_recommendations})


if __name__ == "__main__":
    unittest.main()
