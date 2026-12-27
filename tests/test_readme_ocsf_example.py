"""The README's OCSF example must match what the shipped presets and safeguards do."""

import json
import re
import shlex
from pathlib import Path

from security_lakehouse.cli import main
from security_lakehouse.safeguards import load_safeguards

ROOT = Path(__file__).resolve().parents[1]


def _section() -> str:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _, heading, rest = readme.partition("## OCSF evidence to common controls\n")
    assert heading, "the README must show the OCSF to CCF path"
    return rest.split("\n## ", maxsplit=1)[0]


def test_example_safeguards_can_reach_a_verdict_and_list_real_mappings() -> None:
    catalog = {entry["safeguard_id"]: entry for entry in load_safeguards()["safeguards"]}
    rows = re.findall(r"^\| .*?`(SG-[A-Z]+-\d+)`.*?\|([^|]*)\|$", _section(), flags=re.MULTILINE)
    assert len(rows) == 3
    for safeguard_id, requirements in rows:
        safeguard = catalog[safeguard_id]
        assert safeguard["required_evidence_types"], f"{safeguard_id} can never pass or fail"
        mapped = {entry["control_id"] for entry in safeguard["satisfies"]}
        listed = set(re.findall(r"`([^`]+)`", requirements))
        assert listed and listed <= mapped


def test_example_command_prints_the_documented_outcomes(capsys, monkeypatch) -> None:
    monkeypatch.chdir(ROOT)
    section = _section()
    command = re.search(r"```bash\n(.*?)```", section, flags=re.DOTALL)
    assert command is not None
    argv = shlex.split(command.group(1).replace("\\\n", " "))
    assert argv[:3] == ["uv", "run", "grc-lake"]
    assert main(argv[3:]) in (None, 0)
    preview = json.loads(capsys.readouterr().out)["preview"]
    outcomes: dict[str, str] = {}
    for row in preview:  # each user's first event is the sign-in; alice also signs off later
        outcomes.setdefault(row["entity"]["asset_id"], row["status"])
    documented = dict(re.findall(r"^- `(user-[a-z]+)`.*?`(pass|open|observed)`", section, flags=re.MULTILINE))
    assert documented == {"user-alice": "pass", "user-bob": "open", "user-carol": "observed"}
    assert documented == {asset: outcomes[asset] for asset in documented}
