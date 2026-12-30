"""Run the real models and API against an isolated copy of the sample index."""

import asyncio
import tempfile
from pathlib import Path

import httpx

from app.api.main import create_app
from app.config import Settings
from app.service import NO_EVIDENCE

# Each case checks both the content and the provenance, not just HTTP status.
CASES = [
    ("What is our refund policy?", ["30 calendar days", "non-refundable"], {"Refund Policy.pdf"}),
    ("Can gift cards be returned?", ["non-refundable"], {"Refund Policy.pdf"}),
    ("How many days can I work remotely each week?", ["three days"], {"Remote Work.txt"}),
    ("How much can I spend on meals while traveling?", ["$65"], {"Travel & Expenses.txt"}),
    ("When do I need to report a compliance issue?", ["24 hours"], {"Compliance Handbook.pdf"}),
    ("What should I do on my first day?", ["laptop"], {"Team Onboarding.txt"}),
    (
        "How do I request a refund and what is the travel meal allowance?",
        ["support@example.com", "$65"],
        {"Refund Policy.pdf", "Travel & Expenses.txt"},
    ),
    ("Who is the CEO?", [NO_EVIDENCE], set()),
    ("What is the refund policy for plane tickets?", [NO_EVIDENCE], set()),
]


async def evaluate(folder: Path):
    config = Settings(
        data_dir=folder,
        drive_folder_id="",
        google_application_credentials="",
        drive_rclone_config="",
    )
    app = create_app(config)
    passed = 0
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client,
    ):
        for question, expected, sources in CASES:
            response = await client.post("/ask", json={"query": question})
            if response.is_error:
                raise SystemExit(response.json()["detail"])
            body = response.json()
            correct = all(s in body["answer"] for s in expected) and set(body["sources"]) == sources
            passed += int(correct)
            print(f"{'PASS' if correct else 'FAIL'}  {question}")
            print(body["answer"], body["sources"], "\n")
    print(f"{passed}/{len(CASES)} sample checks passed.")
    if passed < len(CASES):
        raise SystemExit(1)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(evaluate(Path(tmp)))
