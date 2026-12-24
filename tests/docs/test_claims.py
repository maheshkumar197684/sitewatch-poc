"""Claims that several documents make must agree with their source and with each other.

Container logs: the stack test checks that no secret value from `.env` (the secrets file)
appears in any container log (docs/demo-runbook.md). Frigate itself prints the admin password
it creates on first start in its log (README.md). So no document may claim that no secret at
all reaches a container log, and every document that talks about secrets in logs says that
Frigate prints its admin password there.
"""

import re
from pathlib import Path

import pytest
import yaml

from tests.docs.conftest import REPO

CONTENT = REPO / "docs" / "wardline" / "content"
LOG_DOCS = ("catalogue-technical", "deck-technical", "admin-install-guide")
# "no secret ... in any container log" must say which secrets: those from the settings file.
NO_SECRET = re.compile(r"no secret(?:[^.]|\.env)*?container log", re.IGNORECASE)
QUALIFIED = re.compile(r"no secret value from (`\.env`|the secrets file|that file)(?!\w)", re.I)
FRIGATE_PRINTS = re.compile(r"prints (it|the password|its own admin password) in [^.]*log", re.I)


def _strings(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for k, v in node.items() if k != "path" for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def text_of(doc_id: str) -> str:
    data = yaml.safe_load((CONTENT / f"{doc_id}.yaml").read_text(encoding="utf-8"))
    return re.sub(r"\s+", " ", " ".join(_strings(data)))


def log_claim_problems(text: str) -> list[str]:
    problems = [
        f"unqualified claim: {m.group(0)!r}"
        for m in NO_SECRET.finditer(text)
        if not QUALIFIED.match(m.group(0))
    ]
    if NO_SECRET.search(text) and not FRIGATE_PRINTS.search(text):
        problems.append("does not say that Frigate prints its admin password in its log")
    return problems


def test_checker_catches_the_old_wording() -> None:
    old = "A test on the running stack checks that no secret value appears in any container log."
    assert log_claim_problems(old) != []
    new = (
        "A test checks that no secret value from the secrets file appears in any container log."
        " On its first start, Frigate creates its own admin password and prints it in its log."
    )
    assert log_claim_problems(new) == []


@pytest.mark.parametrize("doc_id", LOG_DOCS)
def test_container_log_claim_matches_its_source(doc_id: str) -> None:
    text = text_of(doc_id)
    assert NO_SECRET.search(text), f"{doc_id} no longer states the container-log test"
    assert log_claim_problems(text) == [], doc_id


def test_the_source_still_says_what_the_documents_say() -> None:
    runbook = (REPO / "docs" / "demo-runbook.md").read_text(encoding="utf-8")
    assert "No secret value from `.env` appears in any container log" in runbook
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "start prints its password in `docker compose logs frigate`" in readme


def test_no_document_claims_frigate_hides_every_credential() -> None:
    for path in sorted(CONTENT.glob("*.yaml")):
        text = text_of(path.stem)
        assert not re.search(r"Frigate hides credentials", text), path.name


# --- site box hardware (owner decision 2026-12-24) ----------------------------------------------
# The recommended site box is an Intel N100/N150 mini PC. None of it is tested yet, so every
# sentence or table row that names it says "not yet tested" (or "not yet validated"), and none
# gives it a camera count, a speed or a price. The 4 GB Pi row is gone from every document.

MINI_PC = re.compile(r"mini PC|\bN1[05]0\b|OpenVINO", re.IGNORECASE)
UNTESTED = re.compile(r"not yet (tested|validated)", re.IGNORECASE)
NO_FIGURES = re.compile(
    r"\d+\s*(sub-)?streams?|\d+\s*cameras?|frames per second|\bfps\b|[$€£]|\bprice", re.I
)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def claim_units(node: object, key: str = "") -> list[str]:
    """Each table row of a content file as one unit, everything else sentence by sentence."""
    if isinstance(node, str):
        return [s for s in SENTENCE_END.split(re.sub(r"\s+", " ", node).strip()) if s]
    if isinstance(node, dict):
        return [u for k, v in node.items() if k != "path" for u in claim_units(v, k)]
    if isinstance(node, list):
        if key == "rows":
            return [" ".join(" ".join(claim_units(c)) for c in row) for row in node]
        return [u for v in node for u in claim_units(v)]
    return []


def hardware_claim_problems(units: list[str]) -> list[str]:
    problems = [f"4 GB Pi row: {u!r}" for u in units if "Raspberry Pi, 4 GB" in u]
    for u in units:
        if MINI_PC.search(u) and not UNTESTED.search(u):
            problems.append(f"mini PC without 'not yet tested': {u!r}")
        if MINI_PC.search(u) and NO_FIGURES.search(u):
            problems.append(f"mini PC with a count, speed or price: {u!r}")
    return problems


def test_hardware_checker_catches_bad_wording() -> None:
    bad = [
        "Raspberry Pi, 4 GB Guidance only",
        "We recommend an Intel N100 mini PC.",
        "An N150 mini PC runs 8 cameras, not yet tested.",
    ]
    assert len(hardware_claim_problems(bad)) == 3
    good = claim_units(
        {
            "body": "The site box runs Docker. An Intel N100 mini PC is recommended hardware, "
            "not yet tested.",
            "rows": [["Intel N100 or N150 mini PC", "Recommended hardware, not yet tested"]],
        }
    )
    assert hardware_claim_problems(good) == []


@pytest.mark.parametrize("path", sorted(CONTENT.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_mini_pc_mention_says_not_yet_tested(path: Path) -> None:
    units = claim_units(yaml.safe_load(path.read_text(encoding="utf-8")))
    assert hardware_claim_problems(units) == [], path.name


@pytest.mark.parametrize("doc_id", ["catalogue-technical", "deck-technical", "admin-install-guide"])
def test_hardware_documents_recommend_the_mini_pc(doc_id: str) -> None:
    text = text_of(doc_id)
    assert "Intel N100 or N150 mini PC" in text, doc_id
    assert "Recommended hardware, not yet tested" in text, doc_id
    assert "AI HAT+" in text and "very small sites" in text, doc_id


def test_the_sources_say_what_the_hardware_rows_say() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "Intel N100 or N150 mini PC" in readme
    assert re.search(r"recommended hardware, not yet tested", readme, re.I)
    assert re.search(r"AI HAT\+.*very small sites.*not yet tested", readme, re.I | re.S)
    live = (REPO / "config" / "frigate" / "live.yml").read_text(encoding="utf-8")
    block = re.search(r"^  # Intel mini PC.*?(?=^\S)", live, re.M | re.S)
    assert block, "live.yml has no commented OpenVINO block under detectors"
    text = block.group(0)
    assert re.search(r"#\s+type: openvino", text) and re.search(r"#\s+device: GPU", text)
    assert "not yet tested" in text and "/dev/dri" in text
    config = yaml.safe_load(live)
    assert [d["type"] for d in config["detectors"].values()] == ["cpu"]  # CPU stays active
