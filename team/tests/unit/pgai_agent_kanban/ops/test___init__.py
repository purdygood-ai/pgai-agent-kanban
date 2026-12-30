"""Tests of the ops package: which modules one verb loads, and which module serves it."""

from __future__ import annotations

import importlib
import json
import pathlib
import pkgutil
import subprocess
import sys

import pytest

from pgai_agent_kanban import ops
from pgai_agent_kanban.ops.__main__ import VERB_MODULES
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

TEAM = pathlib.Path(__file__).resolve().parents[4]
#: Verbs a module's own list names although another module serves them for the package:
#: ``ops.write`` says so beside its list.
LISTED_BY_ANOTHER_MODULE = {("pgai_agent_kanban.ops.write", "scan_queue")}

#: Run in a fresh interpreter. Every module that serves verbs is a stand-in that records its call
#: and exits 7, so what is loaded beside it is what the dispatch itself loads.
_PROBE = """
import importlib, importlib.machinery, json, sys

def loaded():
    return {name for name in sys.modules if name.split(".")[0] == "pgai_agent_kanban"}

importlib.import_module("pgai_agent_kanban.ops")
answer = {"package": sorted(loaded()), "verbs": {}}
dispatch = importlib.import_module("pgai_agent_kanban.ops.__main__")
serving = set(dispatch.VERB_MODULES.values())
idle = loaded()
for verb in dispatch.VERB_MODULES:
    for name in loaded() - idle:
        del sys.modules[name]
    served = []
    class Loader:
        create_module = staticmethod(lambda spec: None)
        @staticmethod
        def exec_module(module):
            module._cli_main = module.ops_cli_main = lambda: served.append(module.__name__) or 7
    class Finder:
        @staticmethod
        def find_spec(name, path=None, target=None):
            return importlib.machinery.ModuleSpec(name, Loader) if name in serving else None
    sys.meta_path.insert(0, Finder)
    sys.argv = ["ops", verb]
    status = dispatch.main()
    sys.meta_path.remove(Finder)
    answer["verbs"][verb] = [status, served, sorted(loaded() - idle)]
print(json.dumps(answer))
"""


@pytest.mark.rule("API-10")
def test_a_verb_loads_only_the_module_that_serves_it(tmp_path: pathlib.Path) -> None:
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PYTHONPATH": str(TEAM)})

    probe = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert probe.returncode == 0, probe.stderr
    loaded = json.loads(probe.stdout)
    assert loaded["package"] == ["pgai_agent_kanban", "pgai_agent_kanban.ops"]
    # A module of another package folder (lib) brings that folder's own package with it.
    assert loaded["verbs"] == {
        verb: [
            7,
            [module],
            sorted({module, module.rpartition(".")[0]} - set(loaded["package"])),
        ]
        for verb, module in VERB_MODULES.items()
    }


@pytest.mark.rule("API-10")
def test_the_verb_table_matches_the_verb_list_of_every_module() -> None:
    names = {f"{ops.__name__}.{found.name}" for found in pkgutil.iter_modules(ops.__path__)}
    listed = {
        (name, verb)
        for name in names - {f"{ops.__name__}.__main__"}
        for verb in getattr(importlib.import_module(name), "CLI_VERBS", ())
    }

    routed = {(module, verb) for verb, module in VERB_MODULES.items()}

    assert {verb for _, verb in listed} == set(VERB_MODULES)
    assert listed - routed == LISTED_BY_ANOTHER_MODULE
