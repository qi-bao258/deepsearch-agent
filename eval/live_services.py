"""Opt-in, billable provider checks. No credentials or raw responses in output."""

import json
import time
from urllib.parse import urlsplit

from dotenv import load_dotenv

from app.agent.llm import get_model
from app.knowledge.local_kb import EmbeddingClient
from app.tools.db_tools import execute_sql_query
from app.tools.tavily_tool import internet_search


def model():
    result = get_model().invoke("只输出数字。上月100单，本月120单，环比增长百分之几？")
    return result.text.strip().rstrip("%％") == "20", result.usage_metadata


def embedding():
    vectors = EmbeddingClient().embed(["药品销售额", "药品销售收入", "天气预报"])
    scores = vectors @ vectors[0]
    return bool(scores[1] > scores[2]), {"dimension": int(vectors.shape[1])}


def mysql():
    result = execute_sql_query.invoke(
        {"query": "SELECT COUNT(*) AS total FROM sales_records"}
    )
    count = result.strip().splitlines()[-1].strip()
    return count.isdigit(), {"nonempty": count.isdigit() and int(count) > 0}


def tavily():
    response = internet_search.invoke(
        {"query": "site:python.org Python 3.12 release", "max_results": 2}
    )
    hits = response.get("results", []) if isinstance(response, dict) else []
    correct = sum(
        (urlsplit(hit["url"]).hostname or "").split(".")[-2:] == ["python", "org"]
        for hit in hits
    )
    return bool(correct), {"matching_sources": correct}


def main():
    load_dotenv(".env")
    success = True
    for check in (mysql, tavily, embedding, model):
        start = time.monotonic()
        try:
            ok, metrics = check()
        except Exception as exc:
            ok = False
            status = getattr(exc, "status_code", None) or getattr(
                getattr(exc, "response", None), "status_code", None
            )
            metrics = {"error": type(exc).__name__, "status": status}
        success = success and ok
        print(
            json.dumps(
                dict(
                    service=check.__name__,
                    ok=ok,
                    seconds=round(time.monotonic() - start, 3),
                    metrics=metrics,
                )
            ),
            flush=True,
        )
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
