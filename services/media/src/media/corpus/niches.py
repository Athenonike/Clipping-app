"""Seed niches: YouTube search queries and Instagram hashtags per niche.

Five niches from the design doc's cold-start plan. 6 hashtags each = 30, exactly Meta's weekly limit of unique
hashtags, so the collector queries them all once a week. Edit freely; queries rotate least-recently-used.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Niche:
    key: str
    youtube_queries: tuple[str, ...]
    instagram_hashtags: tuple[str, ...]
    # Instagram business or creator accounts to read through Business Discovery (handles, no @).
    instagram_accounts: tuple[str, ...] = ()


NICHES: dict[str, Niche] = {
    n.key: n
    for n in (
        Niche(
            "ai_tools",
            (
                "ai tools",
                "chatgpt tips",
                "ai app you need",
                "ai productivity hack",
                "best ai websites",
                "ai for students",
            ),
            ("aitools", "chatgpt", "artificialintelligence", "aiapps", "techtips", "aihacks"),
        ),
        Niche(
            "consumer_apps",
            ("apps you need", "best iphone apps", "app review", "useful apps", "hidden apps", "android apps"),
            ("appsyouneed", "iphoneapps", "apprecommendation", "usefulapps", "iphonetips", "androidapps"),
        ),
        Niche(
            "productivity",
            (
                "productivity tips",
                "study tips",
                "time management",
                "notion setup",
                "morning routine",
                "focus hacks",
            ),
            ("productivity", "studytips", "timemanagement", "notion", "studygram", "productivityhacks"),
        ),
        Niche(
            "fitness",
            (
                "workout at home",
                "gym tips",
                "weight loss tips",
                "fitness motivation",
                "protein recipes",
                "calisthenics",
            ),
            (
                "fitnesstips",
                "homeworkout",
                "gymtok",
                "weightlossjourney",
                "fitnessmotivation",
                "healthyrecipes",
            ),
        ),
        Niche(
            "finance",
            (
                "money tips",
                "budgeting",
                "investing for beginners",
                "side hustle",
                "credit score tips",
                "saving money",
            ),
            ("personalfinance", "moneytips", "budgeting", "investing", "sidehustle", "financialfreedom"),
        ),
    )
}


def get_niche(key: str) -> Niche:
    if key not in NICHES:
        raise KeyError(f"unknown niche {key!r}; known: {', '.join(NICHES)}")
    return NICHES[key]
