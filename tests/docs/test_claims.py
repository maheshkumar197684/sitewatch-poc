"""Claims that several documents make must agree with their source and with each other.

Container logs: the stack test checks that no secret value from `.env` (the secrets file)
appears in any container log (docs/demo-runbook.md). Frigate itself prints the admin password
it creates on first start in its log (README.md). So no document may claim that no secret at
all reaches a container log, and every document that talks about secrets in logs says that
Frigate prints its admin password there.
"""

import re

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
